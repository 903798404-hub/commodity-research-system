"""Read-only Streamlit presentation for either existing Chinese sugarcane weather service.

The service provides weather_data, daily_support, the chart renderer and its own
audit module on PYTHONPATH. No producer, station query or main-site state is used.
"""
from __future__ import annotations

from html import escape
from types import SimpleNamespace

import pandas as pd
import streamlit as st

from daily_support import (
    CURRENT_YEAR, FORECAST_END, GAP_NOTE, GAPS, HISTORY_END, HISTORY_NOTE,
    META, RUN_BJT, RUN_UTC, WINDOWS, fixed_baseline,
)
from palm_chart_renderer import _daily_rain_figure, _history_card_heading, _region_line_figure
from quality_display import direction, number, percent, preserve_cumulative_gaps, quality_note
from soil_weather import DEPTH_OPTIONS, load_soil, render_soil_notes, soil_figure, soil_summary
from weather_data import ROOT, SNAPSHOT, load_annual_records, load_snapshot, window_rows


TEMPERATURES = {"最高气温": "temperature_max", "最低气温": "temperature_min"}


def chart_config(province):
    return {
        "country_display_name": province,
        "season_mode": "natural_year",
        "season_label_style": "year",
        "season_start_month_day": "01-01",
        "title_template": "{country}_{region}（{importance_label}）",
        "chart_windows": {
            "cumulative_rain": {"start": "01-01", "end": "12-31"},
            "temperature": {"start": "01-01", "end": "12-31"},
        },
        "metrics": {
            "precipitation": {"display_name": "降雨", "unit": "mm"},
            **{field: {"display_name": label, "unit": "degC"} for label, field in TEMPERATURES.items()},
        },
    }


def minimum_records(annual, daily):
    """Use published regional minima directly, preserving gaps and forecast identity."""
    past = annual[["region", "date", "temperature_min_c", "source_model", "source_type"]].assign(
        data_type="observed", model="", forecast_run_at=pd.NaT, source_updated_at=pd.NaT,
    )
    future = daily.loc[daily.model.isin(["EC", "GFS"]), [
        "region", "valid_date_bjt", "temperature_min_c", "source_model", "source_type", "model",
    ]].copy()
    future["date"] = pd.to_datetime(future.pop("valid_date_bjt"))
    future["model"] = future.model.replace({"EC": "ECMWF"})
    future["data_type"] = "forecast"
    future["forecast_run_at"] = future["source_updated_at"] = RUN_UTC
    records = pd.concat([past, future], ignore_index=True)
    records["metric"] = "temperature_min"
    return records.rename(columns={"temperature_min_c": "value"})


@st.cache_data(show_spinner=False)
def get_data(snapshot_id):
    data = load_snapshot()
    if data["manifest"]["snapshot_id"] != snapshot_id:
        raise ValueError("天气快照已切换，请刷新页面。")
    data.update(load_annual_records(data))
    data["records"]["temperature_min"] = minimum_records(data["annual"], data["daily"])
    return data


def comparison_table(period, cities, regions, province, overall):
    weights = cities.set_index("city_name").city_weight.to_dict()
    rows = []
    for region in regions:
        pair = period.loc[period.region == region].set_index("model")
        ec, gfs = pair.loc["EC"], pair.loc["GFS"]
        values = [
            escape(f"{province}·{overall}" if region == province else region),
            f"{weights.get(region, 1):.2%}", number(ec.normal_precipitation_mm),
            number(ec.precipitation_mm), percent(ec.rain_anomaly_fraction),
            number(gfs.precipitation_mm), percent(gfs.rain_anomaly_fraction),
        ]
        cells = []
        anomalies = {4: ec.rain_anomaly_fraction, 6: gfs.rain_anomaly_fraction}
        for i, value in enumerate(values):
            anomaly = anomalies.get(i, 0)
            style = "dry" if anomaly < 0 else "wet" if anomaly > 0 else ""
            cells.append(f'<td class="{style}">{value}</td>')
        row_class = "overall" if region == province else ""
        rows.append(f'<tr class="{row_class}">' + "".join(cells) + "</tr>")
    return (
        '<div class="table-scroll"><table class="weather-table"><thead><tr>'
        '<th>地区</th><th>面积权重</th><th>历史同期<br>mm</th>'
        '<th class="ec">EC降水<br>mm</th><th class="ec">EC较同期</th>'
        '<th class="gfs">GFS降水<br>mm</th><th class="gfs">GFS较同期</th>'
        '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
    )


def summary_html(period, label, province, overall):
    pair = period.loc[period.region == province].set_index("model")
    ec, gfs = pair.loc["EC"], pair.loc["GFS"]
    rain = direction(ec.rain_anomaly_fraction, gfs.rain_anomaly_fraction)
    lines = [
        f'<b>{escape(label)} · {rain}。</b> {overall}降水 '
        f'EC <b>{number(ec.precipitation_mm)} mm</b>（{percent(ec.rain_anomaly_fraction)}），'
        f'GFS <b>{number(gfs.precipitation_mm)} mm</b>（{percent(gfs.rain_anomaly_fraction)}），'
        f'历史同期 <b>{number(ec.normal_precipitation_mm)} mm</b>。'
    ]
    for name, metric in TEMPERATURES.items():
        column = f"{metric}_c"
        lines.append(
            f"平均日{name} EC {number(ec[column])}℃、GFS {number(gfs[column])}℃，"
            f"历史同期 {number(ec['normal_' + column])}℃。"
        )
    return '<div class="summary">' + "<br>".join(lines) + "</div>"


def minimum_table(daily, regions, window):
    """Keep the two forecasts separate, in the same region order as the charts."""
    dates = pd.date_range(window["start"], window["end"]).strftime("%Y-%m-%d")
    rows = pd.MultiIndex.from_product([regions, ["EC", "GFS"]], names=["region", "model"])
    values = daily.pivot(index=["region", "model"], columns="valid_date_bjt", values="temperature_min_c")
    values = values.reindex(index=rows, columns=dates)
    values.columns = dates.str[5:]
    return values.rename_axis(index=["地区", "模式"]).reset_index()


def figure_for(data, descriptor, metric, config):
    region = descriptor.key
    if metric == "单日降雨":
        dates = pd.Timestamp(HISTORY_END) - pd.Timedelta(days=13), pd.Timestamp(FORECAST_END)
        return _daily_rain_figure(data["records"]["precipitation"], descriptor, date_range=dates, config=config)
    cumulative = metric == "累计降雨"
    field = "precipitation" if cumulative else TEMPERATURES[metric]
    records = data["records"][field]
    if cumulative:
        records = records.loc[
            (records.data_type == "forecast") | records.date.dt.year.isin(data["cumulative_complete_years"])
        ]
        if GAPS:
            records = records.loc[records.data_type != "forecast"]
    fig = _region_line_figure(
        records, config, descriptor, kind="cumulative_rain" if cumulative else "temperature", metric=field,
    )
    if cumulative:
        fig = preserve_cumulative_gaps(fig, data["daily"], region)
    return fixed_baseline(fig, records, region, cumulative=cumulative)


def render_charts(data, province, overall, window):
    gx = province == "广西"
    audit = "实测降水核验" if gx else "面积与权重核验"
    metric = st.radio(
        "页面章节", ["单日降雨", "土壤墒情", "累计降雨", *TEMPERATURES, audit],
        horizontal=True, key="metric_daily_first",
    )
    if metric == audit:
        if gx:
            from station_weather import render_station_comparison

            render_station_comparison()
            st.caption("独立核验区 · 原有IFS历史、预报与甘蔗面积权重保持不变。")
        else:
            from area_audit import render_area_audit

            render_area_audit()
        return

    options = ["全区及14市", "全区及四大主产市"] if gx else ["全省及13州市", "全省及四大主产区"]
    scope = st.radio("地区范围", options, horizontal=True, label_visibility="collapsed", key="scope")
    cities = data["cities"] if scope == options[0] else data["cities"].head(4)
    regions = [province, *cities.city_name]
    config = chart_config(province)
    st.markdown("### " + metric)
    if metric == "土壤墒情":
        soil = load_soil()
        depth = st.radio("土层", list(DEPTH_OPTIONS), horizontal=True, key="soil_depth")
        soil_field = DEPTH_OPTIONS[depth]
        render_soil_notes()
    else:
        st.caption(HISTORY_NOTE)
        if GAPS:
            st.warning(GAP_NOTE)
        st.caption(f"历史各年（含红线{CURRENT_YEAR}年）均为 IFS 历史模式值。图表与对比表的同期均值均采用2020—2024年。")
        if metric == "累计降雨":
            st.caption("全年横轴，上方时段仅切换对比表。" + GAP_NOTE)
        elif metric in TEMPERATURES:
            extreme = "最低" if metric == "最低气温" else "最高"
            st.caption(
                f"按北京时间 00:00—23:00 取各代表点的日{extreme}气温，市内等权，再按甘蔗面积加权。"
                f"曲线为逐日值，综合栏为所选时段的日{extreme}气温均值。"
            )
        if metric == "最低气温":
            with st.expander("逐日最低气温预报（℃） · " + WINDOWS[window][0]):
                table = minimum_table(data["daily"], regions, META["windows"][window])
                formats = {name: st.column_config.NumberColumn(format="%.1f") for name in table.columns[2:]}
                st.dataframe(table, hide_index=True, column_config=formats, width="stretch")

    weights = cities.set_index("city_name").city_weight.to_dict()
    with st.container(key="chart-grid"):
        for start in range(0, len(regions), 3):
            columns = st.columns(3, gap="small")
            for column, region in zip(columns, regions[start:start + 3]):
                weight = weights.get(region, 1)
                label = f"{weight:.1%}" if gx or weight >= .001 else f"{weight:.3%}"
                descriptor = SimpleNamespace(
                    key=region, display_name=overall if region == province else region,
                    importance_label="100%" if region == province else label,
                )
                with column, st.container(border=True):
                    if metric != "单日降雨":
                        st.markdown(_history_card_heading(descriptor, config), unsafe_allow_html=True)
                    chart = (
                        soil_figure(soil, descriptor, config, soil_field)
                        if metric == "土壤墒情" else figure_for(data, descriptor, metric, config)
                    )
                    st.plotly_chart(
                        chart, width="stretch", key=f"chart_{metric}_{region}",
                        config={
                            "displaylogo": False, "displayModeBar": False if metric == "单日降雨" else "hover",
                            "modeBarButtonsToRemove": [
                                "pan2d", "select2d", "lasso2d", "zoomIn2d", "zoomOut2d", "autoScale2d",
                                "hoverClosestCartesian", "hoverCompareCartesian", "toggleSpikelines",
                            ],
                        },
                    )
    if metric == "土壤墒情":
        with st.expander("土墒数值对照与下载"):
            summary = soil_summary(soil, regions, soil_field)
            for name in summary.columns[1:]:
                summary[name] = summary[name].map(lambda x: f"{x:.3f}")
            st.caption("全部数值单位为 m³/m³，较同期差值为体积含水量之差。")
            st.table(summary)
            st.download_button("下载土墒历史 CSV", (ROOT / "soil_history/annual_regional_daily.csv").read_bytes(),
                               f"{province}_IFS土壤水分历史.csv", "text/csv")
            st.download_button("下载土墒EC预报 CSV", (ROOT / "soil_history/forecast_regional_daily.csv").read_bytes(),
                               f"{province}_EC土壤水分预报.csv", "text/csv")

def render_details(data, province):
    gx = province == "广西"
    with st.expander("权重与代表点"):
        st.caption(
            "面积为2024年全部甘蔗播种面积，包括果蔗。市内代表点等权，坐标为近似位置。"
            if gx else "面积来自2024年统一统计表，按当年收获口径统计，未单列果蔗。市内代表点等权，乡镇点为近似位置。"
        )
        cities = data["cities"] if gx else data["all_cities"]
        shown = cities[["city_name", "area_10kmu", "city_weight", "point_count"]].copy()
        shown.columns = ["地市", "甘蔗面积（万亩）", "市级权重", "代表点数"]
        shown["市级权重"] = shown["市级权重"].map("{:.2%}".format)
        shown["甘蔗面积（万亩）"] = shown["甘蔗面积（万亩）"].map("{:.3f}".format)
        st.table(shown)
        points = data["points"][["point_id", "city_name", "sample_name", "longitude", "latitude",
                                 "province_point_weight"]].copy()
        weight_label = "全区点位权重" if gx else "全省点位权重"
        points.columns = ["点位", "地市", "代表点", "经度（近似）", "纬度（近似）", weight_label]
        points[weight_label] = points[weight_label].map("{:.3%}".format)
        st.table(points)
    with st.expander("数据口径与来源"):
        st.markdown(GUANGXI_NOTES if gx else YUNNAN_NOTES)
    footer = (
        "市级面积加权的甘蔗产区天气 · 29个代表点"
        if gx else "云南甘蔗产区天气 · 2024年甘蔗面积权重 · 26个蔗区乡镇代表点"
    )
    st.markdown(f'<div class="footnote">{footer}</div>', unsafe_allow_html=True)


def render():
    try:
        data = get_data(META["snapshot_id"])
        # Each reader has a separate snapshot, including exactly one province-wide series.
        province, = set(data["daily"].region) & {"广西", "云南"}
    except Exception as exc:
        st.error(f"天气数据快照读取失败，请核查当前批次。{exc}")
        st.stop()

    gx = province == "广西"
    overall = "全区加权" if gx else "全省加权"
    area = "14个市" if gx else "13个正面积州市"
    count = len(data["points"])
    st.set_page_config(page_title=f"{province}甘蔗天气研究", layout="wide",
                       initial_sidebar_state="expanded" if gx else "auto")
    if st.context.is_embedded:
        extra = "h1{display:none!important}.block-container{padding-top:.3rem!important}" if gx else ""
        st.markdown('<style>[data-testid="stSidebar"]{display:none!important}' + extra + '</style>',
                    unsafe_allow_html=True)
    st.markdown(STYLE, unsafe_allow_html=True)
    with st.sidebar:
        st.markdown(
            '<div class="brand">农产品研究工作台<small>AGRICULTURAL RESEARCH</small></div>'
            f'<div class="side-label">天气研究</div><div class="side-current">{province}甘蔗天气</div>'
            f'<div class="side-note">{area} · {count}个代表点<br>2024年甘蔗面积权重<br>市内代表点等权</div>',
            unsafe_allow_html=True,
        )
        st.markdown("---")
        st.caption("预报起报时间（北京时间）")
        st.markdown(f"**{RUN_BJT}**")
        st.caption(f"有效期 {META['forecast_start_date_bjt']}—{FORECAST_END}\n\n历史来源 IFS，2017年至今\n\n同期均值 2020—2024年")
        st.download_button("下载市级权重 CSV", (SNAPSHOT / "city_weights.csv").read_bytes(),
                           f"{province}市级面积权重.csv", "text/csv", width="stretch")
        st.download_button(f"下载{count}点权重 CSV", (SNAPSHOT / "point_weights.csv").read_bytes(),
                           f"{province}{count}点权重.csv", "text/csv", width="stretch")

    st.title(f"{province}甘蔗天气研究")
    generated = pd.Timestamp(META["prepared_at_utc"]).tz_convert("Asia/Shanghai").strftime("%Y-%m-%d %H:%M")
    note = "站点核验固定为2025年。" if gx else "按蔗区乡镇位置取样，代表点为近似位置。"
    st.caption(f"快照生成于 {generated}（北京）。{note}")
    st.markdown(
        f'<div class="meta">历史统一使用 IFS（2017年至今）｜同期均值 2020—2024年｜EC / GFS 起报 {RUN_BJT}（北京）</div>',
        unsafe_allow_html=True,
    )
    quality = quality_note(data["forecast_quality"])
    if quality:
        st.warning(quality)
        with st.expander("降水异常明细与下载"):
            st.dataframe(pd.DataFrame(data["forecast_quality"]["exclusions"]), hide_index=True)
            st.download_button("下载降水质量说明", (SNAPSHOT / "forecast_quality.json").read_bytes(),
                               "降水质量说明.json", "application/json")

    window = st.radio("对比时段", list(WINDOWS), horizontal=True, key="window")
    period = window_rows(data, window)
    st.markdown("### 综合")
    st.markdown(summary_html(period, WINDOWS[window][0], province, overall), unsafe_allow_html=True)
    st.markdown("### 主要产区预报对比")
    cities = data["cities"]
    regions = [province, *cities.city_name]
    st.markdown(comparison_table(period, cities, regions[:5], province, overall), unsafe_allow_html=True)
    with st.expander("完整14市降水对比" if gx else "完整13州市降水对比"):
        st.markdown(comparison_table(period, cities, regions, province, overall), unsafe_allow_html=True)
        st.download_button("下载预报与同期对比结果", (SNAPSHOT / "weather_results.csv").read_bytes(),
                           f"{province}天气_IFS同期对比.csv", "text/csv")
    render_charts(data, province, overall, window)
    render_details(data, province)


STYLE = """<style>
      .stApp{background:#fff;color:#172033} [data-testid="stSidebar"]{background:#f1f4f8}
      .stApp,.stApp p,.stApp label,.stApp button,.stApp td,.stApp th,.stApp h1,.stApp h3{font-family:Arial,"Microsoft YaHei",sans-serif}
      .block-container{padding-top:2.2rem;padding-bottom:2.2rem;max-width:1900px}
      h1{color:#0f3d68;font-size:1.85rem!important;font-weight:800!important}
      h3{color:#0f3d68;font-size:1.3rem!important;font-weight:800!important;margin-top:.35rem!important}
      .brand{font-size:17px;font-weight:800;color:#173d53}.brand small{font-size:10px;letter-spacing:1px;display:block;margin-top:5px}
      .side-label{font-size:11px;color:#738196;margin:28px 0 8px}.side-current{font-size:14px;font-weight:700;color:#0f3d68;background:#e7f0fa;border-left:3px solid #2f75b5;border-radius:6px;padding:11px 12px}
      .side-note{font-size:12px;color:#64748b;line-height:1.8;margin-top:24px}
      .meta{font-size:12px;color:#64748b;line-height:1.8;margin-bottom:12px}
      .summary{border-left:3px solid #2f75b5;background:#f4f8fc;padding:14px 18px;font-size:14px;line-height:1.9;margin:4px 0 16px;border-radius:4px}
      .preview-label{display:inline-block;color:#40617e;background:#eaf3fb;border:1px solid #dce8f3;border-radius:4px;padding:2px 9px;font-size:11px;margin-left:9px}
      .table-scroll{overflow-x:auto}.weather-table{border-collapse:collapse;width:100%;min-width:700px;font-size:13px;margin-bottom:14px}
      .weather-table th{background:#e8f1f8;color:#173d53;font-weight:700;text-align:right;border-bottom:1px solid #cfdeeb;padding:9px 12px}
      .weather-table td{padding:9px 12px;text-align:right;border-bottom:1px solid #e8edf2;white-space:nowrap}
      .weather-table th:first-child,.weather-table td:first-child{text-align:left}
      .weather-table .overall td{font-weight:700;background:#f5f9fc}
      .weather-table .ec{color:#965124}.weather-table .gfs{color:#1c6395}
      .weather-table td.dry{color:#a33d34;background:#fff3f1}.weather-table td.wet{color:#17613b;background:#edf8f0}
      .region-title{font-size:15px;font-weight:750;line-height:1.4;margin:0;color:#172033}
      .history-region-name{color:#172033;font-size:16px;font-weight:800;line-height:1.2;margin:0 0 .06rem}
      .region-meta{font-size:11px;color:#718096;margin:4px 0 3px}
      [data-testid="stVerticalBlockBorderWrapper"]{border-color:#dce3ea!important;border-radius:7px!important}
      div[data-testid="stPlotlyChart"]{margin-top:0!important}
      .st-key-chart-grid [data-testid="stHorizontalBlock"]{flex-wrap:wrap}
      .st-key-chart-grid [data-testid="stHorizontalBlock"]>[data-testid="stColumn"]{flex:1 1 300px;min-width:300px}
      .footnote{font-size:12px;color:#64748b;line-height:1.8}
    </style>"""

GUANGXI_NOTES = """- **面积权重**：[广西统计年鉴2025，表13—12](http://tjj.gxzf.gov.cn/tjsj/tjnj/material/tjnj20200415/2025/zk/html/13-12.jpg)。14市合计840.34千公顷归一化；原表全区840.33千公顷，保留舍入差。
- **预报**：[Open-Meteo Single Runs](https://open-meteo.com/en/docs/single-runs-api)。EC：ecmwf_ifs025；GFS：gfs_global。共同起报时间以页面上方和快照元数据为准，不混合不同批次。
- **历史统一来源**：[Open-Meteo Archive的ECMWF IFS历史模式资料](https://open-meteo.com/en/docs/historical-weather-api)，明确选择ecmwf_ifs，2017年至今。全部历史年份均采用同一产品，非站点实测。模型会随年份升级，不等同于固定模式版本的气候再分析。
- **同期均值**：图表与对比表均采用IFS的2020—2024年，沿用现有棕油图的五年均值算法。
- **历史缺口**：IFS的2017年1月1日部分小时缺失，该日留空；累计降雨不补零，2017年累计线不画，从完整的2018年开始。2020—2024基准年完整；当前历史截止日及新增缺口以页面元数据为准。
- **日界**：统一北京时间。降水汇总时间戳为当日00:00之后至次日00:00；温度为当日00:00至23:00的小时样本极值。新增历史和预报按必需小时逐点检查；缺测留空。
- **解读**：预报与历史均值直接比较，未作模式偏差订正；本版是代表点天气代理，市内等权及点位代表性尚未用田间资料验证。
- **累计降雨**：全年从1月1日起累计；历史截止与预报连续时，在最后完整历史日累计量上接续各模式自己的预报量；有缺口则不接线。没有把后段预报填入历史线。
- **图形实现**：累计降雨、最高气温、最低气温和单日降雨均直接复用现有棕油页面的绘图函数；原始函数体保持不变。
- **土壤墒情**：IFS历史与EC固定批次预报，按0—7、7—28、28—100厘米土层厚度合成；每天须有24个有效小时。日界为北京时间00:00—23:00。0—100厘米和0—28厘米均为体积含水量m³/m³，不等同于土壤相对湿度。2017年1月1日缺口保留，2020—2024基准年完整；当前历史截止日见页面。
- **土墒曲线**：原棕油绘图函数体不变，在图形外部明确单位并增加EC独立预报线；历史和EC网格不同，不平移数值来拼接。土墒不累计、不套用相对湿度的干旱阈值。
- **站点核验区**：NOAA CPC CADBv2，南宁59431、柳州59046；保留质量标志，剔除含天气现象估算的1/7类。与同位置IFS网格及原甘蔗产区加权IFS分别比较，缺测不补零，页面不触发采集。
"""

YUNNAN_NOTES = """- **面积权重**：[云南省统计局《2025云南统计年鉴》](https://stats.yn.gov.cn/zwgk/zfxxgk/fdzdgknr/tjsj/tjnj/202605/t20260507_3052633.html)，表7-14。2024年16州市合计22.97万公顷（344.55万亩），与省总数一致。按全省分母计算，不把8个主产区单独归一化。
- **面积口径**：年鉴解释为日历年内收获的农作物播种/移植面积，不包括本年播种、下年收获的面积；未单列糖料蔗与果蔗。不混入榨季、境外蔗源或企业收购面积。
- **代表点**：13个正面积州市、26个蔗区乡镇位置代理。先以同年县级产量定位产区，再用实际种蔗资料选择乡镇；产量不作为面积权重。市内所选乡镇等权，位置代理未声称遥感蔗田中心，海拔代表性仍有限。
- **原表为0的地区**：曲靖、怒江、迪庆按公布数保留0，不意味着完全没有甘蔗；曲靖县级产量仍有正值，可能受面积显示精度影响。面积原表精度为0.01万公顷（100公顷）。
- **预报**：[Open-Meteo Single Runs](https://open-meteo.com/en/docs/single-runs-api)。EC明确为ecmwf_ifs025，GFS为gfs_global；使用完整的共同起报批次，时间见页面顶部。
- **历史**：[Open-Meteo Archive](https://open-meteo.com/en/docs/historical-weather-api)，明确选择ecmwf_ifs。与广西同一产品；历史非站点实测，IFS模式版本会随年份升级。
- **同期均值**：固定2020—2024年，图表与表格使用相同IFS历史和同一组云南权重。
- **北京时间日界**：降水时间戳为(当日00:00,次日00:00]；温度为00:00—23:00小时样本极值；土墒为24小时平均。缺测留空、不插值、不重新分配剩余点权重。
- **土墒**：0—100厘米按7%、21%、72%合成IFS三层；0—28厘米按25%、75%合成前两层。单位m³/m³，是模式估计，不是土壤相对湿度；预报仅展示EC。
- **累计图**：从1月1日累计。历史与预报有缺口时不跨缺口接线。2017年首日小时不足，累计线从完整年份2018年开始；五年基准年单独检查完整性。
- **绘图**：复用广西现有棕油绘图函数，保留历史各年、5年均值及EC/GFS分线。
- **更新**：本页面只读显示已验证快照；服务器每天北京时间08:30开始更新，完成时间取决于上游发布和候选验证。页面及筛选不触发采集。
"""


if __name__ == "__main__":
    render()
