"""Exact NY No. 11 daily closes. Never use a continuous or adjusted price."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from math import isfinite
from zoneinfo import ZoneInfo

from .sugar_spreads import SugarQuote

NY = ZoneInfo("America/New_York")
PROVIDER = "Yahoo Finance"
MAX_BYTES = 128 * 1024


def contracts(as_of: datetime) -> dict[str, str]:
    # Four tenors plus the far leg of the last spread.
    day = as_of.astimezone(NY).date()
    pairs = [(f"SB{code}{year % 100:02}.NYB", f"SB{year}{month:02}")
             for year in range(day.year, day.year + 3)
             for month, code in zip((3, 5, 7, 10), "HKNV")
             if (year, month) > (day.year, day.month)]
    return dict(pairs[:5])


def yahoo_url(symbol: str) -> str:
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=3mo"


def parse_chart(raw: bytes, symbol: str, as_of: datetime) -> list[SugarQuote]:
    contract = contracts(as_of)[symbol]
    chart = json.loads(raw.decode("utf-8"))["chart"]
    data, = chart["result"]
    meta = data["meta"]
    expected = dict(symbol=symbol, exchangeName="NYB", currency="USX", instrumentType="FUTURE",
                    exchangeTimezoneName=NY.key, dataGranularity="1d")
    if chart["error"] is not None or any(meta.get(k) != v for k, v in expected.items()):
        raise ValueError("Unexpected Yahoo contract, unit or interval")
    now = as_of.astimezone(NY)
    stamp = datetime.fromtimestamp(meta["regularMarketTime"], NY)
    if stamp > now or (stamp.date() == now.date() and now.time() < time(16)):
        raise ValueError("Unfinished New York session")
    bars, = data["indicators"]["quote"]
    columns = [bars[k] for k in ("open", "close", "high", "low", "volume")]
    rows = []
    previous = None
    for ts, o, c, h, low, volume in zip(data["timestamp"], *columns, strict=True):
        day = datetime.fromtimestamp(ts, NY).date()
        if day > stamp.date() or (previous and day <= previous):
            raise ValueError("Unexpected Yahoo trading dates")
        previous = day
        if day < now.date() - timedelta(days=65) or None in (o, c, h, low, volume):
            continue
        if day.weekday() >= 5 or day >= date(int(contract[2:6]), int(contract[-2:]), 1):
            raise ValueError("Invalid Yahoo contract date")
        if volume == 0 and day != stamp.date():
            continue
        if (not all(type(n) in (int, float) and isfinite(n) for n in (o, c, h, low, volume))
                or volume < 0 or not 0 < low <= min(o, c) <= max(o, c) <= h):
            raise ValueError("Invalid Yahoo daily bar")
        price = Decimal(str(c)).quantize(Decimal("0.01"))
        if price <= 0 or abs(float(price) - c) > 0.0001:
            raise ValueError("Invalid Yahoo tick")
        rows.append(SugarQuote(day, contract, "close", price, PROVIDER, yahoo_url(symbol)))
    if (not rows or rows[-1].trade_date != stamp.date() or stamp.date() < now.date() - timedelta(days=6)
            or not isfinite(meta["regularMarketPrice"])
            or abs(float(rows[-1].price) - meta["regularMarketPrice"]) > 0.0001):
        raise ValueError("Stale or inconsistent Yahoo close")
    return rows
