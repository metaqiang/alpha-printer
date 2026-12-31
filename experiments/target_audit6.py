"""Independent, fixed offline sizing audit for the six V6 stocks.

TZ=UTC0 python3 -B -m experiments.target_audit6

Only the portfolio risk limits differ from V6. This replay starts from cash
per segment, computes signals on the first six bars and marks every five
minutes. No live modules or account operations. No parameter search.
"""

from collections import defaultdict
from dataclasses import dataclass, asdict
from datetime import date, timedelta
from hashlib import sha256
import json
from math import floor, isclose, prod, sqrt
from pathlib import Path
from statistics import mean, stdev

from engine import BARS, Settings, WARM, charge, hit
from experiments.risk6 import SYMBOLS, scale_for
import opening_flow as flow
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Limits:
    riskPct: float
    notional: float
    reduceAt: float
    stopAt: float
    dailyLoss: float


PRODUCTION = Limits(0.20, 0.20, 0.04, 0.06, 0.0075)
PROPOSAL = Limits(0.90, 0.65, 0.08, 0.11, 0.0125)
COSTS = {'base': (3, 1, 0), 'double': (6, 1, 0), 'adverse': (6, 2, 1)}


def pick(tape, d, short):
    candidates = []
    day = tape.days[d]
    for s in SYMBOLS:
        bars = tape.data[s][day][:6]
        volume = sum(b[5] for b in bars)
        prior = sum(sum(b[5] for b in tape.data[s][p][:6]) for p in tape.days[d - WARM : d]) / WARM
        rv = volume / prior
        last = bars[-1][4]
        weighted = sum(b[4] * b[5] for b in bars) / volume
        side = 1 if last > bars[0][1] else -1 if short and last < bars[0][1] else 0
        if rv >= 1.25 and (last - weighted) * side > 0:
            factor = scale_for(bars, rv, 'volume_realized')
            candidates.append((-rv, s, side, last, factor))
    return min(candidates) if candidates else None


def sharpe(daily):
    x = [r['ret'] for r in daily]
    vol = stdev(x) if len(x) > 1 else 0
    return mean(x) / vol * sqrt(252) if vol else None


def evaluate(tape, series, a, b, period, limits, costs, short):
    slip, delay, commission = COSTS[costs]
    cfg = Settings(symbols=SYMBOLS, short=short, slip=slip, delay=delay, commission=commission)
    cash = nav = peak = cfg.capital
    dd = worst = fees = impact = exposure = marked = 0.0
    halt = None
    trades = []
    reasons = defaultdict(int)
    reductions = daily_brakes = rejections = 0
    days = []
    years = {}
    for d in range(a, b):
        day = tape.days[d]
        opening = nav
        y = years.setdefault(day[:4], dict(start=day, opening=nav, peak=nav, mdd=0.0, trades=0, daily=[]))
        idea = series[d] if not halt else None
        if idea:
            rv, s, sign, px, factor = idea
            brake = 0.5 if dd >= limits.reduceAt else 1.0
            budget = nav * limits.riskPct / 100 * brake * factor
            borrow = cfg.borrow / 36000 if sign < 0 else 0
            unit = px * 1.005 * (0.015 + 2 * slip / 10000 + 0.00003 + borrow) + 0.000195
            qty = floor(
                min((budget - 2 * commission - 0.02) / unit, nav * limits.notional * brake / (px * 1.005))
            )
            assert qty > 0
            bars = tape.data[s][day]
            at = 6 + delay
            raw = bars[at][1]
            entry = raw * (1 + sign * slip / 10000)
            if sign * (entry - px * (1 + sign * 0.005)) > 0:
                rejections += 1
            else:
                reductions += int(brake < 1)
                exposure = max(exposure, entry * qty / nav)
                initial_fee = charge(entry * qty, qty, sign < 0, cfg)
                if sign < 0:
                    initial_fee += entry * qty * cfg.borrow / 36000
                impact += abs(entry - raw) * qty
                fees += initial_fee
                cash -= sign * entry * qty + initial_fee
                stop, target = entry * (1 - sign * 0.015), entry * (1 + sign * 0.025)
                daily_halt = False
                for i in range(at, 77):
                    bar = bars[i]
                    if halt or daily_halt:
                        outcome = (bar[1], '风险熔断')
                    elif i == 76:
                        outcome = (bar[1], '尾盘清仓')
                    else:
                        outcome = hit(sign, stop, target, bar)
                    if outcome:
                        quote, reason = outcome
                        exit_price = quote * (1 - sign * slip / 10000)
                        closing_fee = charge(exit_price * qty, qty, sign > 0, cfg)
                        fees += closing_fee
                        impact += abs(exit_price - quote) * qty
                        cash += sign * exit_price * qty - closing_fee
                        nav = cash
                        pnl = sign * (exit_price - entry) * qty - initial_fee - closing_fee
                        trades.append((day, s, sign, qty, at, i, pnl))
                        y['trades'] += 1
                        reasons[reason] += 1
                    else:
                        nav = cash + sign * bar[4] * qty
                        marked = max(marked, bar[4] * qty / nav)
                    peak = max(peak, nav)
                    dd = 1 - nav / peak
                    worst = max(worst, dd)
                    # Match the display engine's four-decimal equity curve for year summaries.
                    rounded = round(nav, 4)
                    y['peak'] = max(y['peak'], rounded)
                    y['mdd'] = max(y['mdd'], 1 - rounded / y['peak'])
                    daily_halt |= nav <= opening * (1 - limits.dailyLoss)
                    if dd >= limits.stopAt and not halt:
                        halt = (bar[0] + timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M')
                    if outcome:
                        break
                daily_brakes += int(daily_halt)
        assert nav == cash
        row = dict(day=day, ret=nav / opening - 1)
        days.append(row)
        y['daily'].append(row)
        y['closing'] = nav
    annual = []
    for year, y in years.items():
        annual.append(
            dict(
                year=int(year),
                start=y['start'],
                end=y['daily'][-1]['day'],
                days=len(y['daily']),
                trades=y['trades'],
                total=y['closing'] / y['opening'] - 1,
                mdd=y['mdd'],
                pnl=y['closing'] - y['opening'],
                sharpe=sharpe(y['daily']),
            )
        )
    net = nav / cfg.capital - 1
    span = (date.fromisoformat(days[-1]['day']) - date.fromisoformat(days[0]['day'])).days + 1
    length = {'full': 5.0, 'confirmation': 1.0}.get(period, span / 365.25)
    assert isclose(prod(1 + y['total'] for y in annual), 1 + net, abs_tol=1e-10)
    assert isclose(sum(t[-1] for t in trades), nav - cfg.capital, abs_tol=1e-6)
    completed = [y for y in annual if y['start'][5:7] == '01' and y['end'][5:7] == '12']
    return dict(
        start=days[0]['day'],
        end=days[-1]['day'],
        days=len(days),
        total=net,
        pnl=nav - cfg.capital,
        cagr=(1 + net) ** (1 / length) - 1,
        mdd=worst,
        sharpe=sharpe(days),
        trades=len(trades),
        shortTrades=sum(t[2] < 0 for t in trades),
        shortPnl=sum(t[-1] for t in trades if t[2] < 0),
        fees=fees,
        impact=impact,
        peakEntryWeight=exposure,
        peakCloseWeight=marked,
        downsizedTrades=reductions,
        dailyBrakes=daily_brakes,
        haltedAt=halt,
        rejections=rejections,
        exits=dict(reasons),
        worstDailyReturn=min(r['ret'] for r in days),
        rate14=weekly_stats(days)['rate'],
        rate30=weekly_stats(days, 30)['rate'],
        fullCalendarYears=len(completed),
        yearsWithNetAtLeast10Pct=sum(y['total'] >= 0.1 for y in completed),
        pathSha256=sha256(json.dumps(trades, separators=(',', ':')).encode()).hexdigest(),
        years=annual,
    )


def study():
    ref = json.loads((HERE / 'validated6.json').read_text())
    assert ref['locked'] == sha256((HERE / 'locked6.json').read_bytes()).hexdigest()
    data = flow.panel()
    assert data.fingerprint == ref['data'] == flow.SNAPSHOT
    t = flow.OpeningPanel({s: data.data[s] for s in SYMBOLS})
    assert t.symbols == SYMBOLS and t.days == data.days
    cut = t.days.index(ref['testStart'])
    schedule = [
        ('full', WARM, len(t.days)),
        ('confirmation', cut, len(t.days)),
        ('development', WARM, t.split),
        ('validation', t.split, cut),
    ]
    out = dict(
        name='不恢复对照',
        autoResume=False,
        limits=asdict(PROPOSAL),
        symbols=SYMBOLS,
        locked=ref['locked'],
        data=ref['data'],
        costs={
            k: dict(slipBpPerSide=i, extraDelayMinutes=j * 5, commissionUsdPerOrder=k2)
            for k, (i, j, k2) in COSTS.items()
        },
        liveApproved=False,
        selection=False,
        method='11% 回撤触发永久熔断，不自动恢复。固定预算独立逐柱复算。四个区段从五万美元分别起算，跨自然年持续计账，年内回撤峰值逐年重设。只做多在选股前排除空头。未修改交易台。',
    )
    checks = 0
    for short, key in [(True, 'both'), (False, 'longOnly')]:
        signals = {d: pick(t, d, short) for d in range(WARM, len(t.days))}
        result = out[key] = {}
        for period, a, b in schedule:
            part = result[period] = {}
            for scenario in COSTS:
                ref_key = scenario if short else 'longOnly' if scenario == 'base' else None
                if ref_key in ref[period]:
                    old = evaluate(t, signals, a, b, period, PRODUCTION, scenario, short)
                    expected = ref[period][ref_key]
                    for k in ('total', 'pnl', 'trades', 'mdd', 'sharpe', 'fees', 'impact'):
                        assert isclose(old[k], expected[k], abs_tol=1e-8), (
                            period,
                            ref_key,
                            k,
                            old[k],
                            expected[k],
                        )
                    for v, w in zip(old['years'], expected['years'], strict=True):
                        for k in ('total', 'pnl', 'trades', 'mdd', 'sharpe'):
                            assert isclose(v[k], w[k], abs_tol=1e-8), (period, ref_key, k, v[k], w[k])
                    checks += 1
                r = part[scenario] = evaluate(t, signals, a, b, period, PROPOSAL, scenario, short)
                print(
                    key,
                    period,
                    scenario,
                    *[round(r[k], 5) for k in ('total', 'cagr', 'mdd', 'sharpe', 'rate14')],
                    r['haltedAt'],
                    [round(y['total'] * 100, 2) for y in r['years']],
                    flush=True
                )
    out['baselineChecks'] = checks
    return out


if __name__ == '__main__':
    result = study()
    (HERE / 'target_audit6.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
