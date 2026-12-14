import sys
import types

import pytest

from agri_research_agent.sugar_import_profit import prefill


def rows():
    return [
        dict(date="2026-12-14", shipment="2027-01", ice_month="2027-03", quote=-.9, published="2026-12-14"),
        dict(date="2026-12-14", shipment="2027Q1", ice_month=None, quote=-.8, published=None),
        dict(date="2026-12-14", shipment="2028-01", ice_month="2028-03", quote=-.7, published=None),
        dict(date="2026-12-14", shipment="2027-02", ice_month="2027-05", quote=-.6, published=None),
        dict(date="2026-12-14", shipment="2027-03", ice_month="2027-03", quote=None, published=None),
    ]


def test_load_snapshot_is_lazy_and_validates_vhp(monkeypatch):
    module = types.ModuleType("agri_research_agent.sugar_research")
    module.load_snapshot = lambda: {"vhp": rows()[:1]}
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert prefill.load_vhp_rows()[0]["quote"] == -.9

    module.load_snapshot = lambda: {"vhp": {}}
    with pytest.raises(ValueError):
        prefill.load_vhp_rows()


def test_candidates_reject_missing_quarter_outside_and_contract_mismatch():
    candidates = prefill.build_candidates(rows(), ["2027-01", "2027-02", "2027-03"], "2026-12-14", [
        dict(period="2027-01", quote=None, ice_contract="SBH27"),
        dict(period="2027-02", quote=None, ice_contract="SBH27"),
        dict(period="2027-03", quote=None, ice_contract="SBK27"),
    ])
    by = {c["shipment"]: c for c in candidates}
    assert by["2027-01"]["eligible"] and by["2027-01"]["default_ice_contract"] == "SBH27"
    assert by["2027Q1"]["reason"] == "季度船期不自动套用"
    assert by["2028-01"]["reason"] == "船期在当前12个月窗口外"
    assert "ICE挂靠合约不匹配" in by["2027-02"]["reason"]
    assert by["2027-03"]["reason"] == "缺少卖价"


def test_apply_only_confirmed_blanks_and_never_overwrites_manual_quote():
    candidate = prefill.build_candidates(rows()[:1], ["2027-01"], "2026-12-14", [dict(period="2027-01", quote=None, ice_contract="SBH27")])
    updated, audit = prefill.apply_prefill([dict(period="2027-01", quote=None, freight=54., ice_contract="SBH27")], candidate, [])
    assert updated[0]["quote"] is None and audit == [] and updated[0]["freight"] == 54.
    updated, audit = prefill.apply_prefill([dict(period="2027-01", quote=None, freight=54., ice_contract="SBH27")], candidate, ["2027-01"], measurement_date="2026-12-14")
    assert updated[0]["quote"] == -.9 and audit[0]["action"] == "会话预填"

    conflict = prefill.build_candidates(rows()[:1], ["2027-01"], "2026-12-14", [dict(period="2027-01", quote=-.5, ice_contract="SBH27")])
    updated, audit = prefill.apply_prefill([dict(period="2027-01", quote=-.5, freight=54., ice_contract="SBH27")], conflict, [], ["2027-01"], "2026-12-14")
    assert updated[0]["quote"] == -.5 and audit[0]["action"] == "保留人工报价"


def test_source_quote_date_must_equal_selected_measurement_day():
    candidate = prefill.build_candidates(rows()[:1], ["2027-01"], "2026-12-15", [dict(period="2027-01", quote=None, ice_contract="SBH27")])
    assert candidate[0]["eligible"] is False
    assert candidate[0]["reason"] == "未选择的报价日"
    updated, audit = prefill.apply_prefill([dict(period="2027-01", quote=None, freight=54., ice_contract="SBH27")], candidate, ["2027-01"], measurement_date="2026-12-15")
    assert updated[0]["quote"] is None and audit == []


def test_changed_actual_contract_is_authoritative_and_source_note_is_persistable():
    source_row = rows()[:1]
    actual = [dict(period="2027-01", quote=None, ice_contract="SBH27", freight=54.)]
    candidate = prefill.build_candidates(source_row, ["2027-01"], "2026-12-14", actual)
    assert candidate[0]["default_ice_contract"] == "SBH27"
    actual[0]["ice_contract"] = "SBK27"
    candidate = prefill.build_candidates(source_row, ["2027-01"], "2026-12-14", actual)
    assert candidate[0]["actual_ice_contract"] == "SBK27"
    assert not candidate[0]["eligible"]
    actual[0]["ice_contract"] = "SBH27"
    candidate = prefill.build_candidates(source_row, ["2027-01"], "2026-12-14", actual)
    updated, audit = prefill.apply_prefill(actual, candidate, ["2027-01"], measurement_date="2026-12-14")
    note = prefill.append_source_notes("人工备注", audit)
    assert updated[0]["quote"] == -.9 and "文华综合" in note and "报价日2026-12-14" in note


def test_source_note_survives_existing_monthly_store_save(tmp_path):
    from test_sugar_import_profit import research_payload
    from agri_research_agent.sugar_import_profit.store import Store

    source_row = rows()[:1]
    quote_rows = [dict(period="2027-01", quote=None, ice_contract="SBH27", freight=54.)]
    candidate = prefill.build_candidates(source_row, ["2027-01"], "2026-12-14", quote_rows)
    updated, audit = prefill.apply_prefill(quote_rows, candidate, ["2027-01"], measurement_date="2026-12-14")
    payload_value = research_payload()
    payload_value["source"] = prefill.append_source_notes(payload_value["source"], audit)
    payload_value["quotes"][0]["quote"] = updated[0]["quote"]
    store = Store(tmp_path / "sugar.sqlite3", lambda _: None)
    store.save_monthly(payload_value, expected_version=None)
    saved = store.monthly_records()[0]["payload"]
    assert "VHP预填2027-01" in saved["source"] and "文华综合" in saved["source"]
