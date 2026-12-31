"""Single offline V6 sizing candidate, independently replayed on the 2016–21 grid.

    python3 -B -m experiments.early_target6 --cache /tmp/ap6early.npz

An order is chosen once from the first six bars and trailing twenty openings.
Use the earlier study's actual-fee and protective-exit functions; replace only
the offline risk limits and permit long-only selection before ranking stocks.
No production settings, orders or accounts are changed.
"""

import argparse
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from math import floor, isclose, isfinite, prod
from pathlib import Path

from backtests import annual_performance
from engine import BARS, WARM, Settings, hit, metrics
from experiments.early_audit6 import SCENARIOS, grid
from experiments.risk6 import BudgetExperiment, SYMBOLS, STOP, scale_for
from marketdata import BAR
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Limits:
    risk_pct: float
    nominal_pct: int
    half_at: float
    halt_at: float
    day_limit: float


TARGET = Limits(0.90, 65, 0.08, 0.11, 0.0125)


def decide(e, d, limits):
    refs = e.tape.refs(d)
    prefix = {s: e.tape.data[s][e.day][:6] for s in SYMBOLS}
    if any(
        not isfinite(refs[s])
        or refs[s] <= 0
        or len(rows) != 6
        or any(not isfinite(b[5]) or b[5] <= 0 for b in rows)
        for s, rows in prefix.items()
    ):
        e.skipped.append(e.day)
        return None
    if e.halted:
        return None
    candidates = []
    for s, rows in prefix.items():
        volume = sum(b[5] for b in rows)
        rv = volume / refs[s]
        close = rows[-1][4]
        avg = sum(b[4] * b[5] for b in rows) / volume
        side = 1 if close > rows[0][1] else -1 if e.cfg.short and close < rows[0][1] else 0
        if rv >= 1.25 and side * (close - avg) > 0:
            candidates.append((-rv, s, side, close))
    if not candidates:
        return None
    minus_rv, s, side, px = min(candidates)
    factor = scale_for(prefix[s], -minus_rv, 'volume_realized')
    brake = 0.5 if e.dd >= limits.half_at else 1.0
    budget = e.nav * limits.risk_pct / 100 * brake * factor
    nominal = e.nav * limits.nominal_pct / 100 * brake
    unit = (
        px * 1.005 * (STOP + 2 * e.cfg.slip / 1e4 + 0.00003 + (e.cfg.borrow / 36000 if side < 0 else 0))
        + 0.000195
    )
    qty = floor(min((budget - 2 * e.cfg.commission - 0.02) / unit, nominal / (px * 1.005)))
    if qty < 1:
        return None
    return dict(
        symbol=s,
        side=side,
        qty=qty,
        limit=px * (1 + side * 0.005),
        signal=e.day + ' 10:00',
        fraction=STOP,
        preTradeNAV=e.nav,
        reduced=brake < 1,
        riskBudget=budget,
    )


def simulate(tape, coverage, slip, short, case, limits=TARGET):
    cfg = Settings(symbols=SYMBOLS, short=short, delay=1, slip=slip)
    e = BudgetExperiment(tape, cfg, WARM, len(tape.days))
    e.skipped = []
    unknown = []
    day_brakes = set()
    first_halt = None
    marked = 0.0
    for d in range(e.start, e.end):
        e.day = tape.days[d]
        e.open_nav = e.nav
        e.daily_halt = False
        order = None
        clock = tape.data[SYMBOLS[0]][e.day]
        for i in range(BARS):
            ts = clock[i][0]
            if i == 5:
                order = decide(e, d, limits)
            if i == 6 + cfg.delay and order:
                s = order['symbol']
                if not tape.starts[d, SYMBOLS.index(s), i]:
                    raise ValueError(f'{e.day} {s} missing open at entry')
                e._enter(order, tape.data[s][e.day][i][1], ts.strftime('%Y-%m-%d %H:%M'))
            if e.position:
                p = e.position
                s = p['symbol']
                row = tape.data[s][e.day][i]
                stamp = ts.strftime('%Y-%m-%d %H:%M')
                if not isfinite(row[1]):
                    # Separate sensitivity settlements only, never inferred quotes.
                    unknown.append(
                        dict(day=e.day, symbol=s, opened=p['opened'], gapStarts=stamp, settlement=case)
                    )
                    e._exit(p[case], e.day + ' unknown', 'Unobserved path')
                elif e.exit_next or i >= 76:
                    e._exit(row[1], stamp, e.exit_next or '尾盘清仓')
                else:
                    outcome = hit(p['side'], p['stop'], p['target'], row)
                    if outcome:
                        e._exit(outcome[0], stamp, outcome[1])
            e.nav = e.cash
            if e.position:
                value = e.position['qty'] * row[4]
                e.nav += e.position['side'] * value
                marked = max(marked, value / e.nav)
            e.peak = max(e.peak, e.nav)
            e.dd = 1 - e.nav / e.peak
            e.maxdd = max(e.maxdd, e.dd)
            e.daily_halt |= e.nav <= e.open_nav * (1 - limits.day_limit)
            e.halted |= e.dd >= limits.halt_at
            if e.halted and not first_halt:
                first_halt = (ts + BAR).strftime('%Y-%m-%d %H:%M')
            if e.daily_halt:
                day_brakes.add(e.day)
            if e.position and (e.halted or e.daily_halt):
                e.exit_next = '风险熔断'
            e.curve.append((e.day, e.nav, e.dd))
            e.index += 1
        assert not e.position
        e.daily.append(dict(day=e.day, ret=e.nav / e.open_nav - 1, nav=e.nav))
    assert e.done and e.skipped == coverage['skippedDates']
    assert not any(t['side'] < 0 for t in e.trades) or short
    assert all(
        r['ret'] == 0 for r in e.daily if r['day'] in e.skipped or first_halt and r['day'] > first_halt[:10]
    )
    m = metrics(e)
    assert isclose(m['pnl'], sum(t['pnl'] for t in e.trades), abs_tol=1e-6)
    years = annual_performance(e)
    assert isclose(prod(1 + r['total'] for r in years), 1 + m['total'], abs_tol=1e-10)
    span = (date.fromisoformat(m['end']) - date.fromisoformat(m['start'])).days + 1
    cagr = (1 + m['total']) ** (365.25 / span) - 1
    weight = max(t['qty'] * t['entry'] / t['preTradeNAV'] for t in e.trades)
    assert max(weight, marked) < 1.0
    return dict(
        net=m['total'],
        cagr=cagr,
        mdd=m['mdd'],
        sharpe=m['sharpe'],
        rate14=weekly_stats(e.daily)['rate'],
        trades=m['trades'],
        shorts=sum(t['side'] < 0 for t in e.trades),
        pnl=m['pnl'],
        fees=m['fees'],
        slippage=m['impact'],
        haltedAt=first_halt,
        haltedSessions=sum(d['day'] > first_halt[:10] for d in e.daily) if first_halt else 0,
        dailyBrakes=len(day_brakes),
        downsizedTrades=sum(t['reduced'] for t in e.trades),
        peakEntryWeight=weight,
        peakCloseWeight=marked,
        unknownWhileHeld=unknown,
        worstDailyReturn=min(r['ret'] for r in e.daily),
        years=years,
    )


def study(path):
    previous = json.loads((HERE / 'early6.json').read_text())
    assert (
        previous['selected'] == 'volume_realized'
        and previous['locked'] == sha256((HERE / 'locked6.json').read_bytes()).hexdigest()
    )
    tape, coverage = grid(path)
    assert coverage == previous['coverage']
    # Validate this independent loop against the two prior frozen paths.
    capacity = json.loads((HERE / 'early_capacity6.json').read_text())
    for limits, ref in [
        (Limits(0.2, 20, 0.04, 0.06, 0.0075), capacity['results'][0]['base']['stop']),
        (Limits(0.8, 65, 0.04, 0.06, 0.0075), capacity['results'][2]['double']['target']),
    ]:
        first = limits.risk_pct == 0.2
        replay = simulate(tape, coverage, 3 if first else 6, True, 'stop' if first else 'target', limits)
        for metric in ('net', 'cagr', 'sharpe', 'mdd', 'fees', 'slippage'):
            assert isclose(replay[metric], ref[metric], abs_tol=1e-9), metric
        assert replay['trades'] == ref['count']
        assert (replay['haltedAt'] or '')[:10] == (ref['firstHalt'] or '')
    results = {}
    for short, label in ((True, 'both'), (False, 'longOnly')):
        results[label] = {}
        for slip, cost in ((3, 'base'), (6, 'double')):
            results[label][cost] = {}
            for case in SCENARIOS:
                m = simulate(tape, coverage, slip, short, case)
                results[label][cost][case] = m
                print(
                    label,
                    slip,
                    case,
                    *[round(m[k], 6) for k in ('net', 'cagr', 'mdd', 'sharpe', 'rate14', 'trades')],
                    m['haltedAt'],
                    flush=True,
                )
    return dict(
        name='不恢复对照',
        recovery=False,
        locked=previous['locked'],
        selected=previous['selected'],
        liveApproved=False,
        limits=vars(TARGET),
        first=coverage['first'],
        last=coverage['last'],
        days=coverage['days'],
        skipped=coverage['skippedAtSignal'],
        gridDigest=coverage['gridDigest'],
        symbols=SYMBOLS,
        assumptions=[
            'Independent stress test only. Six stocks had been selected on later history.',
            'Absolute 11% halt persists. 8% drawdown halves new budget and notional limit. The 1.25% day brake resets each session.',
            '3 or 6 bp each side, one 5-minute delay. Long-only disallows shorts before candidate ranking.',
            'One missing holding interval on 2016-02-22 from 10:30 to 11:10 ET. Stop and target settlements are hypothetical, not bounds.',
            'CAGR uses inclusive calendar days and 365.25 days per year. Annual peaks reset each January. All idle days remain included.',
        ],
        results=results,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=Path('/tmp/ap6early.npz'))
    parser.add_argument('--output', type=Path, default=HERE / 'early_target6.json')
    args = parser.parse_args()
    output = study(args.cache)
    args.output.write_text(json.dumps(output, indent=2, ensure_ascii=False, allow_nan=False) + '\n')
