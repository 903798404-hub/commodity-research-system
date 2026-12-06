from datetime import date
from types import SimpleNamespace

import pytest

from agri_research_agent.positions.delivery import _replay_source
from agri_research_agent.sugar_positions import ice_weekly


DAY = date(2026, 12, 1)
STAMP = "2026-12-05T00:00:00+00:00"
POSITIONS = "140974 32428 83988 14847 16323 4013 54397 12263 10399 8254 865 10212 6424 2911"
TABLE = """Commitments of Traders Futures only
ICE Futures Europe        W
Market Date   OI  Long Short Long Short Spreading Long Short Spreading Long Short Spreading Long Short
01/12/2026    {positions}
01/12/2026    100.0% 23.0%
01/12/2026    167 42
"""


def fake_pdf(monkeypatch, text):
    import pypdf
    monkeypatch.setattr(pypdf, "PdfReader",
                        lambda data, strict: SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda **kwargs: text)]))


def test_original_pdf_replays_only_the_position_row(monkeypatch):
    fake_pdf(monkeypatch, TABLE.format(positions=POSITIONS))
    kind = "futures_only"
    url = ice_weekly.weekly_url(DAY, kind)
    category, rows = _replay_source("ice_weekly_20261201_futures_only",
                                    {"url": url, "retrieved_at": STAMP}, b"%PDF-test", "sugar", None)
    assert category == "foreign"
    assert len(rows) == 5
    managed = next(row for row in rows if row["group"] == "managed_money")
    assert (managed["long"], managed["short"], managed["spreading"]) == (54397, 12263, 10399)
    assert managed["open_interest"] == 140974
    with pytest.raises(ValueError, match="URL"):
        _replay_source("ice_weekly_20261201_futures_only",
                       {"url": url.replace("0112", "0812"), "retrieved_at": STAMP}, b"%PDF-test", "sugar", None)


@pytest.mark.parametrize(("text", "message"), [
    (TABLE.replace("01/12", "08/12").format(positions=POSITIONS), "date"),
    (TABLE.replace("Futures only", "Futures and options").format(positions=POSITIONS), "type"),
    (TABLE.replace("Europe        W", "Europe        X").format(positions=POSITIONS), "contract code"),
    (TABLE.format(positions=POSITIONS.replace("54397", "54398")), "long"),
])
def test_replay_rejects_bad_report(monkeypatch, text, message):
    fake_pdf(monkeypatch, text)
    with pytest.raises(ValueError, match=message):
        ice_weekly.parse_weekly(b"%PDF-test", DAY, "futures_only", ice_weekly.weekly_url(DAY, "futures_only"), STAMP)


def test_only_collects_missing_completed_partitions(monkeypatch):
    kind = "combined"
    previous = [
        {"market": "white_sugar", "report_date": day.isoformat(), "report_type": report_type}
        for day in (date(2026, 11, 3), date(2026, 11, 10), date(2026, 11, 17), date(2026, 11, 24), DAY)
        for report_type in ice_weekly.PREFIXES
        if (day, report_type) != (DAY, kind)
    ]
    url = ice_weekly.weekly_url(DAY, kind)

    class Source:
        def _get(self, target, *, allow_redirects):
            assert target == url and not allow_redirects
            return SimpleNamespace(url=target, status_code=200, content=b"%PDF-test")

    fake_pdf(monkeypatch, TABLE.replace("Futures only", "Futures and options").format(positions=POSITIONS))
    rows, captures, attempts = ice_weekly.collect_missing(Source(), date(2026, 12, 6), previous, [])
    assert captures == [("ice_weekly_20261201_combined", b"%PDF-test", url, "pdf")]
    assert attempts[0]["status"] == "ok"
    assert len(rows) == 5
    assert ice_weekly.collect_missing(Source(), date(2026, 12, 6), previous + rows, []) == ([], [], [])
