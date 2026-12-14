"""Strictly read the local research projection; no I/O on import."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re

CST = timezone(timedelta(hours=8))
LIMIT = 16 * 1024 * 1024
SCHEMA = "sugar-research/1"


def research_dir(root=None):
    if root is None:
        root = os.getenv("PUBLIC_MARKET_DATA_RUNTIME_ROOT") or Path(__file__).resolve().parents[2] / "01_data"
    return Path(root) / "processed/sugar_research"


def packed(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()


def digest(obj):
    return sha256(packed(obj)).hexdigest()


def _check(flag):
    if not flag:
        raise ValueError("白糖研究数据字段、日期、单位或唯一键不符合约定")


def _day(text, end):
    _check(isinstance(text, str) and date.fromisoformat(text).isoformat() == text
           and "1900-01-01" <= text <= end)


def _number(n):
    _check(n is None or (type(n) in (int, float) and abs(n) < 1e15 and math.isfinite(n)))


def clean_text(value, max_length=60):
    _check(isinstance(value, str) and 0 < len(value) <= max_length
           and value.isprintable() and not re.search(r'[<>\\:|]|//|\.\.', value))


def validate(payload, now=None):
    now = now or datetime.now(CST)
    _check(type(payload) is dict and set(payload) == {"schema", "series", "vhp", "generated_at", "events"})
    _check(payload["schema"] == SCHEMA)
    stamp = datetime.fromisoformat(payload["generated_at"])
    _check(stamp.tzinfo and stamp <= now + timedelta(minutes=5))
    end = stamp.astimezone(CST).date().isoformat()
    seen = set()
    _check(type(payload["series"]) is list and 1 <= len(payload["series"]) <= 150)
    for row in payload["series"]:
        _check(set(row) == {"id", "label", "source", "unit", "group", "points"})
        _check(re.fullmatch("[a-zA-Z0-9_]{2,64}", row["id"]) and row["id"] not in seen)
        seen.add(row["id"])
        for key in ("label", "source", "unit"):
            clean_text(row[key])
        _check(row["group"] in ("巴西", "印度", "中国", "泰国"))
        _check(type(row["points"]) is list and any(p.get("value") is not None for p in row["points"]))
        last = ""
        for p in row["points"]:
            _check({"date", "value"} <= set(p) <= {"date", "value", "published", "season"})
            _day(p["date"], end)
            _check(p["date"] > last)
            last = p["date"]
            _number(p["value"])
            if p.get("published") is not None:
                _day(p["published"], end)
            if p.get("season") is not None:
                clean_text(p["season"], 22)
    vkeys = set()
    _check(type(payload["vhp"]) is list and bool(payload["vhp"]))
    for row in payload["vhp"]:
        _check({"date", "quote", "shipment", "ice_month"} <= set(row)
               <= {"date", "quote", "shipment", "ice_month", "published"})
        _day(row["date"], end)
        if row.get("published") is not None:
            _day(row["published"], end)
        _number(row["quote"])
        _check(re.fullmatch(r"20\d\d(?:-(?:0[1-9]|1[0-2])|Q[1-4])", row["shipment"]))
        _check(row["ice_month"] is None or re.fullmatch(r"20\d\d-(03|05|07|10)", row["ice_month"]))
        key = row["date"], row["shipment"]
        _check(key not in vkeys)
        vkeys.add(key)
    _check(isinstance(payload["events"], list) and len(payload["events"]) <= 500)
    for event in payload["events"]:
        _check(set(event) == {"start", "end", "country", "topic", "kind", "release"})
        for k in ("start", "end"):
            _day(event[k], "2099-12-31")
        if event["release"]:
            _day(event["release"], "2099-12-31")
        _check(event["start"] <= event["end"])
        for k in ("country", "topic", "kind"):
            clean_text(event[k])
    _check(len(packed(payload)) <= LIMIT)
    return payload


def load_snapshot(root=None):
    directory = research_dir(root)
    path = directory / "current.json"
    try:
        _check(not directory.is_symlink() and not path.is_symlink())
        if not path.exists():
            return {}
        _check(path.stat().st_size <= LIMIT + 256)
        envelope = json.loads(path.read_bytes())
        _check(envelope["sha256"] == digest(envelope["payload"]))
        return validate(envelope["payload"])
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError, OSError) as exc:
        raise ValueError("研究快照校验失败") from exc


def checks_calendar(today: date, days: int, events):
    last = today + timedelta(days=days - 1)
    result = []
    for item in events:
        start, end = item["start"], item["end"]
        if start <= last.isoformat() and end >= today.isoformat():
            result.append((max(today.isoformat(), start), item["country"], item["topic"],
                           item["kind"], start if start == end else start + " 至 " + end,
                           item["release"] or "未定"))
    for offset in range(days):
        day = today + timedelta(days=offset)
        stamp = day.isoformat()
        result.append((stamp, "综合", "逐项核查本地正式表与网站", "例行核查", stamp + " 16:00", "—"))
        if day.weekday() < 5:
            result.append((stamp, "中国", "郑糖、ICE、汇率行情归档", "计划窗口", stamp + " 15:15", "交易日适用"))
        if day.weekday() == 5:
            result.append((stamp, "巴西", "ANP、CEPEA、UNICA、MAPA、Williams 等", "每周核查",
                           stamp + " 09:00", "按来源核实"))
    return sorted(result, key=lambda r: (r[0], r[4]))
