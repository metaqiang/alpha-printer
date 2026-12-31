"""Perturb planned 10:05 entries by whole minutes, recomputing orders from 10:00.

Run with PYTHONPATH=. python -B -m experiments.jitter8 --source /path/to/parquet
using the original five-minute snapshot and the corresponding one-minute files.
Sensitivity checks include the alternative without the unconfirmed breakout discount.
"""

import argparse
import json
from math import floor
from pathlib import Path

import opening_flow as flow
from experiments.minute_audit8 import Ledger, replay, source_days


class Orders(flow.RelativeFlow):
    quotes = False

    def _enter(self, p, quote, stamp):
        self.plans.append(dict(p, opened=stamp))
        super()._enter(p, quote, stamp)


class Undiscounted(Orders):
    def adjustment(self, symbol, refs):
        return {**super().adjustment(symbol, refs), 'extensionFactor': 1.0}


def study(source, model=Orders):
    full = flow.panel()
    if full.fingerprint != flow.SNAPSHOT:
        raise ValueError('Requires original five-minute snapshot')
    panel = flow.OpeningPanel({s: full.data[s] for s in flow.DEFAULT})
    engine = model(panel, flow.FlowSettings(delay=1, symbols=flow.DEFAULT, short=True), 20)
    engine.plans = []
    engine.run()
    if engine.pauses or engine.maxdd >= engine.brake:
        raise ValueError('Requires unpaused default path')
    sessions, hashes = source_days(source, engine.plans)
    if any(None in b[30:381] for b in sessions.values()):
        raise ValueError('Missing 1m source coverage')
    out = dict(source=hashes, orders=len(engine.plans), results=[])
    for delay in range(11):
        ledger = Ledger(50000)
        count = brakes = 0
        for p in engine.plans:
            day = p['opened'][:10]
            signal = p['reference']
            side = p['side']
            bars = sessions[day, p['symbol']]
            entry = bars[30 + delay][0] * (1 + side * 0.0003)
            if side * (entry - p['limit']) > 0:
                continue
            count += 1
            scale = 0.5 if 1 - ledger.cash / ledger.peak + 1e-12 >= 0.08 else 1.0
            brakes += scale < 1
            budget = ledger.cash * 0.009 * scale * p['riskFactor']
            unit = signal * 1.005 * (0.015 + 0.0006 + 0.00003 + (5 / 36000 if side < 0 else 0)) + 0.000195
            qty = floor(min((budget - 0.02) / unit, ledger.cash * 0.65 * scale / (signal * 1.005)))
            t = dict(
                p,
                opened=f'{day} 10:{delay:02}',
                qty=qty,
                stop=entry * (1 - side * 0.015),
                target=entry * (1 + side * engine.target_rate),
            )
            replay(bars, t, ledger, 1, 3, 0, 5)
            if ledger.mdd >= 0.11:
                raise ValueError('Trial requires cooldown or risk intervention')
        if delay == 5:
            if abs(engine.cash - ledger.cash) >= 1e-6 or count != len(engine.trades):
                raise ValueError('Five-minute delay fails to reproduce base trades')
        out['results'].append(
            dict(
                delay=delay,
                filled=count,
                brakes=brakes,
                cagr=(ledger.cash / 50000) ** 0.2 - 1,
                **ledger.summary(),
            )
        )
    return out


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--source', type=Path, required=True)
    source = cli.parse_args().source
    result = study(source)
    result['noBandDiscount'] = study(source, Undiscounted)['results']
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
