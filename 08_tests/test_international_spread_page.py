from __future__ import annotations

import os
import re
import importlib.util
from datetime import date
from decimal import Decimal
from html import unescape
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from agri_research_agent.application.international_spreads import (
    MetricPayload,
    MetricStatus,
    SeasonalityObservation,
)
from agri_research_agent.market_data.public_current import (
    PublicCurrentError,
    PublicCurrentErrorCode,
    PublicCurrentIdentity,
    PublicCurrentTableSnapshot,
)
import pyarrow as pa


ROOT = Path(__file__).resolve().parents[1]
FORMAL_ENTRY = ROOT / "05_apps" / "streamlit_app.py"
PAGE_SOURCE = ROOT / "05_apps" / "international_spread_page.py"


def _runtime_root() -> str:
    value = os.getenv("PUBLIC_MARKET_DATA_RUNTIME_ROOT", "").strip()
    if not value:
        pytest.skip("PUBLIC_MARKET_DATA_RUNTIME_ROOT is required for page integration")
    return value


def _titles(app: AppTest) -> list[str]:
    titles = []
    for item in app.markdown:
        match = re.search(r'data-title="([^"]+)"', str(item.value))
        if match:
            titles.append(unescape(match.group(1)))
    return titles


def _base_titles(app: AppTest) -> list[str]:
    return [item.split("｜", maxsplit=1)[0] for item in _titles(app)]


def _page_module():
    spec = importlib.util.spec_from_file_location(
        "international_spread_page_style_test", PAGE_SOURCE
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(ROOT / "05_apps"))
        spec.loader.exec_module(module)
    return module


def test_seasonality_lines_reuse_month_spread_colorway_and_emphasize_ytd() -> None:
    page = _page_module()
    observations = tuple(
        SeasonalityObservation(
            date(year, 8, 1),
            year,
            "2026 YTD" if year == 2026 else str(year),
            "08-01",
            Decimal(year),
        )
        for year in range(2021, 2027)
    )
    metric = MetricPayload(
        "spread",
        "spread.test",
        "测试价差",
        "USD/T",
        1,
        1,
        observations,
        tuple(range(2021, 2027)),
        date(2026, 8, 1),
        Decimal("2026"),
        date(2026, 8, 1),
        "Reuters",
        "A - B",
        (),
        (),
        "USER_APPROVED_BUSINESS_DEFINITION",
        MetricStatus.READY,
        "exact business-date",
    )

    figure = page.build_seasonality_figure(metric)

    assert [trace.name for trace in figure.data] == [
        "2021",
        "2022",
        "2023",
        "2024",
        "2025",
        "2026 YTD",
    ]
    assert all(trace.line.color is None for trace in figure.data[:-1])
    assert all(trace.line.width == 2.0 for trace in figure.data[:-1])
    assert all(trace.opacity == 1 for trace in figure.data)
    assert figure.data[-1].line.color == page.CURRENT_YEAR_COLOR
    assert figure.data[-1].line.width == 3.4


def test_page_rejects_current_identity_change_during_payload_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page_module()
    loaded_identity = PublicCurrentIdentity(
        "new-release", "b" * 64, "lutou-goal-b-current/2", date(2026, 8, 18)
    )
    monkeypatch.setattr(page, "load_three_oil_v1", lambda: object())
    monkeypatch.setattr(
        page,
        "load_international_spread_public_current_table",
        lambda _catalog, _root, _oil: PublicCurrentTableSnapshot(
            loaded_identity,
            pa.table(
                {
                    "series_id": pa.array([], type=pa.string()),
                    "business_date": pa.array([], type=pa.date32()),
                    "value": pa.array([], type=pa.decimal128(38, 20)),
                }
            ),
            0,
        ),
    )

    with pytest.raises(PublicCurrentError) as raised:
        page._cached_page_payload("palm", "unused", "old-release", "a" * 64)

    assert raised.value.code is PublicCurrentErrorCode.INVALID_CURRENT_MANIFEST


def test_page_cache_key_changes_with_current_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page_module()
    calls: list[str] = []

    def load(_catalog, _root, _oil):
        calls.append(_root)
        return PublicCurrentTableSnapshot(
            PublicCurrentIdentity(
                _root, _root * 64, "lutou-goal-b-current/2", date(2026, 8, 18)
            ),
            pa.table(
                {
                    "series_id": pa.array([], type=pa.string()),
                    "business_date": pa.array([], type=pa.date32()),
                    "value": pa.array([], type=pa.decimal128(38, 20)),
                }
            ),
            0,
        )

    monkeypatch.setattr(page, "load_three_oil_v1", lambda: object())
    monkeypatch.setattr(page, "load_international_spread_public_current_table", load)
    monkeypatch.setattr(
        page,
        "build_international_spread_payload_from_current_table",
        lambda *_args, **_kwargs: len(calls),
    )
    page._cached_page_payload.clear()

    assert page._cached_page_payload("palm", "a", "a", "a" * 64) == 1
    assert page._cached_page_payload("palm", "a", "a", "a" * 64) == 1
    assert page._cached_page_payload("palm", "b", "b", "b" * 64) == 2
    assert calls == ["a", "b"]


def test_formal_route_renders_7_15_9_charts_and_approved_title_order(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PUBLIC_MARKET_DATA_RUNTIME_ROOT", _runtime_root())
    app = AppTest.from_file(str(FORMAL_ENTRY), default_timeout=90).run(timeout=90)
    app.session_state["selected_workspace_page"] = "国际价差"
    app.run(timeout=90)

    assert not app.exception
    assert len(app.get("plotly_chart")) == 7
    assert any(
        re.search(
            r"数据截至 2026-\d{2}-\d{2} ｜ Reuters / Oil World ｜ Public Current",
            str(item.value),
        )
        for item in app.markdown
    )
    assert any(
        'class="international-spread-freshness-note"' in str(item.value)
        for item in app.markdown
    )
    assert re.fullmatch(r"国际豆棕｜-?[\d,.]+ USD/T", _titles(app)[0])
    assert any(
        re.search(r"截至 2026-\d{2}-\d{2}", str(item.value))
        for item in app.markdown
    )
    assert _base_titles(app) == [
        "国际豆棕",
        "国际菜棕",
        "国际葵棕",
        "欧洲豆棕",
        "欧洲菜棕",
        "欧洲葵棕",
        "POGO：印尼毛棕 - ICE柴油",
    ]

    app.button_group[0].set_value("豆油").run(timeout=90)
    assert not app.exception
    assert len(app.get("plotly_chart")) == 14
    assert _base_titles(app)[:3] == [
        "国际菜豆",
        "欧洲菜豆",
        "印度国内菜豆：氢化菜油 - 精炼豆油",
    ]
    assert _base_titles(app)[-3:] == [
        "美国豆油基差",
        "RINS-D4",
        "美豆油盘面 - 阿根廷豆油（30 USD/T freight）",
    ]

    app.button_group[0].set_value("菜油").run(timeout=90)
    assert not app.exception
    assert len(app.get("plotly_chart")) == 7
    assert _base_titles(app)[-3:] == [
        "欧洲 RME 生物柴油现货",
        "欧洲葵菜价差",
        "RME 生柴溢价",
    ]


def test_oil_shortcut_allows_switching_after_first_render(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLIC_MARKET_DATA_RUNTIME_ROOT", str(tmp_path))
    app = AppTest.from_string(f"""
import sys
sys.path.insert(0, {str(ROOT / "05_apps")!r})
import streamlit as st
from international_spread_page import render_international_spread_page
render_international_spread_page(project_root=".", selected_commodity=st.session_state.pop("request", None))
""", default_timeout=40)
    app.session_state["request"] = {"international": "菜油"}
    app.run()
    assert not app.exception and app.button_group[0].value == "菜油"
    app.run()
    assert app.button_group[0].value == "菜油"
    app.button_group[0].set_value("豆油").run()
    assert not app.exception and app.button_group[0].value == "豆油"


def test_page_source_has_no_business_formula_or_provider_coupling() -> None:
    source = PAGE_SOURCE.read_text(encoding="utf-8")

    assert "22.0462" not in source
    assert "raw_value / 100" not in source
    assert "30 USD/T" not in source
    assert "oil_world_prices" not in source
    assert "provider_series_id" not in source
    assert "parse_insert_values" not in source
    assert "data_sources" not in source
    assert "connectgaps=False" in source
    assert "2026 YTD" in source
    assert "st.expander" not in source
    assert "st.popover" in source
    assert "SOURCE_DATA_UNDER_REVIEW" in source
    assert "load_international_spread_public_current" in source
    assert "load_international_spread_reference_records" not in source
    assert "SPREAD_REFERENCE_DATA_ROOT" not in source
    assert "油脂油料价格.sql" not in source
    assert 'st.columns(GRID_COLUMN_COUNT, gap="small")' in source
    assert "GRID_COLUMN_COUNT = 3" in source
    assert "st.columns(len(row.metrics)" not in source
    assert ".international-spread-freshness-note" in source
    assert ".international-spread-freshness {" in source
    assert "international-spread-freshness-note\">" in source
    assert "pogo" not in source.lower()
    assert "column_span" not in source

    for selector in (
        ".international-spread-freshness",
        ".international-spread-freshness-note",
    ):
        rule = re.search(rf"{re.escape(selector)}\s*\{{([^}}]+)\}}", source)
        assert rule is not None
        declarations = rule.group(1)
        assert "position: absolute" not in declarations
        assert "transform:" not in declarations
        assert not re.search(r"margin(?:-[a-z]+)?:\s*[^;]*-\d", declarations)

    assert '[data-testid="stPlotlyChart"] {\n  margin-top: -' not in source


def test_unavailable_reference_degrades_without_internal_path(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PUBLIC_MARKET_DATA_RUNTIME_ROOT", str(tmp_path))
    app = AppTest.from_file(str(FORMAL_ENTRY), default_timeout=20).run(timeout=20)
    app.session_state["selected_workspace_page"] = "国际价差"
    app.run(timeout=20)

    assert not app.exception
    assert len(app.warning) == 1
    assert "PUBLIC_CURRENT_UNAVAILABLE" in app.warning[0].value
    assert str(tmp_path) not in app.warning[0].value


def test_seasonality_reuses_full_metric_and_invalidates_same_date_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace
    import json

    page = _page_module()
    day = date(2026, 8, 17)
    observation = SeasonalityObservation(day, 2026, "2026 YTD", "08-17", Decimal("0"))
    metric = MetricPayload(
        "spread", "spread.cache-behavior", "缓存回归", "USD/T", 1, 1,
        (observation,), (2026,), day, Decimal("0"), day, "Reuters", "A - B",
        (), (), "USER_APPROVED_BUSINESS_DEFINITION", MetricStatus.READY,
        "same-date revision must remain visible",
    )
    calls = []
    original_reference = page._reference_date

    def reference(value):
        calls.append(value)
        return original_reference(value)

    monkeypatch.setattr(page, "_reference_date", reference)
    first = page.build_seasonality_figure(metric)
    expected = first.to_json()
    first.data[0].y = [999]
    again = page.build_seasonality_figure(metric)
    assert calls == [day]
    assert again.to_json() == expected
    assert tuple(again.data[0].y) == (0.0,)

    revised = replace(
        metric, observations=(replace(observation, value=Decimal("-1.25")),),
        latest_value=Decimal("-1.25"),
    )
    updated = page.build_seasonality_figure(revised)
    assert calls == [day, day]
    assert tuple(updated.data[0].y) == (-1.25,)
    assert json.loads(updated.to_json()) == json.loads(
        page.build_seasonality_figure.__wrapped__(revised).to_json()
    )
