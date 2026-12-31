"""Stress a fixed V6 sizing rule on the older grid. Offline only.

Run experiments.early6 and experiments.early_audit6 first, then:
    python3 -B -m experiments.early_capacity6 --cache /tmp/ap6early.npz

No desk settings or strategy selection change. Size is set using only the
signal snapshot. Preserve the 4% brake, 6% halt, 0.75% intraday loss brake,
committed prices, outage cases and integer shares in the original engine.
"""

import argparse
from datetime import date
from hashlib import sha256
import json
from math import floor, isclose, isfinite
from pathlib import Path

from engine import metrics
from experiments.early_audit6 import EarlierRun, SCENARIOS, grid
from experiments.risk6 import STOP
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent
PRESETS = ((0.2, 20), (0.6, 50), (0.8, 65), (1.0, 80))
YEAR = 365.25


class EarlierCapacity(EarlierRun):
    def __init__(self, tape, slip, case, risk_pct, notional_pct):
        super().__init__(tape, 'volume_realized', slip, case)
        self.risk_pct = risk_pct
        self.notional_pct = notional_pct
        self.max_filled_weight = 0.0
        self.daily_halt_days = set()
        self.reduced = 0

    def _scan(self, i, refs):
        super()._scan(i, refs)
        if i != 5 or not self.pending:
            return
        p = self.pending
        brake = 0.5 if self.dd >= 0.04 else 1.0
        px = self.history[p['symbol']][-1][4]
        unit = (
            px
            * 1.005
            * (STOP + 2 * self.cfg.slip / 1e4 + 0.00003 + (self.cfg.borrow / 36000 if p['side'] < 0 else 0))
            + 0.000195
        )
        budget = self.nav * self.risk_pct / 100 * brake * p['factor']
        maximum = self.nav * (self.notional_pct / 100) * brake
        units = floor(min((budget - 2 * self.cfg.commission - 0.02) / unit, maximum / (px * 1.005)))
        assert units >= p['qty'] > 0
        p['qty'] = units
        p['brake'] = brake

    def _enter(self, order, quote, stamp):
        balance = self.nav
        super()._enter(order, quote, stamp)
        if self.position:
            weight = self.position['qty'] * self.position['entry'] / balance
            assert weight < 1.0
            self.max_filled_weight = max(self.max_filled_weight, weight)
            self.reduced += int(order['brake'] < 1)

    def step(self):
        advancing = super().step()
        if advancing and self.daily_halt:
            self.daily_halt_days.add(self.day)
        return advancing


def simulate(tape, slip, case, risk_pct, notional_pct, coverage):
    e = EarlierCapacity(tape, slip, case, risk_pct, notional_pct).run()
    assert e.done and not e.position and not e.pending
    assert len(e.daily) == coverage['days'] and all(isfinite(r['ret']) for r in e.daily)
    assert e.skipped == coverage['skippedDates']
    blocked = set(e.skipped)
    assert all(d['ret'] == 0 for d in e.daily if d['day'] in blocked)
    if e.halted:
        assert all(d['ret'] == 0 for d in e.daily if d['day'] > e.halt_day)
    m = metrics(e)
    assert isclose(m['pnl'], sum(t['pnl'] for t in e.trades), abs_tol=1e-5)
    full_days = (date.fromisoformat(m['end']) - date.fromisoformat(m['start'])).days + 1
    cagr = (1 + m['total']) ** (YEAR / full_days) - 1
    windows = weekly_stats(e.daily)
    return dict(
        cagr=cagr,
        net=m['total'],
        pnl=m['pnl'],
        mdd=m['mdd'],
        sharpe=m['sharpe'],
        count=m['trades'],
        shorts=sum(t['side'] < 0 for t in e.trades),
        fees=m['fees'],
        slippage=m['impact'],
        rate=windows['rate'],
        maxEntryWeight=e.max_filled_weight,
        reducedTrades=e.reduced,
        dailyHaltSessions=len(e.daily_halt_days),
        firstHalt=e.halt_day,
        halted=m['halted'],
        unknownWhileHeld=e.missing,
        meetsBoth=cagr >= 0.1 and m['mdd'] < 0.1,
    )


def study(path):
    ref = json.loads((HERE / 'early6.json').read_text())
    assert ref['selected'] == 'volume_realized'
    assert ref['locked'] == sha256((HERE / 'locked6.json').read_bytes()).hexdigest()
    tape, coverage = grid(path)
    assert coverage == ref['coverage']
    rows = []
    for risk, cap in PRESETS:
        row = dict(riskPct=risk, notionalPct=cap)
        for slip, name in ((3, 'base'), (6, 'double')):
            row[name] = {}
            for case in SCENARIOS:
                result = simulate(tape, slip, case, risk, cap, coverage)
                row[name][case] = result
                original = ref['results']['volume_realized'][name][case]
                if (risk, cap) == PRESETS[0]:
                    for k in ('net', 'sharpe', 'mdd', 'rate', 'count', 'fees', 'slippage'):
                        assert isclose(result[k], original[k], abs_tol=1e-10), k
                assert len(result['unknownWhileHeld']) == len(original['unknownWhileHeld'])
                for gap, event in zip(result['unknownWhileHeld'], original['unknownWhileHeld']):
                    assert gap.items() <= event.items()
                    gap['firstObservedAgain'] = event['firstObservedAgain']
                print(
                    risk,
                    cap,
                    slip,
                    case,
                    *[
                        round(result[k], 6)
                        for k in ('cagr', 'net', 'mdd', 'sharpe', 'rate', 'count', 'maxEntryWeight')
                    ],
                    result['firstHalt'],
                    flush=True
                )
        rows.append(row)
    return dict(
        locked=ref['locked'],
        selected=ref['selected'],
        liveApproved=False,
        first=coverage['first'],
        last=coverage['last'],
        days=coverage['days'],
        skipped=coverage['skippedAtSignal'],
        gridDigest=coverage['gridDigest'],
        cagrDaysPerYear=YEAR,
        results=rows,
        assumptions=[
            'Capacity sensitivity only, using the six stocks selected with later history.',
            'Risk and nominal limits are percentages of NAV. Volume and volatility scale risk before sizing.',
            'Keep all calendar days after a permanent risk halt. CAGR uses inclusive elapsed calendar days.',
            'The unresolved 2016-02-22 NVDA position is settled hypothetically at the stop or target with costs. Neither case bounds actual execution.',
        ],
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=Path('/tmp/ap6early.npz'))
    parser.add_argument('--output', type=Path, default=HERE / 'early_capacity6.json')
    args = parser.parse_args()
    output = study(args.cache)
    args.output.write_text(json.dumps(output, indent=2, allow_nan=False) + '\n')
