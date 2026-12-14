"""Read-only exporter for the local sugar research workbooks.

The exporter deliberately reads only maintained, structured tables and writes a
small JSON candidate.  It never opens a workbook in write mode and never copies
the workbook itself.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Iterable

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel


SCHEMA = "sugar-research/1"


def _date(value: Any) -> str | None:
    if isinstance(value, (dt.datetime, dt.date)):
        return value.date().isoformat() if isinstance(value, dt.datetime) else value.isoformat()
    if isinstance(value, (int, float)) and 20000 < value < 80000:
        try:
            return from_excel(value).date().isoformat()
        except (TypeError, ValueError, OverflowError):
            return None
    if isinstance(value, str):
        text = value.strip().replace("/", "-")
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return dt.datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                pass
    return None


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _rows(path: Path, sheet: str, header_row: int) -> Iterable[dict[str, Any]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet]
        rows = ws.iter_rows(values_only=True)
        header = next(rows)
        for _ in range(header_row - 1):
            header = next(rows)
        names = [str(x).strip() if x is not None else "" for x in header]
        for row in rows:
            yield {names[i]: row[i] if i < len(row) else None for i in range(len(names)) if names[i]}
    finally:
        wb.close()


def _series(sid: str, label: str, source: str, unit: str, group: str, points: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": sid, "label": label, "source": source, "unit": unit, "group": group, "points": points}


def _points(rows: Iterable[dict[str, Any]], date_key: str, value_key: str, *, season_key: str | None = None, published_key: str | None = None) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        date = _date(row.get(date_key))
        if not date or date > dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat():
            continue
        point: dict[str, Any] = {"date": date, "value": _number(row.get(value_key))}
        if published_key and _date(row.get(published_key)):
            point["published"] = _date(row.get(published_key))
        if season_key and row.get(season_key) not in (None, ""):
            point["season"] = str(row[season_key])
        out.append(point)
    out.sort(key=lambda p: p["date"])
    return out


def _unique(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve repeated statistical dates to the latest published revision."""
    chosen: dict[str, dict[str, Any]] = {}
    for point in points:
        old = chosen.get(point["date"])
        if old is None or point.get("published", "") >= old.get("published", ""):
            chosen[point["date"]] = point
    return sorted(chosen.values(), key=lambda p: p["date"])


def export_brazil(root: Path) -> list[dict[str, Any]]:
    root = root.resolve()
    series: list[dict[str, Any]] = []
    unica = root / "01-巴西/01-官方产量与库存/UNICA_中南部半月压榨产糖乙醇.xlsx"
    if unica.exists():
        rows = [r for r in _rows(unica, "UNICA_Data", 1) if r["Region"] == "Centro-Sul"]
        fields = (("Crush_Q_Mt", "brazil_unica_crush_q_mt", "UNICA中南部半月压榨量", "百万吨"), ("Crush_Cum_Mt", "brazil_unica_crush_cum_mt", "UNICA中南部累计压榨量", "百万吨"), ("Sugar_Q_Mt", "brazil_unica_sugar_q_mt", "UNICA中南部半月产糖量", "百万吨"), ("Sugar_Cum_Mt", "brazil_unica_sugar_cum_mt", "UNICA中南部累计产糖量", "百万吨"), ("Sugar_Mix_Q_Pct", "brazil_unica_sugar_mix_q_pct", "UNICA中南部半月制糖比", "%"), ("Sugar_Mix_Cum_Pct", "brazil_unica_sugar_mix_cum_pct", "UNICA中南部累计制糖比", "%"), ("ATR_Q_KgT", "brazil_unica_atr_q_kgt", "UNICA中南部半月ATR", "kg/t"), ("ATR_Cum_KgT", "brazil_unica_atr_cum_kgt", "UNICA中南部累计ATR", "kg/t"))
        for key, sid, label, unit in fields:
            points = _points(rows, "Period_End", key, season_key="Season", published_key="Release_Date")
            if "mix" in sid:
                for p in points:
                    p["value"] = None if p["value"] is None else p["value"] * 100
            series.append(_series(sid, label, "UNICA_Data", unit, "巴西", _unique(points)))
    mapa = root / "01-巴西/01-官方产量与库存/MAPA_压榨产糖乙醇与库存.xlsx"
    if mapa.exists():
        rows = list(_rows(mapa, "SAPCANA_Data", 3))
        for key, sid, label in (("Sugar_Total_Cum_10kt", "brazil_mapa_sugar_cum_10kt", "MAPA中南部累计产糖量"), ("VHP_Cum_10kt", "brazil_mapa_vhp_cum_10kt", "MAPA中南部VHP累计产量"), ("Sugar_Total_Stock_10kt", "brazil_mapa_sugar_stock_10kt", "MAPA中南部期末食糖库存"), ("VHP_Stock_10kt", "brazil_mapa_vhp_stock_10kt", "MAPA中南部期末VHP库存")):
            series.append(_series(sid, label, "SAPCANA_Data", "万吨", "巴西", _unique(_points((r for r in rows if r.get("Region") == "Centro-Sul"), "Period_End", key, season_key="Season", published_key="Release_Date"))))
        erows = list(_rows(mapa, "乙醇原始数据", 3))
        for key, sid, label in (("Ethanol_Total_Cum_Mm3", "brazil_mapa_ethanol_total_cum_mm3", "MAPA全国乙醇累计产量"), ("Anhydrous_Cum_Mm3", "brazil_mapa_ethanol_anhydrous_cum_mm3", "MAPA全国无水乙醇累计产量"), ("Hydrous_Cum_Mm3", "brazil_mapa_ethanol_hydrous_cum_mm3", "MAPA全国含水乙醇累计产量")):
            series.append(_series(sid, label, "乙醇原始数据", "百万立方米", "巴西", _unique(_points((r for r in erows if r.get("Region") == "Brazil"), "Period_End", key, season_key="Season"))))
    ethanol = root / "01-巴西/03-糖醇价格与比价/乙醇折糖价与糖醇价差.xlsx"
    if ethanol.exists():
        for sheet, source, sidprefix in (("导出数据", "CEPEA", "brazil_cepea"), ("Czapp糖醇价差", "Czapp", "brazil_czapp")):
            rows = list(_rows(ethanol, sheet, 1))
            keys = list(rows[0]) if rows else []
            date_key = next((k for k in keys if "日期" in k), "日期")
            for key, suffix, label in ((next((k for k in keys if "含水乙醇折糖价" in k), None), "hydrous_ethanol_equivalent", "含水乙醇折糖价"), (next((k for k in keys if "糖醇价差" in k), None), "sugar_ethanol_spread", "糖醇价差")):
                if key:
                    series.append(_series(f"{sidprefix}_{suffix}", f"{source}{label}", f"{sheet}/{source}", "美分/磅", "巴西", _unique(_points(rows, date_key, key, season_key="榨季"))))
    anp = root / "01-巴西/03-糖醇价格与比价/ANP_圣保罗醇油零售比价.xlsx"
    if anp.exists():
        rows = list(_rows(anp, "周度数据", 5))
        for key, sid, label, unit in (("含水乙醇零售价", "brazil_anp_hydrous_ethanol_retail", "ANP圣保罗含水乙醇零售价", "BRL/L"), ("汽油C零售价", "brazil_anp_gasoline_c_retail", "ANP圣保罗汽油C零售价", "BRL/L"), ("醇油比价", "brazil_anp_ethanol_gasoline_ratio", "ANP圣保罗醇油比价", "比值")):
            series.append(_series(sid, label, "ANP周度数据", unit, "巴西", _unique(_points(rows, "周末日期", key))))
    exports = root / "01-巴西/04-出口与港口/食糖出口与Williams港口.xlsx"
    if exports.exists():
        rows = list(_rows(exports, "SECEX月内出口快报", 1))
        series.append(_series("brazil_secex_sugar_export_mtd_10kt", "SECEX月内累计糖及糖蜜出口（按发布日期）", "SECEX月内出口快报", "万吨", "巴西", _unique(_points(rows, "SECEX 发布日期（巴西当地）", "糖及糖蜜月内累计出口（万吨）", published_key="SECEX 发布日期（巴西当地）"))))
        rows = list(_rows(exports, "Williams公开摘要", 7))
        # Same statistical date may have multiple source records; retain the
        # newest publication, then sort, so every series has a unique date.
        for key, sid, label, unit in (("船只数量（艘）", "brazil_williams_waiting_vessels", "Williams港口待运糖船数", "艘"), ("计划装运量（吨）", "brazil_williams_planned_sugar_t", "Williams港口计划装运量", "吨")):
            raw = _points(rows, "统计截止日", key, published_key="网站发布日期")
            series.append(_series(sid, label, "Williams公开摘要", unit, "巴西", _unique(raw)))
    hedges = root / "01-巴西/04-出口与港口/巴西出口糖套保进度_含出口收益.xlsx"
    if hedges.exists():
        rows = list(_rows(hedges, "Archer来源明细", 5))
        # Distinct crop years can have observations on the same date.
        for season in sorted({str(r["榨季"]) for r in rows if r.get("榨季")}):
            subset = [r for r in rows if str(r.get("榨季")) == season]
            points = _points(subset, "统计截止", "原报累计量", season_key="榨季", published_key="披露日期")
            if any(p["value"] is not None for p in points):
                series.append(_series("br_archer_" + season.replace("/", "_"),
                                      season + " 累计套保量", "Archer原报累计量", "万吨", "巴西", _unique(points)))
        rows = list(_rows(hedges, "出口收益明细", 8))
        series.append(_series("br_export_fx", "原糖出口折算（连续合约）", "ICE收盘与PTAX",
                              "雷亚尔/吨", "巴西", _unique(_points(rows, "日期", "出口折算 R$/吨", season_key="季节"))))
    return series


def export(root: Path) -> dict[str, Any]:
    from sugar_daily_projection import daily
    series, vhp = daily(root)
    return {"schema": SCHEMA, "generated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(), "series": series + export_brazil(root), "vhp": vhp}
