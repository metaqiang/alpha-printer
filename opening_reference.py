"""Opening references for the read-only Schwab paper feed."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from math import isfinite
from time import monotonic

from marketdata import BAR, ET, NON_FULL_DAYS
import opening_flow as flow
import schwab


def _full_day(day: date) -> bool:
    if day.year not in NON_FULL_DAYS:
        raise ValueError('日期超出已核对的纽约交易日历')
    return day.weekday() < 5 and day.strftime('%m%d') not in NON_FULL_DAYS[day.year]


def _sessions(day: str) -> list[date]:
    try:
        target = date.fromisoformat(day)
        if target.isoformat() != day:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError('请提供纽约日期 YYYY-MM-DD') from None
    if target > datetime.now(ET).date() or not _full_day(target):
        raise ValueError('基准日期须为当天或过去的纽约完整交易日')
    # Fix the expected sessions before seeing the feed. Never backfill a missing
    # session with an older one, even if the provider returns extra rows.
    prior = []
    while len(prior) < 20:
        target -= timedelta(days=1)
        if _full_day(target):
            prior.append(target)
    return prior[::-1]


def history(symbol: str, day: str) -> list[list[float]]:
    """Return 20 prior full sessions, oldest first, six 09:30–09:55 ET volumes each."""
    return _read(symbol, day, prices=False)


def fusion(symbol: str, day: str) -> flow.FusionReference:
    """Use the same 20 openings, 14 opening moves and the last full session's close."""
    return _read(symbol, day, prices=True)


def _required(ticker, indexed, when):
    stamp = when.strftime('%Y-%m-%d %H:%M')
    row = indexed.get(stamp)
    if (
        row is None
        or len(row) != 6
        or any(type(v) not in (int, float) or not isfinite(v) or v <= 0 for v in row[1:])
    ):
        raise schwab.SchwabError(f'{ticker} 历史行情缺失或无效（纽约时间 {stamp}）')
    return row


def _read(symbol, day, *, prices):
    days = _sessions(day)
    deadline = monotonic() + schwab._TIMEOUT

    def read(ticker, _start, _until):
        volume_rows, opens, closes = [], [], []
        last_bar = datetime.combine(days[-1], time(15, 55), ET)
        for batch in (days[:10], days[10:]):
            # A timed-out worker may still be finishing the first socket read.
            if monotonic() >= deadline:
                raise schwab.SchwabError('嘉信查询超时，未自动重试')
            starts = [datetime.combine(d, time(9, 30), ET) for d in batch]
            final = prices and batch[-1] == days[-1]
            until = last_bar + BAR if final else starts[-1] + 6 * BAR
            rows = schwab._market_bars(ticker, starts[0], until)
            # The market reader checks symbol, OHLC consistency, grid and uniqueness.
            # Select exact timestamps so extra days and adjacent bars cannot fill gaps.
            indexed = {row[0]: row for row in rows}
            for start in starts:
                bars = [_required(ticker, indexed, start + slot * BAR) for slot in range(6)]
                volume_rows.append([float(b[5]) for b in bars])
                if prices and start.date() >= days[-14]:
                    opens.append(float(bars[0][1]))
                    closes.append(float(bars[5][4]))
            if final:
                last_close = float(_required(ticker, indexed, last_bar)[4])
                return flow.fusion_reference(volume_rows, opens, closes, last_close)
        return volume_rows

    # Use the last completed session as the reader's anchor, including when
    # initializing before today's open. Both batches share one lock and timeout.
    return schwab._bounded_read(symbol, days[-1].isoformat(), read)
