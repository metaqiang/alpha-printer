"""Attribute the single frozen intervention, with no selection or search."""

from math import isclose
from pathlib import Path
from hashlib import sha256
import json
from engine import WARM
from experiments.transfer6 import Fusion
from experiments.recovery6 import path_hash
from opening_flow import DEFAULT, FlowSettings, OpeningFlow, panel

HERE = Path(__file__).parent


def run():
    frozen = (HERE / 'confirm_transfer6.json').read_bytes()
    study = json.loads(frozen)
    orig = json.loads((HERE / 'recovery6.json').read_text())
    t = panel()
    mode = study['selected']
    assert mode == 'unconfirmed' and t.fingerprint == study['data']
    report = dict(source=sha256(frozen).hexdigest(), liveApproved=False)
    for label, start in [('full', WARM), ('confirmation', t.days.index('2025-10-01'))]:
        cfg = FlowSettings(short=True, delay=1, symbols=DEFAULT)
        old = OpeningFlow(t, cfg, start, len(t.days))
        old.quotes = False
        old.run()
        trial = Fusion(t, cfg, start, len(t.days), mode).run()
        for e, audit in ((old, orig), (trial, study)):
            assert path_hash(e.trades) == audit[label]['base']['pathSha256']
        dates = {}
        for a, b in zip(old.trades, trial.trades, strict=True):
            assert all(a[v] == b[v] for v in ('symbol', 'side', 'entry', 'exit', 'opened', 'exited'))
            year = a['opened'][:4]
            y = dates.setdefault(
                year,
                dict(
                    signals=0,
                    discounts=0,
                    avoidedLossUSD=0.0,
                    foregoneGainUSD=0.0,
                    netSizeEffectUSD=0.0,
                    accountEffectUSD=0.0,
                ),
            )
            y['signals'] += 1
            y['accountEffectUSD'] += b['pnl'] - a['pnl']
            if b['riskFactor'] < a['riskFactor'] - 1e-10:
                y['discounts'] += 1
                # Same NAV and pre-existing brake, continuous shares, linear fees.
                # This isolates the direct effect, excluding future compounding.
                delta = (b['riskFactor'] / a['riskFactor'] - 1) * a['pnl']
                y['avoidedLossUSD'] += max(0, delta)
                y['foregoneGainUSD'] += max(0, -delta)
                y['netSizeEffectUSD'] += delta
        report[label] = dict(
            years=dates, all={k: sum(x[k] for x in dates.values()) for k in next(iter(dates.values()))}
        )
        assert isclose(report[label]['all']['accountEffectUSD'], trial.nav - old.nav, abs_tol=1e-7)
    return report


if __name__ == '__main__':
    result = run()
    Path(__file__).with_suffix('.json').write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    for k in ('full', 'confirmation'):
        print(k, result[k]['all'])
