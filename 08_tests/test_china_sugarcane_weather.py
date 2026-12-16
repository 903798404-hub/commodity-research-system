"""Contract tests for the two externally hosted, read-only cane weather readers."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest


ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "05_apps/china_sugarcane_weather/app.py"


@pytest.fixture
def reader(monkeypatch, tmp_path):
    """Bind only service imports here. Use the repository's actual seasonal renderer."""
    monkeypatch.syspath_prepend(str(ROOT / "05_apps"))
    import crop_weather_page

    run = pd.Timestamp("2026-12-29 12:00")
    window = {"start": "2026-12-30", "end": "2027-01-02"}
    metadata = {
        "windows": {"测试时段": window}, "forecast_start_date_bjt": window["start"],
        "prepared_at_utc": "2026-12-29T12:00Z", "snapshot_id": tmp_path.name,
    }
    support = SimpleNamespace(
        CURRENT_YEAR=2026, FORECAST_END=window["end"], HISTORY_END="2026-12-29",
        GAP_NOTE="", GAPS=[], HISTORY_NOTE="IFS", META=metadata, RUN_BJT="2026-12-29 20:00",
        RUN_UTC=run, WINDOWS={"测试时段": ("12月30日—1月2日", "", "")},
        fixed_baseline=lambda fig, records, region, cumulative: fig,
    )
    snapshot = SimpleNamespace(
        ROOT=tmp_path, SNAPSHOT=tmp_path, load_snapshot=None, load_annual_records=None,
        window_rows=lambda data, window: data["periods"],
    )
    quality = SimpleNamespace(
        number=lambda v: "—" if pd.isna(v) else f"{v:.1f}", percent=lambda v: f"{v:+.1%}",
        direction=lambda ec, gfs: "降水", preserve_cumulative_gaps=None, quality_note=lambda quality: "",
    )
    soil = SimpleNamespace(DEPTH_OPTIONS={}, load_soil=None, render_soil_notes=None, soil_figure=None, soil_summary=None)
    for name, module in {
        "daily_support": support, "weather_data": snapshot, "quality_display": quality,
        "palm_chart_renderer": crop_weather_page, "soil_weather": soil,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("cane_reader", ENTRY)
    page = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(page)
    return page, snapshot


def samples(region):
    history = pd.DataFrame({
        "region": region, "date": pd.date_range("2026-12-27", periods=3),
        "temperature_min_c": [-1.0, np.nan, 0.0], "temperature_max_c": 20,
        "source_model": "ecmwf_ifs", "source_type": "历史模式值",
    })
    forecast = pd.DataFrame({
        "region": region, "valid_date_bjt": ["2026-12-30", "2026-12-31", "2027-01-01", "2027-01-02"] * 2,
        "model": ["EC"] * 4 + ["GFS"] * 4, "source_model": ["ecmwf_ifs025"] * 4 + ["gfs_global"] * 4,
        "source_type": "模式预报", "temperature_min_c": [0, -3, -2, 1, 1, 0, 2, 3],
        "temperature_max_c": 25, "precipitation_mm": 1.0,
    })
    return history, forecast


@pytest.mark.parametrize("province", ["广西", "云南"])
def test_minimum_is_a_daily_series_with_real_zero_negative_and_year_wrap(reader, province):
    page, _ = reader
    history, forecast = samples(province)
    before = forecast.copy()
    records = page.minimum_records(history, forecast)
    pd.testing.assert_frame_equal(forecast, before)
    assert set(records.metric) == {"temperature_min"}
    assert records.loc[records.model == "ECMWF", "forecast_run_at"].eq(page.RUN_UTC).all()
    assert records.loc[records.model == "GFS", "source_model"].eq("gfs_global").all()
    chart = page.figure_for(
        {"records": {"temperature_min": records}}, SimpleNamespace(key=province),
        "最低气温", page.chart_config(province),
    )
    assert chart.layout.yaxis.title.text == "最低气温（℃）"
    traces = {trace.name: trace for trace in chart.data}
    np.testing.assert_allclose(traces["2026"].y, [-1, np.nan, 0])
    np.testing.assert_allclose(traces["EC预测"].y, [0, -3, np.nan, -2, 1])
    np.testing.assert_allclose(traces["GFS预测"].y, [1, 0, np.nan, 2, 3])
    assert all(not trace.connectgaps for trace in chart.data)


def test_table_preserves_selected_dates_model_order_and_missing_values(reader):
    page, _ = reader
    _, daily = samples("广西")
    daily.loc[1, "temperature_min_c"] = np.nan
    window = {"start": "2026-12-31", "end": "2027-01-01"}
    table = page.minimum_table(daily.iloc[::-1], ["广西", "南宁市"], window)
    assert list(table.columns) == ["地区", "模式", "12-31", "01-01"]
    assert table["模式"].tolist() == ["EC", "GFS", "EC", "GFS"]
    assert pd.isna(table.loc[0, "12-31"]) and table.loc[1, "12-31"] == 0
    assert table.loc[0, "01-01"] == -2 and table.loc[2:, "12-31"].isna().all()


@pytest.mark.parametrize("province, audit", [("广西", "实测降水核验"), ("云南", "面积与权重核验")])
def test_service_switch_and_summary(reader, province, audit):
    page, service = reader
    history, daily = samples(province)
    periods = pd.DataFrame({
        "region": province, "model": ["EC", "GFS"], "precipitation_mm": 4.0,
        "normal_precipitation_mm": 4.0, "rain_anomaly_fraction": 0.0,
        "temperature_max_c": 25.0, "normal_temperature_max_c": 22.0,
        "temperature_min_c": [-1.0, 1.5], "normal_temperature_min_c": 2.0,
    })
    cities = pd.DataFrame(columns=["city_name", "city_weight", "point_count", "area_10kmu"])
    points = pd.DataFrame(columns=["point_id", "city_name", "sample_name", "longitude", "latitude", "province_point_weight"])
    for name, frame in [("city_weights", cities), ("point_weights", points), ("weather_results", periods)]:
        frame.to_csv(service.SNAPSHOT / f"{name}.csv", index=False)
    service.load_snapshot = lambda: {
        "manifest": page.META, "cities": cities, "all_cities": cities, "points": points,
        "periods": periods, "annual": history, "daily": daily, "forecast_quality": {},
    }
    rain = pd.concat([
        history.assign(data_type="observed", model="", value=0.0),
        daily.assign(data_type="forecast", date=pd.to_datetime(daily.valid_date_bjt),
                     model=daily.model.replace({"EC": "ECMWF"}), value=1.0),
    ]).assign(country=province, forecast_run_at=page.RUN_UTC, source_updated_at=page.RUN_UTC)
    service.load_annual_records = lambda data: {"records": {"precipitation": rain}}
    app = AppTest.from_file(str(ENTRY), default_timeout=25).run()
    assert not app.exception and not app.error
    metric = app.radio(key="metric_daily_first")
    assert metric.options == ["单日降雨", "土壤墒情", "累计降雨", "最高气温", "最低气温", audit]
    assert metric.value == "单日降雨"
    metric.set_value("最低气温").run()
    assert not app.exception and not app.error
    assert len(app.get("plotly_chart")) == 1
    assert app.dataframe[0].value["12-31"].tolist() == [-3, 0]
    summary = next(m.value for m in app.markdown if 'class="summary"' in m.value)
    assert "平均日最高气温 EC 25.0℃" in summary
    assert "平均日最低气温 EC -1.0℃、GFS 1.5℃，历史同期 2.0℃" in summary
