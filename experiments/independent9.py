"""Independent cash and order replay of the fixed ten-year study.

    TZ=UTC0 python3 -B -m experiments.independent9 [--plans /tmp/ap9plans.json]

Rebuild selection from OHLCV without calling any engine, strategy or report
calculations. Compare the release and daily CSV only after execution. The
optional plans file from release9 also checks rejected orders and sizing.
This verification fails closed if an unresolved quote or a pause is reached.
"""

import argparse
import csv
from datetime import timedelta
from hashlib import sha256
import json
from math import ceil, floor, isclose, sqrt
from pathlib import Path
from statistics import mean, median, pstdev, stdev

import long_history

ROOT = Path(__file__).resolve().parents[1]
POOL = ('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA')


def select(tape, i):
    history = {s: [tape.data[s][day] for day in tape.days[i - 20 : i + 1]] for s in POOL}
    if any(
        days[-2][-1][4] is None or any(b[5] is None for day in days for b in day[:6])
        for days in history.values()
    ):
        return '基准缺失', None
    opening = {s: days[-1][:6] for s, days in history.items()}
    early = {s: bars[2][4] / bars[0][1] - 1 for s, bars in opening.items()}

    def volume(bars):
        return sum(bar[5] for bar in bars[:6])

    rv = {s: volume(days[-1]) / mean(map(volume, days[:-1])) for s, days in history.items()}
    choices = []
    for s, bars in opening.items():
        _, op, hi, lo, _, _ = bars[0]
        if (hi - lo) / op < 0.009 - 1e-12:
            continue
        px = bars[-1][4]
        vwap = sum(b[4] * b[5] for b in bars) / volume(bars)
        if px > max(op, vwap) and rv[s] >= 1.15:
            side = 1
        elif px < min(op, vwap) and rv[s] >= 1.25 and pstdev(b[4] for b in bars) >= op * 0.005:
            side = -1
        else:
            continue
        if side * (px / bars[-2][4] - 1) < -0.005 - 1e-12:
            continue
        peers = [p for p in POOL if p != s]
        others = [rv[p] for p in peers]
        if mean(others) >= 1.25 or max(others) >= 2:
            continue
        priority = side * (early[s] - median(early[p] for p in peers)) > 0
        choices.append((not priority, -rv[s], s, side))
    if not choices:
        return '无信号', None
    _, _, s, d = min(choices)
    past = history[s][:-1]
    _, op, hi, lo, close, vol = opening[s][0]
    px = opening[s][-1][4]
    confirmed = (
        vol > mean(day[0][5] for day in past)
        and d * (close - op) > 0
        and d * (px - (hi if d > 0 else lo)) > 0
    )
    width = mean(abs(day[5][4] / day[0][1] - 1) for day in past[-14:])
    anchor = (max if d > 0 else min)(op, past[-1][-1][4])
    ratio = (anchor * (1 + d * width) - op) / (px - op)
    factor = 1.0 if confirmed else min(1.0, max(0.5, ratio))
    return '限价未成交', dict(symbol=s, side=d, reference=px, rv=rv[s], riskFactor=factor)


def fill(bars, order, capital, values, k, rate):
    d, qty = order['side'], order['qty']
    entry = bars[k][1] * (1 + d * rate)
    if d * (entry - order['limit']) > 0:
        return None
    stop, target = entry * (1 - d * 0.015), entry * (1 + d * 0.05)

    def sale(px):
        return (ceil(px * qty * 0.0000206 * 100) + ceil(min(0.000195 * qty, 9.79) * 100)) / 100

    fee = sale(entry) + entry * qty * 5 / 36000 if d < 0 else 0.0
    for j in range(k, 77):
        stamp, op, hi, lo, close, _ = bars[j]
        assert op is not None, ('missing bar during position', stamp)
        if j == 76:
            quote, reason = op, '尾盘清仓'
        elif d * (op - stop) <= 0:
            quote, reason = op, '跳空止损'
        elif d * (op - target) >= 0:
            quote, reason = target, '止盈'
        elif d * ((lo if d > 0 else hi) - stop) <= 0:
            quote, reason = stop, '止损'
        elif d * ((hi if d > 0 else lo) - target) >= 0:
            quote, reason = target, '止盈'
        else:
            values[j] = capital + d * qty * (close - entry) - fee
            assert values[j] > capital * 0.9875, 'intraday breaker reached'
            continue
        break
    exit_px = quote * (1 - d * rate)
    cost = sale(exit_px) if d > 0 else 0.0
    pnl = d * (exit_px - entry) * qty - fee - cost
    values[j:] = [capital + pnl] * (78 - j)
    return dict(
        symbol=order['symbol'],
        side=d,
        qty=qty,
        entry=entry,
        exit=exit_px,
        opened=bars[k][0].strftime('%Y-%m-%d %H:%M'),
        exited=stamp.strftime('%Y-%m-%d %H:%M'),
        k=k,
        j=j,
        reason=reason,
        fees=fee + cost,
        pnl=pnl,
        impact=rate * (bars[k][1] + quote) * qty,
    )


def replay(tape, picks, slip, delay):
    nav = peak = 50000.0
    worst = 0
    peak_time = tape.days[20] + ' 09:30'
    plans, trades, daily, returns = [], [], [], []
    rate = slip / 10000
    for day, (status, pick) in zip(tape.days[20:], picks, strict=True):
        opening = nav
        values = [opening] * 78
        trade = None
        if pick:
            px, d = pick['reference'], pick['side']
            dd = 1 - opening / peak
            scale = 0.25 if dd >= 0.06 - 1e-12 else 0.5 if dd >= 0.04 - 1e-12 else 1.0
            reserve = px * 1.005
            unit = reserve * (0.01503 + 2 * rate + (5 / 36000 if d < 0 else 0)) + 0.000195
            budget = opening * 0.009 * scale * pick['riskFactor']
            qty = floor(min((budget - 0.02) / unit, opening * 0.65 * scale / reserve))
            assert qty > 0
            order = dict(
                **pick,
                qty=qty,
                riskBudget=budget,
                drawdownScale=scale,
                signal=day + ' 10:00',
                limit=px * (1 + d * 0.005)
            )
            plans.append(order)
            trade = fill(tape.data[pick['symbol']][day], order, opening, values, 6 + delay, rate)
            if trade:
                trades.append(trade)
                status = '成交'
        for bar, nav in zip(tape.data[POOL[0]][day], values, strict=True):
            if nav > peak:
                peak_time = (bar[0] + timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M')
                peak = nav
            if 1 - nav / peak > worst:
                worst = 1 - nav / peak
                trough = (bar[0] + timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M')
                episode = dict(
                    peakAt=peak_time,
                    troughAt=trough,
                    peak=round(peak, 4),
                    trough=round(nav, 4),
                    recoveredAt=None,
                )
            if worst and episode['recoveredAt'] is None and nav >= episode['peak']:
                episode['recoveredAt'] = (bar[0] + timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M')
        assert worst < 0.11 - 1e-12, 'portfolio pause reached'
        daily.append((day, opening, nav, nav - opening, status, trade))
        returns.append(nav / opening - 1)
    profits = [t['pnl'] for t in trades if t['pnl'] > 0]
    losses = [-t['pnl'] for t in trades if t['pnl'] < 0]
    # 2016-10-03 through 2026-09-30 inclusive is two days short of ten years.
    stats = dict(
        pnl=nav - 50000,
        total=nav / 50000 - 1,
        cagr=(nav / 50000) ** (1 / (10 - 2 / 365)) - 1,
        mdd=worst,
        sharpe=mean(returns) / stdev(returns) * sqrt(252),
        trades=len(trades),
        win=len(profits) / len(trades),
        payoff=mean(profits) / mean(losses),
        pf=sum(profits) / sum(losses),
        expectancy=(nav - 50000) / len(trades),
        fees=sum(t['fees'] for t in trades),
        impact=sum(t['impact'] for t in trades),
        days=len(returns),
    )
    return plans, trades, daily, stats, episode


def check_csv(path, daily):
    with path.open(encoding='utf-8-sig') as f:
        rows = csv.reader(f)
        next(rows)
        for row, (day, op, nav, pnl, state, trade) in zip(rows, daily, strict=True):
            assert (row[0], row[4]) == (day, state), (day, row)
            for actual, value in zip(row[1:4], (op, nav, pnl), strict=True):
                assert abs(float(actual) - value) <= 0.00005001, (day, actual, value)
            if trade:
                assert row[5:] == [
                    trade['symbol'],
                    '多' if trade['side'] > 0 else '空',
                    str(trade['qty']),
                    trade['opened'],
                    str(trade['entry']),
                    trade['exited'],
                    str(trade['exit']),
                    trade['reason'],
                ], (day, trade, row)
            else:
                assert row[5:] == [''] * 8, (day, row)


def compare(got, expected):
    for k, v in got.items():
        if isinstance(v, float):
            assert isclose(v, expected[k], abs_tol=1e-8, rel_tol=0), (k, v, expected[k])
        else:
            assert v == expected[k], (k, v, expected[k])


def verify(plans_path=None):
    tape = long_history.panel()
    assert (tape.days[20], tape.days[-1], len(tape.days) - 20) == ('2016-10-03', '2026-09-30', 2491)
    picks = [select(tape, i) for i in range(20, len(tape.days))]
    plans, trades, daily, stats, episode = replay(tape, picks, 3, 1)
    report = json.loads((ROOT / 'experiments/release9.json').read_text())
    assert report['data'] == tape.fingerprint and tuple(report['config']['symbols']) == POOL
    assert [d[0] for d in daily if d[4] == '基准缺失'] == report['skipped']
    assert len(plans) == report['signals'] and len(plans) - len(trades) == report['rejected']
    compare(stats, report['stats'])
    compare(episode, report['episode'])
    path = ROOT / 'output/Alpha-Printer-Daily-9.csv'
    check_csv(path, daily)
    assert sha256(path.read_bytes()).hexdigest() == report['curveSha256']
    rows = [(t['opened'][:10], t['symbol'], t['side'], t['qty'], t['k'], t['j'], t['pnl']) for t in trades]
    assert sha256(json.dumps(rows, separators=(',', ':')).encode()).hexdigest() == report['pathSha256']
    if plans_path:
        saved = json.loads(plans_path.read_text())['signals']
        for plan, actual in zip(plans, saved, strict=True):
            compare(plan, actual)
    for case in report['scenarios']:
        assert case['commission'] == 0
        compare(replay(tape, picks, case['slip'], case['delay'])[3], case)
    return dict(signals=len(plans), marks=len(daily) * 78, **stats, episode=episode)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plans', type=Path)
    print(verify(parser.parse_args().plans))
