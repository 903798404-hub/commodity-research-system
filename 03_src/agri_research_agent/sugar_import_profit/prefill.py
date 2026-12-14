"""Explicit, session-only prefill helpers for Brazil VHP quotes.

The reader is deliberately lazy: deployments without the optional local
research snapshot continue to render the existing import-profit page.
"""
from __future__ import annotations

from datetime import date
import math
import re

from .model import MONTH_CODES, default_mapping

SOURCE = "文华综合 巴西VHP桑托斯港FOB卖价"


def load_vhp_rows():
    """Return validated VHP rows, or an empty list when no snapshot is present."""
    try:
        from agri_research_agent.sugar_research import load_snapshot
    except ModuleNotFoundError:
        return []
    snapshot = load_snapshot()
    if snapshot is None:
        return []
    if not isinstance(snapshot, dict):
        raise ValueError("白糖VHP快照结构无效")
    rows = snapshot.get("vhp", [])
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError("白糖VHP报价结构无效")
    return [_validate_row(row) for row in rows]


def _validate_row(row):
    if not isinstance(row, dict):
        raise ValueError("白糖VHP报价记录无效")
    clean = dict(row)
    for key in ("date", "published"):
        value = clean.get(key)
        if value is not None:
            try:
                clean[key] = date.fromisoformat(value).isoformat()
            except (TypeError, ValueError):
                raise ValueError("白糖VHP报价日期无效") from None
    if not isinstance(clean.get("date"), str):
        raise ValueError("白糖VHP报价日期缺失")
    shipment = clean.get("shipment")
    if not isinstance(shipment, str) or not re.fullmatch(r"\d{4}(?:-(?:0[1-9]|1[0-2])|-?Q[1-4])", shipment):
        raise ValueError("白糖VHP船期无效")
    ice_month = clean.get("ice_month")
    if ice_month is not None:
        try:
            date.fromisoformat(ice_month + "-01")
        except (TypeError, ValueError):
            raise ValueError("白糖VHP原糖月份无效") from None
    quote = clean.get("quote")
    if quote is not None and (isinstance(quote, bool) or not isinstance(quote, (int, float)) or not math.isfinite(quote)):
        raise ValueError("白糖VHP卖价无效")
    return clean


def quote_dates(rows):
    return sorted({r["date"] for r in rows if r.get("date")}, reverse=True)


def _ice_contract(ice_month):
    if not ice_month:
        return None
    year, month = map(int, ice_month.split("-"))
    return f"SB{MONTH_CODES.get(month, '')}{year % 100:02}" if month in MONTH_CODES else None


def build_candidates(rows, periods, source_date, existing_quotes):
    """Build displayable candidates without mutating records or session state."""
    period_set = set(periods)
    existing = {r["period"]: r for r in existing_quotes}
    result = []
    for row in rows:
        shipment = row["shipment"]
        period = shipment if re.fullmatch(r"\d{4}-\d{2}", shipment) else None
        source_contract = _ice_contract(row.get("ice_month"))
        default_contract = default_mapping(period)[0] if period else None
        reason = None
        if row.get("date") != source_date:
            reason = "未选择的报价日"
        elif row.get("quote") is None:
            reason = "缺少卖价"
        elif "沐甜" in " ".join(str(row.get(k, "")) for k in ("source", "provider", "name")):
            reason = "沐甜来源不自动套用"
        elif period is None:
            reason = "季度船期不自动套用"
        elif period not in period_set:
            reason = "船期在当前12个月窗口外"
        actual_contract = (existing.get(period) or {}).get("ice_contract") if period else None
        if reason is None and (not source_contract or source_contract != actual_contract):
            reason = "ICE挂靠合约不匹配，需先修改挂靠或拒绝"
        elif reason is None and (existing.get(period) or {}).get("quote") is not None:
            reason = "已有人工报价，保留原报价"
        result.append(dict(period=period or shipment, shipment=shipment, quote=row.get("quote"),
                           source_ice_contract=source_contract, default_ice_contract=default_contract,
                           actual_ice_contract=actual_contract,
                           contract_match=bool(period and source_contract and source_contract == actual_contract),
                           source_date=row.get("date"), published=row.get("published"), source=SOURCE,
                           existing_quote=(existing.get(period) or {}).get("quote"), eligible=reason is None, reason=reason,
                           raw=dict(row)))
    return result


def apply_prefill(quotes, candidates, confirmed_periods=(), confirmed_conflicts=(), measurement_date=None):
    """Apply only confirmed blank rows; existing manual quotes are immutable."""
    selected = set(confirmed_periods)
    by_period = {r["period"]: r for r in candidates}
    updated = [dict(r) for r in quotes]
    audit = []
    for row in updated:
        candidate = by_period.get(row["period"])
        if not candidate:
            continue
        if measurement_date is not None and candidate.get("source_date") != measurement_date:
            continue
        if row.get("ice_contract") != candidate.get("source_ice_contract"):
            continue
        if row.get("quote") is not None:
            if row["period"] in set(confirmed_conflicts):
                audit.append(dict(period=row["period"], action="保留人工报价", previous_quote=row.get("quote"),
                                  candidate_quote=candidate.get("quote"), evidence=candidate))
            continue
        if row["period"] in selected and candidate.get("eligible"):
            previous = row.get("quote")
            row["quote"] = candidate["quote"]
            audit.append(dict(period=row["period"], action="会话预填", previous_quote=previous,
                              candidate_quote=candidate.get("quote"), evidence=candidate))
    return updated, audit


def append_source_notes(source, audit):
    """Persist concise VHP provenance in the existing user-visible source note."""
    if not audit:
        return source
    note = "；".join(
        f"VHP预填{item['period']}={item['candidate_quote']}，来源{item['evidence']['source']}"
        f"，报价日{item['evidence']['source_date']}，船期{item['evidence']['shipment']}"
        f"，文华ICE {item['evidence']['source_ice_contract'] or '缺值'}"
        f"，发布日{item['evidence']['published'] or '未注明'}"
        for item in audit if item.get("action") == "会话预填")
    if not note:
        return source
    result = (source or "人工录入升贴水及海运费").strip()
    result = result + "；" + note if result else note
    if len(result) > 4000:
        raise ValueError("VHP来源备注超过4000字符，请先缩短原报价备注")
    return result
