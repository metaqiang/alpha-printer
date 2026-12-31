"""Exploratory simultaneous positions, restricted to the first four research years.
No tuning on the last year. No broker or forward model dependencies.
"""

from datetime import date
from itertools import product
import json
import math
from pathlib import Path
import numpy as np
import pandas as pd
from engine import ROOT, Settings, charge, hit
from experiments.screen5 import CODES, SPLIT, END
from opening_flow import DEFAULT, STOP
from strategies import weekly_stats

CAPITAL = 50000.0
MAX_GROSS = 0.9
BUDGET = 0.01
HALT = 0.06
CUT = 0.04
N = 995
CFG = Settings(short=True)


def load():
    data = []
    days = None
    for s in CODES:
        df = pd.read_csv(ROOT / 'data/market' / (s + '.csv'), nrows=(N + 20) * 78)
        stamps = df.timestamp.str.slice(0, 10).to_numpy().reshape(-1, 78)
        assert np.all(stamps == stamps[:, :1])
        if days is None:
            days = list(stamps[20:, 0])
        assert days == list(stamps[20:, 0])
        data.append(df.iloc[:, 1:].to_numpy().reshape(-1, 78, 5))
    assert days[0] == '2021-10-01' and days[SPLIT] == '2023-09-28' and days[-1] == END
    return days, np.stack(data, axis=1)


def features(prefix):
    # All features and ranking weights are fixed before any fill prices are read.
    v = prefix[:, :, :, 4]
    c = prefix[:, :, :, 3]
    o = prefix[:, :, 0, 0]
    vol = v.sum(axis=2)
    side = np.sign(c[:, :, -1] - o)
    wap = (c * v).sum(axis=2) / vol
    rv = vol[20:] / np.lib.stride_tricks.sliding_window_view(vol[:-1], 20, axis=0).mean(-1)
    valid = (rv >= 1.25) & ((c[:, :, -1] - wap) * side > 0)[20:]
    path = np.concatenate([o[:, :, None], c], axis=2)
    sigma = np.sqrt((np.diff(np.log(path), axis=2) ** 2).sum(axis=2))[20:]
    scale = np.sqrt(np.clip(rv / 2, 0.5, 1) * np.clip(STOP / np.maximum(sigma, STOP), 0.5, 1))
    return rv * valid * side[20:], scale, c[20:, :, -1]


def selection(scores, names, both, count):
    active = np.isin(CODES, names)
    ranks = np.where(active, np.abs(scores) if both else np.maximum(0, scores), 0.0)
    out = []
    for row in ranks:
        out.append([int(j) for j in np.argsort(-row, kind='stable')[:count] if row[j] > 0])
    return out


def simulate(days, bars, params, slip, left, right, budget=BUDGET, gross=MAX_GROSS):
    n, target, chosen, scores, factors, px = params
    nav = peak = CAPITAL
    dd = mdd = 0.0
    daily = []
    trades = 0
    halt = None
    max_gross = 0.0
    for j in range(left, right):
        initial = nav
        positions = {}
        cash = nav
        if chosen[j] and not halt:
            scale = 0.5 if dd >= CUT else 1.0
            weight = scale / len(chosen[j])
            for k in chosen[j]:
                side = int(np.sign(scores[j, k]))
                reference = float(px[j, k])
                unit = (
                    reference
                    * 1.005
                    * (STOP + 2 * slip / 1e4 + 0.00003 + (CFG.borrow / 36000 if side < 0 else 0))
                    + 0.000195
                )
                qty = math.floor(
                    min(
                        (initial * budget * weight * factors[j, k] - 0.02) / unit,
                        initial * gross * weight / (reference * 1.005),
                    )
                )
                price = float(bars[j, k, n + 1, 0]) * (1 + side * slip / 1e4)
                if qty < 1 or side * (price - reference * (1 + side * 0.005)) > 0:
                    continue
                fee = charge(price * qty, qty, side < 0, CFG) + (
                    price * qty * CFG.borrow / 36000 if side < 0 else 0
                )
                cash -= side * qty * price + fee
                positions[k] = (side, qty, price * (1 - side * STOP), price * (1 + side * target), price)
                trades += 1
            leverage = sum(q * p for _, q, _, _, p in positions.values()) / initial
            assert leverage <= 1
            max_gross = max(max_gross, leverage)
            close_all = False
            for i in range(n + 1, 77):
                if not positions:
                    break
                live = 0.0
                for k, (side, qty, stop, take, _) in list(positions.items()):
                    b = bars[j, k, i]
                    outcome = (b[0],) if close_all or i == 76 else hit(side, stop, take, (None, *b))
                    if outcome:
                        price = float(outcome[0]) * (1 - side * slip / 1e4)
                        cash += side * qty * price - charge(price * qty, qty, side > 0, CFG)
                        del positions[k]
                    else:
                        live += side * qty * float(b[3])
                nav = cash + live
                peak = max(peak, nav)
                dd = 1 - nav / peak
                mdd = max(mdd, dd)
                if dd >= HALT and halt is None:
                    halt = days[j]
                close_all = bool(halt) or nav <= initial * 0.9925
        assert not positions and abs(nav - cash) < 1e-6
        daily.append(dict(day=days[j], ret=nav / initial - 1))
    r = np.array([x['ret'] for x in daily])
    mid = len(daily) // 2
    span = (date.fromisoformat(days[right - 1]) - date.fromisoformat(days[left])).days + 1
    return dict(
        net=nav / CAPITAL - 1,
        cagr=(nav / CAPITAL) ** (365.2425 / span) - 1,
        mdd=mdd,
        sharpe=float(r.mean() / r.std(ddof=1) * math.sqrt(252)) if r.std() > 0 else None,
        rate=weekly_stats(daily)['rate'],
        trades=trades,
        halt=halt,
        gross=max_gross,
        first=float(np.prod(1 + r[:mid]) - 1),
        second=float(np.prod(1 + r[mid:]) - 1),
    )


def study():
    days, data = load()
    rows = []
    for n in (6, 12):
        score, factors, px = features(data[:, :, :n])
        for symbols, both, count, target in product(
            (DEFAULT, CODES), (True, False), (1, 3), (0.025, math.inf)
        ):
            chosen = selection(score, symbols, both, count)
            params = n, target, chosen, score, factors, px
            if len(symbols) == 6 and both and count == 1 and target == 0.025 and n == 6:
                ref = json.loads((ROOT / 'experiments/validated6.json').read_text())
                for label, a, b in [('development', 0, SPLIT), ('validation', SPLIT, N)]:
                    check = simulate(days, data[20:], params, 3, a, b, budget=0.002, gross=0.2)
                    for key, field in [
                        ('net', 'total'),
                        ('mdd', 'mdd'),
                        ('sharpe', 'sharpe'),
                        ('trades', 'trades'),
                    ]:
                        assert math.isclose(check[key], ref[label]['base'][field], abs_tol=1e-9)
            runs = {}
            for period, a, b in [('development', 0, SPLIT), ('validation', SPLIT, N)]:
                for slip in (3, 6):
                    runs[period + str(slip)] = simulate(days, data[20:], params, slip, a, b)
            ok = all(
                x['halt'] is None
                and x['mdd'] < 0.1
                and x['trades'] >= 75
                and min(x['first'], x['second']) > 0
                and x['cagr'] >= (0.10 if key.endswith('3') else 0.0)
                for key, x in runs.items()
            )
            rows.append(
                dict(
                    openMinutes=n * 5,
                    pool=len(symbols),
                    longShort=both,
                    maxNames=count,
                    takeProfit=target if math.isfinite(target) else None,
                    runs=runs,
                    eligible=ok,
                )
            )
    return dict(
        start=days[0],
        split=days[SPLIT],
        end=days[-1],
        budget=BUDGET,
        grossCap=MAX_GROSS,
        haltLimit=HALT,
        selected=None,
        liveApproved=False,
        results=rows,
    )


if __name__ == '__main__':
    result = study()
    Path(__file__).with_suffix('.json').write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    for x in sorted(
        result['results'],
        key=lambda row: min(row['runs'][s + '3']['cagr'] for s in ['development', 'validation']),
        reverse=True,
    )[:5]:
        print(
            x['openMinutes'],
            x['pool'],
            x['longShort'],
            x['maxNames'],
            x['takeProfit'],
            [(round(r['cagr'], 4), round(r['mdd'], 4), r['halt']) for r in x['runs'].values()],
        )
    print('eligible', sum(x['eligible'] for x in result['results']))
