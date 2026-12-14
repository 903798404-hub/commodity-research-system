from datetime import datetime
import importlib.util
import json
from pathlib import Path

import pytest

from agri_research_agent import sugar_research


ROOT = Path(__file__).resolve().parents[1]


def sync_module():
    path = ROOT / "04_scripts" / "sync_sugar_research.py"
    spec = importlib.util.spec_from_file_location("sync_sugar_research_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def payload(*, generated="2024-12-14T12:00:00+08:00", extra=False):
    value = {
        "schema": "sugar-research/1",
        "generated_at": generated,
        "series": [{
            "id": "brazil_area", "label": "巴西面积", "source": "test",
            "unit": "ha", "group": "巴西",
            "points": [{"date": "2024-12-13", "value": 10., "published": "2024-12-14"}],
        }],
        "vhp": [{"date": "2024-12-13", "shipment": "2027-01", "ice_month": "2027-03",
                 "quote": -.9, "published": "2024-12-14"}],
        "events": [{"start": "2024-12-14", "end": "2024-12-14", "country": "巴西",
                     "topic": "test", "kind": "例行", "release": None}],
    }
    if extra:
        value["series"][0]["points"].append({"date": "2024-12-14", "value": 11.})
        value["vhp"].append({"date": "2024-12-14", "shipment": "2027-02", "ice_month": "2027-05",
                              "quote": -.8, "published": "2024-12-14"})
    return value


def research_root(tmp_path):
    path = tmp_path / "processed" / "sugar_research"
    path.mkdir(parents=True)
    return path


def test_validate_accepts_synthetic_snapshot_and_rejects_tampering():
    value = payload()
    assert sugar_research.validate(value, datetime.fromisoformat("2024-12-14T12:01:00+08:00")) == value
    bad = dict(value, generated_at="2024-12-14T12:00:00+08:00")
    bad["vhp"] = [dict(value["vhp"][0], quote="tampered")]
    with pytest.raises(ValueError):
        sugar_research.validate(bad, datetime.fromisoformat("2024-12-14T12:01:00+08:00"))


def test_read_missing_and_corrupt_snapshot(tmp_path):
    assert sugar_research.load_snapshot(tmp_path) == {}
    directory = research_root(tmp_path)
    current = directory / "current.json"
    current.write_text(json.dumps({"payload": payload(), "sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(ValueError, match="研究快照校验失败"):
        sugar_research.load_snapshot(tmp_path)


def test_publish_cas_previous_rollback_and_repeat_is_idempotent(tmp_path):
    sync = sync_module()
    research_root(tmp_path)
    first = payload()
    assert sync.publish(tmp_path, first, sugar_research.digest({})) == "PUBLISHED"
    directory = sugar_research.research_dir(tmp_path)
    names = sorted(p.name for p in directory.iterdir())
    assert names == ["current.json"]
    first_current = (directory / "current.json").read_bytes()
    assert sync.publish(tmp_path, first, sugar_research.digest(first)) == "NO_CHANGE"
    assert sorted(p.name for p in directory.iterdir()) == names
    assert (directory / "current.json").read_bytes() == first_current

    second = payload(extra=True)
    assert sync.publish(tmp_path, second, sugar_research.digest(first)) == "PUBLISHED"
    assert (directory / "previous.json").read_bytes() == first_current
    assert sugar_research.load_snapshot(tmp_path) == second
    with pytest.raises(ValueError, match="正式版本已变化"):
        sync.publish(tmp_path, payload(generated="2024-12-14T12:01:00+08:00", extra=True), "f" * 64)


def test_publish_restores_current_when_post_write_readback_fails(tmp_path, monkeypatch):
    sync = sync_module()
    research_root(tmp_path)
    first = payload()
    sync.publish(tmp_path, first, sugar_research.digest({}))
    directory = sugar_research.research_dir(tmp_path)
    before = (directory / "current.json").read_bytes()
    original_read = sync.load_snapshot
    calls = []

    def fail_after_write(root):
        calls.append(True)
        if len(calls) == 2:
            raise ValueError("synthetic readback failure")
        return original_read(root)

    monkeypatch.setattr(sync, "load_snapshot", fail_after_write)
    with pytest.raises(ValueError, match="synthetic readback failure"):
        sync.publish(tmp_path, payload(extra=True), sugar_research.digest(first))
    assert (directory / "current.json").read_bytes() == before


def test_check_history_rejects_series_or_vhp_history_loss():
    sync = sync_module()
    old = payload(extra=True)
    missing_point = payload()
    with pytest.raises(ValueError, match="历史覆盖回退"):
        sync.check_history(old, missing_point)
    missing_vhp = payload()
    missing_vhp["vhp"] = []
    with pytest.raises(ValueError, match="历史船期缺项"):
        sync.check_history(payload(), missing_vhp)
    changed = payload()
    changed["series"][0]["unit"] = "吨"
    with pytest.raises(ValueError, match="系列缺失或口径变化"):
        sync.check_history(payload(), changed)


def test_calendar_distinguishes_release_and_review_dates():
    from datetime import date
    event = dict(start="2026-12-23", end="2026-12-23", country="巴西",
                 topic="CONAB", kind="计划核查", release="2026-12-22")
    items = sugar_research.checks_calendar(date(2026, 12, 14), 14, [event])
    matched = [r for r in items if r[2] == "CONAB"]
    assert len(matched) == 1
    assert matched[0][0] == "2026-12-23" and matched[0][-1] == "2026-12-22"
    assert not any(r[2] == "CONAB" for r in sugar_research.checks_calendar(date(2026, 12, 14), 7, [event]))
