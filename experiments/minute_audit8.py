"""Check fixed intraday fills against licensed one-minute source files.

python -B experiments/minute_audit8.py --source /path/to/parquet --fills /path/to/fills.json
Requires NumPy and PyArrow for research only. Input is the ordered trades list
from backtests.run. No signals, position sizes or risk decisions are refitted.
"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from math import ceil, isclose, isfinite
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
OPEN = 570  # 09:30 in minutes since midnight
FLAT = 380  # 15:50
FIELDS = ('open', 'high', 'low', 'close', 'volume')


def minute(stamp):
    dt = datetime.fromisoformat(stamp)
    return 60 * dt.hour + dt.minute - OPEN


def source_days(source, trades):
    import numpy as np
    import pyarrow.parquet as pq

    calendar = defaultdict(set)
    for trade in trades:
        symbol = trade['symbol']
        if not (symbol.isascii() and symbol.isalpha() and symbol.isupper()):
            raise ValueError('Invalid ticker')
        calendar[symbol].add(trade['opened'][:10])
    hashes = {}
    sessions = {}
    for symbol, days in sorted(calendar.items()):
        path = Path(source) / (symbol + '.parquet')
        hashes[symbol] = sha256(path.read_bytes()).hexdigest()
        table = pq.read_table(path, columns=['ts', *FIELDS], filters=[('session', '=', 'rth')])
        stamps = table['ts'].to_numpy().astype('datetime64[us]').astype('int64')
        if (np.diff(stamps) <= 0).any():
            raise ValueError(f'{symbol} timestamps duplicated or unordered')
        columns = [table[f].to_numpy() for f in FIELDS]
        for day in sorted(days):
            start = datetime.fromisoformat(day + ' 09:30').replace(tzinfo=NY)
            base = int(start.timestamp()) * 1_000_000
            first, end = stamps.searchsorted([base, base + 390 * 60_000_000])
            offsets, remainder = np.divmod(stamps[first:end] - base, 60_000_000)
            if remainder.any():
                raise ValueError(f'{symbol} {day} has timestamps off minute boundaries')
            prices = np.column_stack([c[first:end] for c in columns]).astype('float64')
            valid = np.isfinite(prices).all(axis=1) & (prices > 0).all(axis=1)
            valid &= prices[:, 1] >= np.maximum(prices[:, 0], prices[:, 3])
            valid &= prices[:, 2] <= np.minimum(prices[:, 0], prices[:, 3])
            # The five-minute snapshot serializes adjusted prices to nine significant digits.
            rows = [None] * 390
            for offset, bar in zip(offsets[valid], prices[valid, :4].tolist(), strict=True):
                rows[offset] = [float(format(value, '.9g')) for value in bar]
            sessions[day, symbol] = rows
    return sessions, hashes


def hit(side, stop, target, bar):
    op, high, low, _ = bar
    if side * (op - stop) <= 0:
        return op, '跳空止损', False
    if side * (op - target) >= 0:
        return target, '止盈', False
    loss = low <= stop if side > 0 else high >= stop
    win = high >= target if side > 0 else low <= target
    if loss:
        return stop, '止损', win
    if win:
        return target, '止盈', False
    return None


def fee(px, qty, sale, commission):
    if not sale:
        return commission
    return commission + (ceil(px * qty * 0.0000206 * 100) + ceil(min(qty * 0.000195, 9.79) * 100)) / 100


class Ledger:
    def __init__(self, capital):
        self.capital = self.cash = self.peak = capital
        self.mdd = 0.0
        self.marks = 0

    def mark(self, nav):
        self.peak = max(self.peak, nav)
        self.mdd = max(self.mdd, 1 - nav / self.peak)
        self.marks += 1

    def summary(self):
        return dict(equity=self.cash, total=self.cash / self.capital - 1, mdd=self.mdd, marks=self.marks)


def replay(rows, t, ledger, interval, slip, commission, borrow):
    side, qty = t['side'], t['qty']
    start = minute(t['opened'])
    entry = rows[start][0] * (1 + side * slip / 10000)
    initial = fee(entry, qty, side < 0, commission)
    if side < 0:
        initial += entry * qty * borrow / 36000
    opening = ledger.cash
    cash = opening - (side * entry * qty + initial)
    for i in range(start, FLAT + 1, interval):
        if i == FLAT:
            outcome = rows[i][0], '尾盘清仓', False
        else:
            bars = rows[i : i + interval]
            bar = (bars[0][0], max(x[1] for x in bars), min(x[2] for x in bars), bars[-1][3])
            outcome = hit(side, t['stop'], t['target'], bar)
        if outcome:
            price, reason, tie = outcome
            exit_px = price * (1 - side * slip / 10000)
            closing = fee(exit_px, qty, side > 0, commission)
            ledger.cash = cash + (side * exit_px * qty - closing)
            ledger.mark(ledger.cash)
            return dict(
                entry=entry,
                exit=exit_px,
                reason=reason,
                tie=tie,
                minute=i,
                entry_fee=initial,
                exit_fee=closing,
                pnl=ledger.cash - opening,
            )
        ledger.mark(cash + side * qty * bar[3])
    raise AssertionError('No exit')


def audit(source, trades, capital=50000.0, slip=3, commission=0, borrow=5):
    """Compare fixed 5m orders with 1m execution. Use the same quantities throughout."""
    if (
        not trades
        or not all(isfinite(x) and x >= 0 for x in (capital, slip, commission, borrow))
        or not capital
    ):
        raise ValueError('Missing trades or invalid assumptions')
    sessions, hashes = source_days(source, trades)
    report = dict(
        trades=len(trades),
        sha256=hashes,
        capital=capital,
        slipBp=slip,
        commission=commission,
        annualBorrowPct=borrow,
        method='沿用五分钟信号、股数、止损和止盈。独立合并五分钟行情复算原成交，再按一分钟重放保护单并以每分钟收盘盯市。未重算仓位和风控决策。',
    )
    missing = unusable = 0
    previous = ''
    for t in trades:
        day = t['opened'][:10]
        first = minute(t['opened'])
        end = minute(t['exited'])
        if (
            day <= previous
            or day != t['exited'][:10]
            or not 0 <= first <= end <= FLAT
            or first % 5
            or end % 5
            or t['side'] not in (1, -1)
            or t['qty'] <= 0
        ):
            raise ValueError('Expected ordered intraday trades, at most one per day')
        if t['reason'] not in ('跳空止损', '止损', '止盈', '尾盘清仓'):
            raise ValueError('Only fixed protective orders and 15:50 exits are supported')
        previous = day
        rows = sessions[day, t['symbol']]
        missing += rows.count(None)
        unusable += rows[first : FLAT + 1].count(None)
    report.update(
        expectedSessionMinutes=390 * len(trades),
        missingOrInvalidMinutes=missing,
        missingFromEntryToCutoff=unusable,
    )
    if unusable:
        # Avoid performance claims for an incomplete set of observations.
        return dict(report, complete=False)
    five, one = Ledger(capital), Ledger(capital)
    counts = Counter()
    reasons = Counter()
    for t in trades:
        rows = sessions[t['opened'][:10], t['symbol']]
        a = replay(rows, t, five, 5, slip, commission, borrow)
        b = replay(rows, t, one, 1, slip, commission, borrow)
        reasons[b['reason']] += 1
        for key in ('entry', 'entry_fee', 'exit', 'exit_fee', 'pnl'):
            if not isclose(a[key], t[key], abs_tol=1e-7, rel_tol=0):
                counts[key] += 1
        counts['exitBucket'] += a['minute'] != minute(t['exited'])
        counts['reason'] += a['reason'] != t['reason']
        counts['ties5m'] += a['tie']
        counts['ties1m'] += b['tie']
        counts['differentFirstBarrier'] += (a['reason'] == '止盈') != (b['reason'] == '止盈')
        counts['differentExitBucket'] += a['minute'] != b['minute'] // 5 * 5
        counts['differentExitPrice'] += not isclose(a['exit'], b['exit'], abs_tol=1e-7, rel_tol=0)
        counts['additionalStopGaps'] += b['reason'] == '跳空止损' and a['reason'] == '止损'
    mismatch = {
        k: counts[k] for k in ('entry', 'entry_fee', 'exit', 'exit_fee', 'pnl', 'exitBucket', 'reason')
    }
    return dict(
        report,
        complete=True,
        originalMatched=not any(mismatch.values()),
        originalMismatches=mismatch,
        fiveMinute=five.summary(),
        oneMinute=one.summary(),
        oneMinuteExitReasons=dict(reasons),
        equityDifference=one.cash - five.cash,
        **{k: v for k, v in counts.items() if k not in mismatch},
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--fills', type=Path, required=True)
    parser.add_argument('--capital', type=float, default=50000.0)
    parser.add_argument('--slip', type=float, default=3)
    parser.add_argument('--commission', type=float, default=0)
    parser.add_argument('--borrow', type=float, default=5)
    args = parser.parse_args()
    fills = json.loads(args.fills.read_text())
    result = audit(args.source, fills, args.capital, args.slip, args.commission, args.borrow)
    print(json.dumps(result, indent=2, allow_nan=False, ensure_ascii=False))
    if not result.get('originalMatched'):
        raise SystemExit(1)
