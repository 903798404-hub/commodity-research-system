from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("sugar_export", ROOT / "04_scripts/export_sugar_research.py")
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)


def test_export_uses_structured_tables_and_preserves_schema(tmp_path: Path) -> None:
    root = tmp_path / "09-白糖" / "01-巴西" / "01-官方产量与库存"
    root.mkdir(parents=True)
    book = Workbook()
    sheet = book.active
    sheet.title = "UNICA_Data"
    sheet.append(["Season", "Period_No", "Period", "Period_End", "Release_Date", "Region", "Crush_Q_Mt", "Sugar_Q_Mt"])
    sheet.append(["2025/26", 2, "Q2", datetime(2025, 4, 30), datetime(2025, 5, 1), "Centro-Sul", 22.5, 3.5])
    sheet.append(["2025/26", 1, "Q1", datetime(2025, 4, 15), datetime(2025, 5, 1), "Centro-Sul", 11.5, 1.5])
    path = root / "UNICA_中南部半月压榨产糖乙醇.xlsx"
    book.save(path)

    result = MODULE.export_brazil(tmp_path / "09-白糖")
    crush = next(s for s in result if s["id"] == "brazil_unica_crush_q_mt")
    assert [p["date"] for p in crush["points"]] == ["2025-04-15", "2025-04-30"]
    assert [p["value"] for p in crush["points"]] == [11.5, 22.5]


def test_vhp_keep_zero_missing_quarter_and_publication():
    from sugar_daily_projection import vhp_rows
    from agri_research_agent.sugar_import_profit.prefill import _validate_row
    day = datetime(2025, 3, 5)
    rows = [(day, "2025-04", 0, None, "2025-05", None, "报价日2025-03-05。文华综合2025-03-06发布"),
            (day, "2025Q2", None, None, None, None, None)]
    quotes = [_validate_row(q) for q in vhp_rows(rows)]
    assert quotes[0]["quote"] == 0 and quotes[1]["quote"] is None
    assert all(q["published"] == "2025-03-06" for q in quotes)


def test_revision_by_publication_date():
    old = dict(date="2025-04-01", value=34, published="2025-04-04")
    new = dict(old, value=36, published="2025-04-07")
    assert MODULE._unique([new, old]) == [new]
