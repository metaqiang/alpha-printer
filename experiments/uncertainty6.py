"""Paired circular block bootstrap of the fixed V6 minus V5 Sharpe difference.

TZ=UTC0 python3 -B -m experiments.uncertainty6
Requires NumPy and the original six equity CSVs with the signed-off manifest.
This diagnostic never selects a candidate. It conditions on the fitted rule
and does not adjust for model selection or repeated use of these data.
"""

from hashlib import sha256
import json
from math import ceil, isclose, sqrt
from pathlib import Path

import numpy as np

from engine import Settings, WARM
from experiments.risk6 import BudgetExperiment, SYMBOLS
from marketdata import _analyze
import opening_flow as flow


SEED = 20261230
SAMPLES = 10_000
BLOCK = 20
MODE = 'volume_realized'
HERE = Path(__file__).resolve().parent


def six_equities():
    """The independent sizing engine scans every ticker on its tape."""
    manifest = (flow.DIRECTORY / 'manifest.json').read_bytes()
    if sha256(manifest).hexdigest() != flow.SNAPSHOT:
        raise ValueError('Original snapshot required')
    entries = json.loads(manifest)['symbols']
    data = {}
    for s in SYMBOLS:
        raw = (flow.DIRECTORY / (s + '.csv')).read_bytes()
        if sha256(raw).hexdigest() != entries[s]['sha256']:
            raise ValueError(f'Unexpected OHLCV for {s}')
        data[s], _ = _analyze(raw, s)
    tape = flow.OpeningPanel(data)
    assert tape.symbols == SYMBOLS and len(tape.days) == 1264 and not tape.excluded
    assert tape.days[WARM] == '2021-10-01' and tape.days[-1] == '2026-09-30'
    return tape


def paths(tape, start, end, slip):
    dates = tape.days[start:end]
    cfg = Settings(symbols=SYMBOLS, short=True, slip=slip, delay=1)
    series = []
    for mode in ('baseline', MODE):
        e = BudgetExperiment(tape, cfg, start, end)
        e.mode = mode
        e.run()
        assert e.done and not e.position and not e.pending
        assert [r['day'] for r in e.daily] == dates
        series.append(np.array([r['ret'] for r in e.daily], dtype=float))
        fills = [
            (t['symbol'], t['side'], t['opened'], t['entry'], t['exited'], t['exit']) for t in e.trades
        ]
        if mode == 'baseline':
            original = fills
        else:
            assert original == fills, 'Both paths must share the original opportunities'
    return series


def sharpe(series):
    sd = series.std(axis=-1, ddof=1)
    if np.any(sd <= 0):
        raise ValueError('Undefined Sharpe on a constant series')
    return series.mean(axis=-1) / sd * sqrt(252)


def paired(x, y):
    if x.ndim != 1 or x.shape != y.shape or len(x) < BLOCK:
        raise ValueError('Expected two aligned vectors of daily returns')
    n = len(x)
    # Restart the same random stream per period, so the two cost scenarios
    # for that period draw identical dates. Every block wraps modulo n.
    rng = np.random.Generator(np.random.PCG64(SEED))
    draws = np.empty(SAMPLES)
    for i in range(0, SAMPLES, 500):
        batch = min(500, SAMPLES - i)
        starts = rng.integers(0, n, (batch, ceil(n / BLOCK), 1))
        idx = ((starts + np.arange(BLOCK)) % n).reshape(batch, -1)[:, :n]
        draws[i : i + batch] = sharpe(y[idx]) - sharpe(x[idx])
    v5 = float(sharpe(x))
    v6 = float(sharpe(y))
    return dict(
        v5=v5, v6=v6, delta=v6 - v5, ci95=np.quantile(draws, [0.025, 0.975], method='linear').tolist()
    )


def study():
    lock_bytes = (HERE / 'locked6.json').read_bytes()
    lock = json.loads(lock_bytes)
    assert lock['selected'] == MODE and tuple(lock['symbols']) == SYMBOLS
    assert lock['end'] == '2025-09-30'
    original = json.loads((HERE / 'validated5.json').read_text())
    assert original['data'] == flow.SNAPSHOT
    tape = six_equities()
    split = tape.days.index('2023-09-28')
    holdout = tape.days.index('2025-10-01')
    assert tape.days[holdout - 1] == lock['end']
    sections = {}
    for period, a, b in [
        ('development', WARM, split),
        ('validation', split, holdout),
        ('confirmation', holdout, len(tape.days)),
        ('full', WARM, len(tape.days)),
    ]:
        entry = sections[period] = dict(start=tape.days[a], end=tape.days[b - 1], days=b - a)
        for name, slip in [('base', 3), ('double', 6)]:
            x, y = paths(tape, a, b, slip)
            stats = entry[name] = paired(x, y)
            assert isclose(stats['v5'], original[period][name]['sharpe'], abs_tol=1e-9)
            if period in ('development', 'validation'):
                key = period if slip == 3 else {'development': 'devStress', 'validation': 'stress'}[period]
                assert isclose(stats['v6'], lock['candidates'][MODE][key]['sharpe'], abs_tol=1e-9)
            print(period, name, stats, flush=True)
    return dict(
        selected=MODE,
        symbols=SYMBOLS,
        data=flow.SNAPSHOT,
        locked=sha256(lock_bytes).hexdigest(),
        seed=SEED,
        rng='NumPy PCG64',
        samples=SAMPLES,
        blockSessions=BLOCK,
        slipBpPerSide=dict(base=3, double=6),
        method='逐交易日按日期配对净收益，含空仓日。循环分块有放回抽取并截至原长度。夏普为日均收益除以样本标准差乘 √252，无风险收益按零计。差值为 V6 减 V5 的夏普点数，95% 区间取差值分布的 2.5% 与 97.5% 分位。',
        scope='每个区段独立起账，全期连续计账。只重抽已实现日收益，固定选股、策略和原始交易路径。区间仅作诊断，未校正策略筛选和重复使用历史数据的偏差，不能保证未来改善。',
        selectionAdjusted=False,
        liveApproved=False,
        periods=sections,
    )


if __name__ == '__main__':
    result = study()
    (HERE / 'uncertainty6.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
