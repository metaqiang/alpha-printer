"""A fixed activity ranking applied at four distinct intraday closes. No test year in memory."""

import argparse
from pathlib import Path
import json
import numpy as np
import pandas as pd
from experiments.screen5 import CODES, history, execute, run, grade, SPLIT


def research(folder):
    dates, bars = history(folder)
    op, hi, lo, c, v = np.moveaxis(bars, -1, 0)
    warm = np.stack(
        [
            pd.read_csv(folder / (s + '.csv'), nrows=78 * 20).volume.to_numpy().reshape(20, 78)
            for s in CODES
        ],
        axis=1,
    )
    opening = np.concatenate([warm, v], axis=0)[:, :, :6].sum(axis=2)
    prev = np.stack([opening[j : j + 20].mean(0) for j in range(len(dates))])
    rv = opening[20:] / prev
    opening_move = c[:, :, 5] / op[:, :, 0] - 1
    ranked = []
    for name, i in [('half_hour', 5), ('hour', 11), ('noon', 29), ('late', 53)]:
        now = c[:, :, i]
        vwap = (v[:, :, : i + 1] * c[:, :, : i + 1]).sum(-1) / v[:, :, : i + 1].sum(-1)
        direction = np.sign(opening_move)
        align = (now - vwap) * direction > 0
        # opening direction still confirmed by both price and intraday VWAP
        align &= (now - op[:, :, 0]) * direction > 0
        for threshold in [1.0, 1.25, 1.5] if i == 5 else [1.0, 1.5]:
            for short in [False, True]:
                active = (rv >= threshold) & align & (short | (direction > 0))
                # After inspecting the time-of-day pilot, test a broad and a
                # stock-filtered opening group. The filter only sees development.
                universes = [list(range(len(CODES)))]
                if i == 5:
                    stable = []
                    for j in range(len(CODES)):
                        dev = [
                            execute(bars[k, j], direction[k, j], i, 3) if active[k, j] else None
                            for k in range(SPLIT)
                        ]
                        stat = run(dates, dev, 3, 0, SPLIT)
                        if (
                            stat['count'] >= 35
                            and stat['net'] > 0
                            and min(stat['first'], stat['second']) > -0.005
                        ):
                            stable.append(j)
                    if len(stable) >= 3:
                        universes.append(stable)
                for idx in universes:
                    mask = active & np.isin(np.arange(len(CODES)), idx)[None, :]
                    opts = rv * mask
                    js = opts.argmax(1)

                    def orders(slip):
                        return [
                            execute(bars[k, j], direction[k, j], i, slip) if mask[k, j] else None
                            for k, j in enumerate(js)
                        ]

                    base = orders(3)
                    expensive = orders(6)
                    d = run(dates, base, 3, 0, SPLIT)
                    ds = run(dates, expensive, 6, 0, SPLIT)
                    m = run(dates, base, 3, SPLIT, len(dates))
                    s = run(dates, expensive, 6, SPLIT, len(dates))
                    ranked.append(
                        dict(
                            symbols=[CODES[j] for j in idx],
                            rule=name,
                            step=i,
                            threshold=threshold,
                            short=short,
                            development=d,
                            devStress=ds,
                            validation=m,
                            stress=s,
                            score=(2 * grade(m) + grade(s)) / 3,
                        )
                    )
    # Require consistent results in both halves of the development and validation
    # periods. Stress tests must also be profitable in both periods.
    for r in ranked:
        main = [r['development'], r['validation']]
        hard = [r['devStress'], r['stress']]
        consistent = all(
            m['count'] >= 75 and m['mdd'] < 0.06 and min(m['first'], m['second']) > 0 for m in main
        )
        r['eligible'] = bool(consistent and all(m['net'] > 0 and m['mdd'] < 0.06 for m in hard))
    return sorted(ranked, key=lambda x: (not x['eligible'], -x['score']))


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--input', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    result = research(args.input)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    for x in result:
        m = x['validation']
        print(
            x['eligible'],
            len(x['symbols']),
            x['rule'],
            x['threshold'],
            int(x['short']),
            *[
                round(u, 3)
                for u in [
                    x['development']['net'],
                    m['net'],
                    m['rate'],
                    m['month'],
                    m['sharpe'],
                    m['mdd'],
                    x['stress']['net'],
                ]
            ]
        )
