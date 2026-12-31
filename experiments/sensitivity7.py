"""Predefined sensitivity checks of the deployed six-stock rule. No tuning."""

import json
from pathlib import Path
import backtests
import opening_flow as flow
from experiments.recovery6 import path_hash


def check():
    assert flow.panel().fingerprint == flow.SNAPSHOT and flow.FUSION == 'openingFlowFusion'
    cases = {'all': {}, 'longOnly': {'short': False}}
    cases.update({f'omit_{s}': {'symbols': [k for k in flow.DEFAULT if k != s]} for s in flow.DEFAULT})
    frozen = json.loads(Path(__file__).with_name('release7.json').read_text())
    rows = {}
    for key, config in cases.items():
        r = backtests.replay_v7(dict(key=flow.KEY, config=config, stress=False))
        assert r['model'] == frozen['model']
        trades = r['trades']
        if key == 'all':
            assert path_hash(trades) == frozen['full']['base']['pathSha256']
        if key == 'longOnly':
            assert all(t['side'] == 1 for t in trades)
        elif key.startswith('omit_'):
            assert all(t['symbol'] != key[5:] for t in trades)
        rows[key] = dict(
            config=r['config'],
            stats=r['stats'],
            rate14=r['weekly']['rate'],
            pathSha256=path_hash(trades),
            targets=r['targets'],
        )
        s = r['stats']
        print(
            key,
            s['trades'],
            f"{s['cagr']:.2%}",
            f"{s['mdd']:.2%}",
            f"{s['sharpe']:.2f}",
            f"{r['weekly']['rate']:.2%}",
            s['pauses'],
            s['probes'],
            flush=True,
        )
    return dict(model=flow.FUSION, data=flow.SNAPSHOT, selection=False, scenarios=rows)


if __name__ == '__main__':
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(check(), indent=2, allow_nan=False, ensure_ascii=False) + '\n'
    )
