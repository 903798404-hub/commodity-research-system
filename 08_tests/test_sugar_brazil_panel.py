from __future__ import annotations

from pathlib import Path
import sys

from streamlit.testing.v1 import AppTest



ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "03_src"))
sys.path.insert(0, str(ROOT / "05_apps"))

from sugar_brazil_panel import _section, _series_frame  # noqa: E402


def _render(snapshot: dict) -> None:
    # Import inside the AppTest function so Streamlit's function runner keeps
    # the renderer's module globals available.
    from sugar_brazil_panel import render_brazil
    render_brazil(snapshot)


def _snapshot() -> dict:
    def series(sid: str, label: str, source: str, unit: str, values: list[float | None]) -> dict:
        dates = ["2026-09-15", "2026-09-30", "2026-10-15"]
        return {
            "id": sid, "label": label, "source": source, "unit": unit, "group": "巴西",
            "points": [{"date": day, "value": value, "published": day} for day, value in zip(dates, values)],
        }
    return {
        "generated_at": "2026-10-16T08:00:00+08:00",
        "series": [
            series("brazil_unica_sugar_q_10kt", "UNICA中南部双周产糖量", "UNICA_Data", "万吨", [100, None, 120]),
            series("brazil_cepea_hydrous_ethanol", "CEPEA水醇糖价", "导出数据/CEPEA", "美分/磅", [300, 305, 298]),
            series("brazil_czapp_sugar_ethanol_spread", "Czapp糖醇价差", "Czapp", "美分/磅", [20, 22, None]),
            series("brazil_port_exports", "港口出口", "港口", "万吨", [10, 12, 14]),
        ],
        "vhp": [{"date": "2026-10-15", "quote": 412, "shipment": "2026-Q4", "ice_month": "2027-03", "published": "2026-10-16"}],
    }


def test_brazil_panel_renders_sections_metrics_and_downloads() -> None:
    app = AppTest.from_function(_render, args=(_snapshot(),), default_timeout=10).run()
    assert not app.exception
    assert "生产压榨" in app.radio[0].options
    # The compact panel renders one section at a time; switch the radio to
    # verify the other section-specific views without loading all charts.
    app.radio[0].set_value("糖醇").run()
    assert not app.exception
    assert "糖醇" in app.radio[0].options
    app.radio[0].set_value("出口港口").run()
    assert not app.exception
    assert len(app.download_button) >= 1


def test_brazil_panel_preserves_empty_state() -> None:
    app = AppTest.from_function(_render, args=({"series": []},), default_timeout=10).run()
    assert not app.exception
    assert any("没有巴西系列" in item.value for item in app.info)


def test_source_priority_and_vhp_dimensions_are_not_mixed() -> None:
    import pandas as pd
    assert _section(pd.Series({"id": "brazil_williams_export_sugar", "label": "糖出口", "source": "Williams"})) == "出口港口"
    frame = _series_frame(_snapshot())
    vhp = frame[frame["source"].eq("VHP")]
    assert len(vhp) == 1 and "2026-Q4" in vhp.iloc[0]["label"] and "2027-03" in vhp.iloc[0]["label"]


def test_season_comparison_and_unit():
    snapshot = _snapshot()
    for p in snapshot["series"][0]["points"]:
        p["season"] = "2026/27"
    frame = _series_frame(snapshot)
    assert set(frame.loc[frame["source"] == "VHP", "unit"]) == {"美分/磅"}
    app = AppTest.from_function(_render, args=(snapshot,), default_timeout=20).run()
    app.radio[1].set_value("榨季同期").run()
    assert not app.exception
