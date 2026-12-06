"""Replay the original ICE Futures Europe weekly white sugar reports."""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import re

import requests

from .sources import FIELDS, _cot_record

PREFIXES = {"futures_only": "SugarFut", "combined": "SugarFutOpt"}
HEADINGS = {"futures_only": "futuresonly", "combined": "futuresandoptions"}


def weekly_url(day, kind):
    return f"https://www.ice.com/publicdocs/cot_report/automated/{PREFIXES[kind]}_{day:%d%m%Y}.pdf"


def parse_weekly(raw, day, kind, url, stamp):
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    if len(raw) > 512 * 1024 or not raw.startswith(b"%PDF-"):
        raise ValueError("ICE weekly report is not a bounded PDF")
    try:
        report = PdfReader(BytesIO(raw), strict=True)
        if len(report.pages) != 1:
            raise ValueError("ICE weekly report page count differs")
        text = report.pages[0].extract_text(extraction_mode="layout")
    except PdfReadError as exc:
        raise ValueError("ICE weekly report PDF is unreadable") from exc
    if not any(re.fullmatch(r"ICE Futures Europe\s+W", line.strip()) for line in text.splitlines()):
        raise ValueError("ICE weekly report exchange or contract code differs")
    if "commitmentsoftraders" + HEADINGS[kind] not in re.sub(r"\s+", "", text).lower():
        raise ValueError("ICE weekly report type differs")
    market_date = day.strftime("%d/%m/%Y")
    lines = [line.split() for line in text.splitlines() if re.match(r"^\s*\d{2}/\d{2}/\d{4}\s+\d", line)]
    if not lines or lines[0][0] != market_date or len(lines[0]) != 15:
        raise ValueError("ICE weekly positions date or columns differ")
    values = lines[0][1:]
    if any(not re.fullmatch(r"[0-9]+", value) for value in values):
        raise ValueError("ICE weekly positions row contains an invalid count")
    header = next((line for line in text.splitlines() if "Spreading" in line and "Long" in line), "")
    columns = re.findall(r"Long|Short|Spreading", header)
    if columns != ["Long", "Short"] + ["Long", "Short", "Spreading"] * 3 + ["Long", "Short"]:
        raise ValueError("ICE weekly positions column order differs")

    item = {
        "as_of_date_form_mm/dd/yyyy": day.strftime("%m/%d/%Y"),
        "open_interest_all": values[0],
    }
    field_names = [
        f"{prefix}_positions_{side}_all"
        for group, prefix in FIELDS.items()
        for side in (("long", "short") if group in ("producer", "nonreportable") else ("long", "short", "spread"))
    ]
    item.update(zip(field_names, values[1:], strict=True))
    return _cot_record(item, "white_sugar", kind, url, stamp)


def collect_missing(source, today, previous, csv_rows):
    """Fill gaps in the normal 35-day catch-up window from completed reporting weeks."""
    existing = {
        (row["report_date"], row["report_type"])
        for row in (*previous, *csv_rows) if row["market"] == "white_sugar"
    }
    first = today - timedelta(days=35)
    first += timedelta(days=(1 - first.weekday()) % 7)
    rows, captures, attempts = [], [], []
    for day in (first + timedelta(weeks=week) for week in range(5)):
        if today - day < timedelta(days=4):
            break
        for kind in PREFIXES:
            if (day.isoformat(), kind) in existing:
                continue
            key = f"ice_weekly_{day:%Y%m%d}_{kind}"
            url = weekly_url(day, kind)
            try:
                response = source._get(url, allow_redirects=False)
                if response.status_code != 200 or response.url != url:
                    raise ValueError("ICE weekly report URL or status differs")
                raw = response.content
                records = parse_weekly(raw, day, kind, url, datetime.now(timezone.utc).isoformat())
            except (requests.RequestException, ValueError) as exc:
                attempts.append(dict(source_id=key, status="failed", error=type(exc).__name__))
                continue
            rows.extend(records)
            captures.append((key, raw, url, "pdf"))
            attempts.append(dict(source_id=key, status="ok", rows=len(records)))
    return rows, captures, attempts
