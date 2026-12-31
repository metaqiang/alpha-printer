"""Evaluate one locked candidate. All results are produced by the shipping execution engine."""

from dataclasses import asdict
import json
from pathlib import Path
from hashlib import sha256
from math import prod
from engine import ROOT, Settings, WARM, metrics
from strategies import weekly_stats, weekly_windows
from experiments.fortnight import annual
from opening_flow import (
    LEGACY as MODEL,
    DEFAULT,
    THRESHOLD,
    STOP,
    TARGET,
    SNAPSHOT,
    panel,
    FixedOpeningFlow as OpeningFlow,
)


def measure(tape, start, end, engine_type=OpeningFlow, **changes):
    cfg = Settings(symbols=DEFAULT, **dict({'delay': 1, 'short': True}, **changes))
    engine = engine_type(tape, cfg, start, end)
    engine.quotes = False
    engine.run()
    assert engine.done and not engine.position and not engine.pending
    stats = metrics(engine)
    assert abs(stats['pnl'] - sum(r['pnl'] for r in engine.trades)) < 1e-5
    win = weekly_windows(engine.daily)
    ss = lambda key, val: [x for x in engine.trades if x[key] == val]

    def side(rows):
        return dict(trades=len(rows), pnl=sum(t['pnl'] for t in rows))

    return dict(
        **stats,
        settings=asdict(cfg),
        weekly=weekly_stats(engine.daily),
        month=weekly_stats(engine.daily, window=30),
        nonoverlap=dict(count=len(win[::14]), positive=sum(x['ret'] > 0 for x in win[::14])),
        symbols={s: side(ss('symbol', s)) for s in DEFAULT},
        long=side(ss('side', 1)),
        short=side(ss('side', -1)),
        years=annual(engine),
        withoutLargestThree=stats['pnl'] - sum(sorted((x['pnl'] for x in engine.trades), reverse=True)[:3])
    )


def build():
    lock = Path(__file__).with_name('locked5.json')
    spec = json.loads(lock.read_text())
    selected = spec['selected']
    assert spec['model'] == MODEL and selected['step'] == 5 and selected['rule'] == 'half_hour'
    assert selected['symbols'] == list(DEFAULT) and selected['threshold'] == THRESHOLD
    assert selected['short'] and spec['delay'] == 1 and spec['stop'] == STOP and spec['target'] == TARGET
    t = panel()
    if t.fingerprint != SNAPSHOT:
        raise ValueError('本次复核需要原始研究快照，已停止写入报告')
    cut = t.days.index(spec['testStart'])
    assert t.days[cut - 1] == spec['selectionEnd']
    out = dict(locked=sha256(lock.read_bytes()).hexdigest(), data=t.fingerprint, liveApproved=False)
    for key, start, end in [
        ('development', WARM, t.split),
        ('validation', t.split, cut),
        ('confirmation', cut, len(t.days)),
        ('full', WARM, len(t.days)),
    ]:
        table = {}
        jobs = {'base': {}, 'double': {'slip': 6}}
        if key in ('confirmation', 'full'):
            jobs.update(
                late={'delay': 2},
                adverse={'delay': 2, 'slip': 6, 'commission': 1},
                longOnly={'short': False},
            )
        for name, params in jobs.items():
            m = table[name] = measure(t, start, end, **params)
            if key in ('development', 'validation'):
                q = selected[key if name == 'base' else 'devStress' if key == 'development' else 'stress']
                for u, v in [
                    (m['total'], q['net']),
                    (m['weekly']['rate'], q['rate']),
                    (m['mdd'], q['mdd']),
                    (m['sharpe'], q['sharpe']),
                    (m['trades'], q['count']),
                ]:
                    assert abs(u - v) < 1e-8, (key, name, u, v)
            print(
                key,
                name,
                *[
                    round(x, 5)
                    for x in (
                        m['total'],
                        m['weekly']['rate'],
                        m['month']['rate'],
                        m['mdd'],
                        m['sharpe'] or 0,
                        m['trades'],
                    )
                ],
                flush=True
            )
        out[key] = table
    Path(__file__).with_name('validated5.json').write_text(
        json.dumps(out, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )


if __name__ == '__main__':
    build()
