"""Compact, source-faithful Brazil sugar fundamentals panel."""
from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from agri_research_agent.shared.chart_style import CURRENT_LINE_WIDTH, CURRENT_YEAR_COLOR, GRID_COLOR

COLS = ["id", "label", "unit", "source", "date", "value", "published", "season", "shipment", "ice_month"]


def _series_frame(snapshot: dict[str, Any]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for item in snapshot.get("series", []):
        if item.get("group") != "巴西":
            continue
        for point in item.get("points", []):
            rows.append({"id": item.get("id", ""), "label": item.get("label", ""), "unit": item.get("unit", ""), "source": item.get("source", ""), "date": point.get("date"), "value": point.get("value"), "published": point.get("published"), "season": point.get("season"), "shipment": None, "ice_month": None})
    for point in snapshot.get("vhp", []):
        shipment = point.get("shipment", "未标明船期")
        ice_month = point.get("ice_month") or "未挂靠ICE合约"
        rows.append({"id": f"brazil_vhp_{shipment}_{ice_month}", "label": f"VHP报价 · {shipment} · {ice_month}", "unit": "美分/磅", "source": "VHP", "date": point.get("date"), "value": point.get("quote"), "published": point.get("published"), "season": None, "shipment": shipment, "ice_month": ice_month})
    frame = pd.DataFrame(rows, columns=COLS)
    if frame.empty:
        return frame
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["value"] = pd.to_numeric(frame["value"], errors="coerce")
    return frame


def _section(row: pd.Series) -> str:
    source = str(row.get("source", "")).casefold()
    ident = f"{row.get('id', '')} {row.get('label', '')}".casefold()
    if any(key in source for key in ("cepea", "czapp", "anp")) or any(key in ident for key in ("ethanol", "糖醇", "水醇")):
        return "糖醇"
    if any(key in source for key in ("unica", "mapa", "sapcana")) or any(key in ident for key in ("crush", "压榨", "atr", "stock", "库存", "产糖")):
        return "生产压榨"
    if any(key in source for key in ("williams", "port", "港口", "出口", "archer", "vhp", "沐甜")) or any(key in ident for key in ("export", "shipment", "port", "出口", "港口", "vhp")):
        return "出口港口"
    return "其他巴西指标"


def _period_delta(data: pd.DataFrame) -> float | None:
    data = data.sort_values("date")
    if len(data) < 2 or data["value"].iloc[-2:].isna().any():
        return None
    valid = data
    if len(valid) < 2:
        return None
    latest, previous = valid.iloc[-1], valid.iloc[-2]
    if pd.isna(latest["date"]) or pd.isna(previous["date"]):
        return None
    if "secex" in latest["id"] and latest["date"].month != previous["date"].month:
        return None
    if (latest["date"] - previous["date"]).days > 90:
        return None
    if latest["season"] and previous["season"] and latest["season"] != previous["season"]:
        return None
    return float(latest["value"] - previous["value"])


def _summary(data: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for key, item in data.groupby("label", sort=False):
        valid = item.dropna(subset=["value"]).sort_values("date")
        if valid.empty:
            rows.append({"指标": key, "最新值": "—", "变动": "—", "截止日": "—", "发布日": "—", "来源": item.iloc[0]["source"], "单位": item.iloc[0]["unit"]})
            continue
        latest = valid.iloc[-1]
        delta = _period_delta(item)
        rows.append({"指标": key, "最新值": latest["value"], "变动": "—" if delta is None else delta, "截止日": latest["date"].date().isoformat(), "发布日": latest["published"] if latest["published"] else "—", "来源": latest["source"], "单位": latest["unit"]})
    result = pd.DataFrame(rows, columns=["指标", "最新值", "变动", "截止日", "发布日", "来源", "单位"])
    for col in ("最新值", "变动"):
        result[col] = result[col].map(lambda x: f"{x:,.4f}".rstrip("0").rstrip(".") if not isinstance(x, str) else x)
    return result.fillna("").astype(str)


def _chart(data: pd.DataFrame, title: str, compare: str) -> None:
    from agri_research_agent.shared.chart_style import historical_year_color, HISTORY_LINE_WIDTH
    fig = go.Figure()
    data = data.sort_values("date")
    if compare == "单序列":
        groups = [("当前序列", data)]
    elif compare == "榨季同期":
        groups = list(data.dropna(subset=["season"]).groupby("season", sort=False))[-5:]
    else:
        groups = list(data.groupby(data["date"].dt.year, sort=False))[-5:]
    for i, (name, values) in enumerate(groups):
        active = i == len(groups)-1
        times = values["date"]
        if compare != "单序列":
            # Brazilian cane season begins in April. Align by actual month and day, including leap day.
            times = times.map(lambda d: d.replace(year=1999 if compare == "榨季同期" and d.month >= 4 else 2000))
        fig.add_trace(go.Scatter(
            x=times, y=values["value"], mode="lines+markers", name=str(name),
            marker={"size": 4}, connectgaps=False,
            line={"width": CURRENT_LINE_WIDTH if active else HISTORY_LINE_WIDTH,
                  "color": CURRENT_YEAR_COLOR if active else historical_year_color(int(values.date.iloc[0].year))},
            customdata=values.date.dt.strftime("%Y-%m-%d"),
            hovertemplate="%{customdata} · %{y:,.3f}<extra>%{fullData.name}</extra>"))
    fig.update_layout(title={"text": title, "font": {"size": 14}}, height=350,
                      margin={"l": 25, "r": 15, "t": 58, "b": 35}, hovermode="x unified",
                      legend={"orientation": "h", "y": -0.18}, showlegend=len(groups)>1,
                      xaxis={"gridcolor": GRID_COLOR, "tickformat": "%m-%d" if compare != "单序列" else "%Y-%m"},
                      yaxis={"gridcolor": GRID_COLOR, "title": data["unit"].iloc[0]})
    st.plotly_chart(fig, width="stretch")


def _details(data: pd.DataFrame, key: str) -> None:
    table = data.sort_values("date", ascending=False).copy()
    table["date"] = table["date"].dt.date.astype(str)
    table["published"] = table["published"].fillna("").astype(str)
    table = table.rename(columns={"date": "截止日", "label": "指标", "value": "数值", "unit": "单位", "source": "来源", "published": "发布日", "season": "榨季", "shipment": "船期", "ice_month": "ICE挂靠"})
    columns = [c for c in ("截止日", "指标", "数值", "单位", "来源", "发布日", "榨季", "船期", "ICE挂靠") if c in table]
    table[columns] = table[columns].fillna("").astype(str)
    st.dataframe(table[columns], hide_index=True, width="stretch")
    st.download_button("下载历史明细", table[columns].to_csv(index=False).encode("utf-8-sig"), file_name=f"brazil_sugar_{key}.csv", mime="text/csv", key=f"download_{key}")


def render_brazil(snapshot: dict[str, Any]) -> None:
    frame = _series_frame(snapshot)
    st.subheader("巴西白糖基本面")
    if frame.empty:
        st.info("当前快照没有巴西系列，保留空状态。")
        return
    st.caption("统计期逐项列示 · 制糖比变动为百分点 · 累计出口与港口计划装运量分列")
    from datetime import datetime
    from agri_research_agent.sugar_research import CST
    cut = frame.loc[(frame["id"] == "brazil_unica_sugar_cum_mt") & frame["value"].notna(), "date"].max()
    if pd.notna(cut) and (datetime.now(CST).date() - cut.date()).days > 31:
        st.warning(f"UNICA 累计产糖仅到 {cut.date()}，后续报告待核。MAPA 独立展示。")
    frame["section"] = frame.apply(_section, axis=1)
    sections = [name for name in ("生产压榨", "糖醇", "出口港口", "其他巴西指标") if (frame["section"] == name).any()]
    selected_section = st.radio("研究分区", sections, horizontal=True, key="brazil_section")
    part = frame[frame["section"].eq(selected_section)]
    labels = list(dict.fromkeys(part["label"].tolist()))
    selected_label = st.selectbox("指标", labels, key=f"brazil_metric_{selected_section}")
    selected = part[part["label"].eq(selected_label)].copy()
    st.dataframe(_summary(part), hide_index=True, width="stretch")
    compare_options = ["单序列", "历年同期"]
    if selected["season"].notna().any() and selected["id"].iloc[0] != "br_export_fx":
        compare_options.insert(1, "榨季同期")
    compare = st.radio("趋势视图", compare_options, horizontal=True, key=f"brazil_compare_{selected_section}")
    _chart(selected, f"{selected_label} · {compare}", compare)
    with st.expander(f"{selected_section}历史明细"):
        _details(selected, selected_section)
