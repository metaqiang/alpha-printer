"""Retrospective selection stress, using only 2021-10 through 2026-09.

The menu was built after seeing all five years. This exercise measures sensitivity
to the choice of tuning window. It cannot restore an untouched test set.
"""

from bisect import bisect_left
from pathlib import Path

from engine import WARM, metrics
import opening_flow as flow
from experiments.release8 import save
from experiments.sensitivity8 import versions


def study():
    full = flow.panel()
    assert full.fingerprint == flow.SNAPSHOT
    tape = flow.OpeningPanel({s: full.data[s] for s in flow.DEFAULT})
    assert tape.days == full.days and tape.days[WARM] == '2021-10-01'
    cfg = flow.FlowSettings(short=True, delay=1, symbols=flow.DEFAULT)
    choices = {name: (cls, settings) for name, cls, settings in versions()}

    def test(name, first, last):
        cls, settings = choices[name]
        model = cls(
            tape, cfg, bisect_left(tape.days, f'{first}-10-01'), bisect_left(tape.days, f'{last}-10-01')
        )
        model.quotes = False
        for key, value in settings.items():
            setattr(model, key, value)
        stats = metrics(model.run())
        return {k: stats[k] for k in ('start', 'end', 'days', 'trades', 'total', 'mdd', 'sharpe')}

    cases = []
    for year in (2023, 2024, 2025):
        train = {k: test(k, year - 2, year) for k in choices}
        # Limit training drawdown only. No later performance enters ranking.
        eligible = [k for k in train if train[k]['mdd'] <= 0.0791]
        winner = min(eligible, key=lambda k: (-train[k]['total'], k)) if eligible else None
        row = dict(
            year=year,
            train=train,
            selected=winner,
            nextYear=test(winner, year, year + 1) if winner else None,
            v7=test('v7', year, year + 1),
            v8=test('v8', year, year + 1),
        )
        cases.append(row)
        print(year, winner, row['nextYear'], row['v7'], row['v8'], flush=True)
    return dict(
        data=flow.SNAPSHOT,
        cost='base',
        independentHoldout=False,
        candidates=len(choices),
        method='每次用过去两年，选回撤不超过 7.91% 且累计收益最高的规则。分别重置五万美元复算下一年。候选集在全样本研究后整理。',
        cases=cases,
    )


if __name__ == '__main__':
    save(Path(__file__).with_suffix('.json'), study())
