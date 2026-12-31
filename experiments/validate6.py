"""Evaluate the one locked rule using the same execution path as the UI.

TZ=UTC0 python3 -B -m experiments.validate6
"""

from hashlib import sha256
from math import isclose
from pathlib import Path
import json

from engine import WARM
from experiments.validate5 import measure
from opening_flow import DEFAULT, SNAPSHOT, ADAPTIVE as MODEL, OpeningFlow, panel

HERE = Path(__file__).parent
LAST_START = '2025-10-01'


def build():
    raw = (HERE / 'locked6.json').read_bytes()
    settings = json.loads(raw)
    if settings['selected'] != 'volume_realized' or list(DEFAULT) != settings['symbols']:
        raise ValueError('筛选结果与当前仓位规则不一致')
    candidate = settings['candidates'][settings['selected']]
    if candidate['failed'] or len(settings['candidates']) != 20:
        raise ValueError('筛选记录不完整')
    tape = panel()
    if tape.fingerprint != SNAPSHOT:
        raise ValueError('仅支持锁定研究快照，未更新复核记录')
    cut = tape.days.index(LAST_START)
    assert settings['end'] == tape.days[cut - 1]
    results = dict(
        model=MODEL,
        locked=sha256(raw).hexdigest(),
        data=tape.fingerprint,
        testStart=LAST_START,
        liveApproved=False,
    )
    for label, start, stop in [
        ('development', WARM, tape.split),
        ('validation', tape.split, cut),
        ('confirmation', cut, len(tape.days)),
        ('full', WARM, len(tape.days)),
    ]:
        group = results[label] = {}
        jobs = {'base': {}, 'double': {'slip': 6}}
        if label in ('confirmation', 'full'):
            jobs.update(
                late={'delay': 2},
                adverse={'delay': 2, 'slip': 6, 'commission': 1},
                longOnly={'short': False},
            )
        for job, params in jobs.items():
            row = group[job] = measure(tape, start, stop, engine_type=OpeningFlow, **params)
            if label in ('development', 'validation'):
                stage = label if job == 'base' else ('devStress' if label == 'development' else 'stress')
                record = candidate[stage]
                for value, key in [
                    (row['total'], 'net'),
                    (row['trades'], 'count'),
                    (row['mdd'], 'mdd'),
                    (row['sharpe'], 'sharpe'),
                    (row['weekly']['rate'], 'rate'),
                    (row['month']['rate'], 'month'),
                ]:
                    assert isclose(value, record[key], abs_tol=1e-10), (stage, key, value, record[key])
            assert sum(y['trades'] for y in row['years']) == row['trades']
            print(
                label,
                job,
                *[
                    round(v, 6)
                    for v in (
                        row['total'],
                        row['mdd'],
                        row['sharpe'],
                        row['weekly']['rate'],
                        row['month']['rate'],
                        row['trades'],
                    )
                ],
                flush=True
            )
    baseline = json.loads((HERE / 'validated5.json').read_text())
    old = baseline['full']['base']
    old_last = baseline['confirmation']['base']
    full = results['full']['base']
    last = results['confirmation']['base']
    results['researchGate'] = bool(
        full['total'] > 0
        and full['sharpe'] > old['sharpe']
        and full['mdd'] <= old['mdd']
        and last['total'] > 0
        and last['mdd'] <= old_last['mdd']
    )
    (HERE / 'validated6.json').write_text(
        json.dumps(results, indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    )


if __name__ == '__main__':
    build()
