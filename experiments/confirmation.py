"""Extra confirmation diagnostics for the 14-day experiment.

This report does not participate in ranking. Run after the main selection is locked.
"""

import json
import multiprocessing as mp
from pathlib import Path
from engine import WARM, Settings, metrics
from strategies import make_engine, weekly_stats
from research import panel
from experiments import fortnight

OUT = Path(__file__).with_suffix('.json')


def inspect(job):
    key, model, short = job
    t = panel(key)
    start = WARM + int((len(t.days) - WARM) * 0.8)
    e = make_engine(model, t, Settings(short=short, delay=1), start, len(t.days))
    if hasattr(e, 'quotes'):
        e.quotes = False
    e.run()
    m = metrics(e)
    side = []
    for d in (1, -1):
        trades = [x for x in e.trades if x['side'] == d]
        side.append(dict(side=d, count=len(trades), pnl=sum(x['pnl'] for x in trades)))
    return (
        short,
        model,
        dict(
            month=weekly_stats(e.daily, window=30),
            sides=side,
            ref=m['pnl'],
            first=m['start'],
            last=m['end'],
        ),
    )


def build():
    doc = json.loads(fortnight.OUT.read_text())
    t = panel(doc['key'])
    assert (
        doc['key'] == 'recent' and doc['fingerprint'] == t.fingerprint and doc['code'] == fortnight.digest()
    )
    books = [doc, doc['longOnly']]
    jobs = [(doc['key'], r['model'], d['short']) for d in books for r in d['models']]
    result = dict(code=doc['code'], fingerprint=t.fingerprint, long={}, both={})
    with mp.get_context('fork' if 'fork' in mp.get_all_start_methods() else 'spawn').Pool(2) as pool:
        for short, name, val in pool.imap_unordered(inspect, jobs):
            result['both' if short else 'long'][name] = val
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


if __name__ == '__main__':
    build()
