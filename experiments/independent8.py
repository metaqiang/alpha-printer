"""Independent six-stock replay. Run TZ=UTC0 python3 -B -m experiments.independent8.

Only the verified bar loader and trade digest are shared with the published
implementation. This fixed study fails closed if a circuit breaker is needed.
"""

from math import ceil, floor, isclose
from statistics import median, pstdev

import backtests
import opening_flow as flow
from experiments.recovery6 import path_hash

POOL = ('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA')
CASES = {'base': (3, 1, 0), 'double': (6, 1, 0), 'adverse': (6, 2, 1)}


def select(tape, i):
    """No current-session information after 09:59:59 ET."""
    today = {s: tape.data[s][tape.days[i]][:6] for s in POOL}
    past = {s: [tape.data[s][day] for day in tape.days[i - 20 : i]] for s in POOL}
    early = {s: b[2][4] / b[0][1] - 1 for s, b in today.items()}

    def volume(bars):
        return sum(bar[5] for bar in bars[:6])

    rv = {s: 20 * volume(today[s]) / sum(map(volume, past[s])) for s in POOL}
    choices = []
    for s, b in today.items():
        op, px = b[0][1], b[-1][4]
        vwap = sum(bar[4] * bar[5] for bar in b) / volume(b)
        if px > max(op, vwap) and rv[s] >= 1.15:
            side = 1
        elif px < min(op, vwap) and rv[s] >= 1.25 and pstdev(r[4] for r in b) / op >= 0.005:
            side = -1
        else:
            continue
        peers = [p for p in POOL if p != s]
        if sum(rv[p] for p in peers) >= 1.25 * len(peers) or max(rv[p] for p in peers) >= 2:
            continue
        priority = side * (early[s] - median(early[p] for p in peers)) > 0
        choices.append((not priority, -rv[s], s, side))
    if not choices:
        return None
    _, _, s, side = min(choices)
    b, history = today[s], past[s]
    _, op, hi, lo, close, vol = b[0]
    px = b[-1][4]
    confirmed = (
        side * (close - op) > 0
        and side * (px - (hi if side > 0 else lo)) > 0
        and 20 * vol > sum(day[0][5] for day in history)
    )
    width = sum(abs(day[5][4] / day[0][1] - 1) for day in history[-14:]) / 14
    anchor = (max if side > 0 else min)(op, history[-1][-1][4])
    ratio = (anchor * (1 + side * width) - op) / (px - op)
    return s, side, px, 1.0 if confirmed else min(1.0, max(0.5, ratio))


def replay(tape, picks, slip, delay, commission):
    nav = peak = 50000.0
    mdd = 0.0
    signals, trades, marks = [], [], []
    rate = slip / 10000
    for day, pick in zip(tape.days[20:], picks, strict=True):
        opening = nav
        values = [opening] * 78
        if pick:
            s, d, price, factor = pick
            k = 6 + delay
            bars = tape.data[s][day]
            reference = price * 1.005
            borrow = 5 / 36000 if d < 0 else 0.0
            unit = reference * (0.015 + 2 * rate + 0.00003 + borrow) + 0.000195
            scale = 0.5 if 1 - opening / peak + 1e-12 >= 0.08 else 1.0
            budget = opening * 0.009 * scale * factor
            q = floor(min((budget - 2 * commission - 0.02) / unit, opening * 0.65 * scale / reference))
            assert q > 0
            signals.append((day + ' 10:00', s, d, q))
            entry = bars[k][1] * (1 + d * rate)
            if d * (entry - price * (1 + d * 0.005)) <= 0:
                stop, goal = entry * (1 - d * 0.015), entry * (1 + d * 0.05)
                fee = commission
                if d < 0:
                    fee += sale(entry, q)
                    fee += entry * q * 5 / 36000
                for j in range(k, 77):
                    stamp, op, hi, lo, close, _ = bars[j]
                    if j == 76:
                        quote, reason = op, '尾盘清仓'
                    elif d * (op - stop) <= 0:
                        quote, reason = op, '跳空止损'
                    elif d * (op - goal) >= 0:
                        quote, reason = goal, '止盈'
                    elif lo <= stop if d > 0 else hi >= stop:
                        quote, reason = stop, '止损'
                    elif hi >= goal if d > 0 else lo <= goal:
                        quote, reason = goal, '止盈'
                    else:
                        values[j] = opening + d * q * (close - entry) - fee
                        assert values[j] > opening * 0.9875, 'Intraday breaker requires a separate replay'
                        continue
                    break
                exit_px = quote * (1 - d * rate)
                cost = commission + (sale(exit_px, q) if d > 0 else 0)
                pnl = d * (exit_px - entry) * q - fee - cost
                values[j:] = [opening + pnl] * (78 - j)
                trades.append(
                    dict(
                        symbol=s,
                        side=d,
                        qty=q,
                        entry=entry,
                        exit=exit_px,
                        reason=reason,
                        opened=bars[k][0].strftime('%Y-%m-%d %H:%M'),
                        exited=stamp.strftime('%Y-%m-%d %H:%M'),
                        entry_fee=fee,
                        exit_fee=cost,
                        pnl=pnl,
                    )
                )
        for nav in values:
            peak = max(peak, nav)
            dd = 1 - nav / peak
            mdd = max(mdd, dd)
            marks.append((nav, dd))
        assert mdd < 0.11 - 1e-12, 'Recovery requires a separate replay'
    return signals, trades, marks, mdd


def sale(px, q):
    return (ceil(px * q * 0.0000206 * 100) + ceil(min(0.000195 * q, 9.79) * 100)) / 100


def verify():
    tape = flow.panel()
    assert tape.fingerprint == flow.SNAPSHOT
    assert (tape.days[20], tape.days[-1], len(tape.days) - 20) == ('2021-10-01', '2026-09-30', 1244)
    picks = [select(tape, i) for i in range(20, len(tape.days))]
    results = {}
    for name, (slip, delay, commission) in CASES.items():
        signals, trades, marks, mdd = replay(tape, picks, slip, delay, commission)
        config = dict(slip=slip, delay=delay, commission=commission)
        ref = backtests.replay_v8(dict(key='market', config=config, stress=False))
        assert ref['model'] == 'openingRelativeFlow' and tuple(ref['config']['symbols']) == POOL
        assert signals == [(p['signal'], p['symbol'], p['side'], p['qty']) for p in ref['signals']]
        assert len(signals) - len(trades) == len(ref['rejections'])
        for trade, actual in zip(trades, ref['trades'], strict=True):
            for key, x in trade.items():
                y = actual[key]
                same = isclose(x, y, rel_tol=0, abs_tol=1e-9) if isinstance(x, float) else x == y
                assert same, (name, trade['opened'], key, x, y)
        digest = path_hash(trades)
        assert digest == path_hash(ref['trades'])
        for (nav, dd), (ts, price, drawdown) in zip(marks, ref['points'][1:], strict=True):
            assert abs(nav - price) <= 0.00005001 and abs(dd - drawdown) <= 0.000000051, (name, ts)
        assert abs(mdd - ref['stats']['mdd']) < 1e-10
        results[name] = dict(
            pathSha256=digest,
            trades=len(trades),
            signals=len(signals),
            marks=len(marks),
            mdd=mdd,
            cagr=(marks[-1][0] / 50000) ** 0.2 - 1,
        )
    return results


if __name__ == '__main__':
    for case, result in verify().items():
        print(case, result)
