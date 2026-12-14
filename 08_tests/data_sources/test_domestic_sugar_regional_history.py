from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from agri_research_agent.data_sources.domestic_sugar_history import SugarHistoryError, file_sha256
from agri_research_agent.data_sources.domestic_sugar_history import load_sugar_history, reconcile_regional_history
from agri_research_agent.data_sources.domestic_sugar_regional_history import (
    REGIONS, build_regional_basis, load_regional_history, resolve_regional_history,
)
from agri_research_agent.pipelines.domestic_sugar_regional_history import prepare_regional_sugar_history

# Collection can start in this directory before pytest has imported root tests.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest_plugins = ["data_sources.test_domestic_sugar_history"]


@pytest.fixture
def regional_workbook(tmp_path):
    path = tmp_path / "钢联三地.xlsx"
    w = openpyxl.Workbook(); s = w.active; s.title = "导出数据"
    s.append(["钢联数据"])
    s.append(["指标名称", *[f"白糖：现货价：{region}（日）" for region in REGIONS]])
    s.append(["频度", "日", "日", "日"])
    s.append(["指标描述", *["当地贸易商报价平均值"] * 3])
    for date, prices in [
        ("2023-01-03", [6100, 6000, 6050]), ("2024-02-29", [6000, 5900, 5950]),
        ("2026-09-30", [5180, 5100, 5160]), ("2026-10-09", [5280, 5180, 5230]),
        ("2026-10-10", [5330, None, 5270]), ("2026-10-12", [5330, 5215, 5290]),
    ]:
        s.append([dt.datetime.fromisoformat(date), *prices])
    w.save(path); w.close()
    return path


@pytest.fixture
def regional_root(regional_workbook, prepared_root, tmp_path):
    root = tmp_path / "regional"
    prepare_regional_sugar_history(regional_workbook, file_sha256(regional_workbook), prepared_root, root)
    return root


def test_reconciliation_updates_spot_without_inventing_futures_or_mutating_sources(regional_root, prepared_root):
    base = load_sugar_history(prepared_root)
    regional = load_regional_history(regional_root)
    before = {str(p): file_sha256(p) for root in (prepared_root, regional_root) for p in root.rglob("*") if p.is_file()}
    combined = reconcile_regional_history(base, regional)
    assert combined.spot.iloc[-1].business_date == pd.Timestamp("2026-10-12")
    assert combined.spot.iloc[-1].cash_price == 5330
    latest = combined.nearest_basis.loc[combined.nearest_basis.business_date.eq("2026-10-12")]
    assert len(latest) == 3 and latest.basis.isna().all()
    assert base.spot.iloc[-1].business_date == pd.Timestamp("2026-10-10")
    assert before == {str(p): file_sha256(p) for root in (prepared_root, regional_root) for p in root.rglob("*") if p.is_file()}


def test_reconciliation_uses_only_actual_mapped_contract_close(regional_root, prepared_root):
    from dataclasses import replace
    regional = load_regional_history(regional_root)
    rows = regional.daily.copy()
    mask = rows.business_date.eq("2026-10-12")
    rows.loc[mask, "ts_code"] = "SR2701.ZCE"
    rows.loc[mask, "futures_price"] = 5330
    rows.loc[mask, "basis"] = rows.loc[mask, "cash_price"] - 5330
    result = reconcile_regional_history(load_sugar_history(prepared_root), replace(regional, daily=rows))
    latest = result.nearest_basis.loc[result.nearest_basis.business_date.eq("2026-10-12")].set_index("delivery_month")
    assert latest.loc[1, "basis"] == 0
    assert latest.loc[[5, 9], "basis"].isna().all()
    assert result.main_basis.iloc[-1].basis == 0
    assert result.fixed_basis.loc[result.fixed_basis.business_date.eq("2026-10-12"), "ts_code"].tolist() == ["SR2701.ZCE"]


def test_reconciliation_does_not_fill_a_new_capture_null_from_old_quotes(regional_root, prepared_root):
    from dataclasses import replace
    regional = load_regional_history(regional_root)
    rows = regional.daily.copy()
    mask = rows.business_date.eq("2026-10-09") & rows.region.eq("柳州")
    rows.loc[mask, ["cash_price", "basis"]] = float("nan")
    result = reconcile_regional_history(load_sugar_history(prepared_root), replace(regional, daily=rows))
    assert result.spot.loc[result.spot.business_date.eq("2026-10-09"), "cash_price"].isna().all()
    assert result.fixed_basis.loc[result.fixed_basis.business_date.eq("2026-10-09"), "basis"].isna().all()


def test_monitor_uses_same_source_view_and_keeps_contract_dates_independent(regional_root, prepared_root, tmp_path):
    import shutil
    from datetime import datetime, timezone
    from agri_research_agent.monitoring.observations import Inputs, Reader
    from agri_research_agent.monitoring.catalog import BY_ID
    data = tmp_path / "monitor-data"
    shutil.copytree(prepared_root, data / "processed/domestic_sugar_history")
    shutil.copytree(regional_root, data / "processed/domestic_sugar_regional_history")
    reader = Reader(Inputs(data, *([tmp_path] * 6)), datetime(2026, 10, 13, tzinfo=timezone.utc))
    observation = reader.read("sugar_basis")
    assert observation.extra["series_dates"] == {"spot": "2026-10-12", "main_basis": "2026-10-09",
                                                "fixed_01": "2026-10-09", "fixed_05": "2026-10-09", "fixed_09": "2026-10-09"}
    assert observation.actual == "2026-10-09"
    assert BY_ID["sugar_basis"].pages == ("sugar_basis", "sugar_research")
    assert BY_ID["sugar_basis"].manual and BY_ID["sugar_basis"].job is None


@pytest.mark.parametrize("field,value", [("cash_price", 5281), ("futures_price", 5492), ("ts_code", "SR2705.ZCE")])
def test_reconciliation_rejects_conflicting_source_history(regional_root, prepared_root, field, value):
    from dataclasses import replace
    regional = load_regional_history(regional_root)
    rows = regional.daily.copy()
    rows.loc[rows.business_date.eq("2026-10-09") & rows.region.eq("柳州"), field] = value
    with pytest.raises(SugarHistoryError, match="冲突"):
        reconcile_regional_history(load_sugar_history(prepared_root), replace(regional, daily=rows))


def test_exact_same_day_shared_contract_and_missing_weekend(regional_root):
    daily = load_regional_history(regional_root).daily
    oct9 = daily.loc[daily.business_date.eq("2026-10-09")].set_index("region")
    assert oct9.ts_code.eq("SR2701.ZCE").all()
    assert oct9.futures_price.eq(5491).all()
    assert oct9.basis.to_dict() == {"乌鲁木齐": -261, "昆明": -311, "柳州": -211}
    weekend = daily.loc[daily.business_date.eq("2026-10-10")]
    assert weekend.basis.isna().all() and weekend.futures_price.isna().all()
    assert pd.isna(weekend.set_index("region").loc["昆明", "cash_price"])
    early = daily.loc[daily.business_date.eq("2023-01-03")]
    assert early.ts_code.eq("SR2303.ZCE").all()
    assert len(daily) == 18


def test_preparation_preserves_both_inputs_and_is_idempotent(regional_root, regional_workbook, prepared_root):
    spot_hash = file_sha256(regional_workbook)
    old_pointer = file_sha256(prepared_root / "current.json")
    old_files = {str(p): file_sha256(p) for p in prepared_root.rglob("*") if p.is_file()}
    regional_files = {str(p): file_sha256(p) for p in regional_root.rglob("*") if p.is_file()}
    assert prepare_regional_sugar_history(regional_workbook, spot_hash, prepared_root, regional_root)["status"] == "NO_CHANGE"
    assert file_sha256(regional_workbook) == spot_hash and file_sha256(prepared_root / "current.json") == old_pointer
    assert old_files == {str(p): file_sha256(p) for p in prepared_root.rglob("*") if p.is_file()}
    assert regional_files == {str(p): file_sha256(p) for p in regional_root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("cell,value,reason", [("B4", "含税车板价", "口径"), ("C2", "白糖：一级：市场价：昆明（日）", "指标"), ("D8", 0, "价格"), ("B8", "5280-5290", "数值")])
def test_source_definition_and_invalid_prices_are_rejected(regional_workbook, prepared_root, tmp_path, cell, value, reason):
    w = openpyxl.load_workbook(regional_workbook); w.active[cell] = value; w.save(regional_workbook); w.close()
    root = tmp_path / "bad"
    with pytest.raises(SugarHistoryError, match=reason):
        prepare_regional_sugar_history(regional_workbook, file_sha256(regional_workbook), prepared_root, root)
    assert not root.exists()


def test_tampered_content_is_rejected(regional_root):
    path, _ = resolve_regional_history(regional_root)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(SugarHistoryError, match="身份"):
        load_regional_history(regional_root)


def test_duplicate_mapping_rejected_and_zero_basis_preserved(regional_root):
    path, _ = resolve_regional_history(regional_root)
    p = json.loads(path.read_text(encoding="utf-8"))
    spots, main = pd.DataFrame(p["spot_records"]), pd.DataFrame(p["main_records"])
    spots.loc[spots.business_date.eq("2026-10-09") & spots.region.eq("柳州"), "cash_price"] = 5491
    result = build_regional_basis(spots, main)
    assert result.loc[result.business_date.eq("2026-10-09") & result.region.eq("柳州"), "basis"].iloc[0] == 0
    with pytest.raises(SugarHistoryError, match="重复"):
        build_regional_basis(spots, pd.concat([main, main.iloc[[0]]]))


@pytest.mark.parametrize("field,value,reason", [("source_cell", "C5", "单元格"), ("cash_price", True, "布尔")])
def test_wrong_source_column_and_boolean_prices_rejected(regional_root, field, value, reason):
    path, _ = resolve_regional_history(regional_root)
    payload = json.loads(path.read_text(encoding="utf-8"))
    spots = pd.DataFrame(payload["spot_records"]).astype(object)
    spots.loc[0, field] = value
    with pytest.raises(SugarHistoryError, match=reason):
        build_regional_basis(spots, pd.DataFrame(payload["main_records"]))


def extension(path, close=5518, date="20261012"):
    p = dict(mapping=dict(code=0, data=dict(fields=["ts_code", "trade_date", "mapping_ts_code"], items=[["SR.ZCE", date, "SR2701.ZCE"]])),
        daily=dict(code=0, data=dict(fields=["ts_code", "trade_date", "close"], items=[["SR2701.ZCE", date, close]])))
    path.write_text(json.dumps(p), encoding="utf-8")
    return path


def test_extension_uses_actual_mapped_close_and_rejects_historical_conflict(regional_workbook, prepared_root, tmp_path):
    extra = extension(tmp_path / "extension.json")
    root = tmp_path / "extended"
    prepare_regional_sugar_history(regional_workbook, file_sha256(regional_workbook), prepared_root, root,
        main_extension=extra, extension_sha256=file_sha256(extra))
    rows = load_regional_history(root).daily
    oct12 = rows.loc[rows.business_date.eq("2026-10-12")].set_index("region")
    assert oct12.basis.to_dict() == {"乌鲁木齐": -228, "昆明": -303, "柳州": -188}
    extension(extra, close=5492, date="20261009")
    with pytest.raises(SugarHistoryError, match="冲突"):
        prepare_regional_sugar_history(regional_workbook, file_sha256(regional_workbook), prepared_root, tmp_path / "conflict",
            main_extension=extra, extension_sha256=file_sha256(extra))


def test_different_snapshot_does_not_replace_candidate(regional_root, regional_workbook, prepared_root):
    original = file_sha256(regional_root / "current.json")
    w = openpyxl.load_workbook(regional_workbook); w.active["B8"] = 5300; w.save(regional_workbook); w.close()
    with pytest.raises(SugarHistoryError, match="不同快照"):
        prepare_regional_sugar_history(regional_workbook, file_sha256(regional_workbook), prepared_root, regional_root)
    assert file_sha256(regional_root / "current.json") == original
