"""Fixed 0.90% target vs fixed 0.20% V5 and adaptive 0.20% V6.

TZ=UTC0 python3 -B -m experiments.target_uncertainty6
Requires NumPy and the original snapshot. Diagnostic only, no selection.
"""

from dataclasses import asdict
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from unittest.mock import patch

import numpy as np

from engine import WARM
from experiments import target_audit6 as audit
from experiments.uncertainty6 import BLOCK, SAMPLES, SEED, SYMBOLS, paired, paths, six_equities
from opening_flow import SNAPSHOT

HERE = Path(__file__).resolve().parent


def target_path(tape, ideas, a, b, period, cost, reference):
    """Observe the net daily path already consumed by the independent audit.

    The temporary observer wraps only the offline audit's metric alias.
    No engine method, runtime method, signal, position or return is modified.
    """
    daily = []
    original = audit.weekly_stats

    def capture(rows, *args, **kwargs):
        if not daily:
            daily.extend((r['day'], r['ret']) for r in rows)
        return original(rows, *args, **kwargs)

    with patch.object(audit, 'weekly_stats', capture):
        result = audit.evaluate(tape, ideas, a, b, period, audit.PROPOSAL, cost, True)
    if result['haltedAt'] is not None or result['mdd'] >= audit.PROPOSAL.stopAt:
        raise ValueError('The no-resumption audit cannot represent a post-halt return path')
    if result['pathSha256'] != reference['pathSha256']:
        raise ValueError('Trade path differs from the frozen audit')
    assert [d for d, _ in daily] == tape.days[a:b]
    returns = np.array([ret for _, ret in daily], dtype=float)
    assert isclose(float(np.prod(1 + returns) - 1), reference['total'], abs_tol=1e-10)
    return returns


def study():
    data = (HERE / 'target_audit6.json').read_bytes()
    target = json.loads(data)
    lock_hash = sha256((HERE / 'locked6.json').read_bytes()).hexdigest()
    assert target['limits'] == asdict(audit.PROPOSAL)
    assert (
        target['locked'] == lock_hash and target['data'] == SNAPSHOT and tuple(target['symbols']) == SYMBOLS
    )
    refs = {k: json.loads((HERE / f'validated{k}.json').read_text()) for k in (5, 6)}
    assert all(r['data'] == SNAPSHOT for r in refs.values())
    tape = six_equities()
    split = tape.days.index('2023-09-28')
    cut = tape.days.index('2025-10-01')
    ideas = {d: audit.pick(tape, d, True) for d in range(WARM, len(tape.days))}
    periods = {}
    for label, a, b in [
        ('development', WARM, split),
        ('validation', split, cut),
        ('confirmation', cut, len(tape.days)),
        ('full', WARM, len(tape.days)),
    ]:
        part = periods[label] = dict(start=tape.days[a], end=tape.days[b - 1], days=b - a)
        for name, slip in [('base', 3), ('double', 6)]:
            assert audit.COSTS[name] == (slip, 1, 0)
            fixed = target['both'][label][name]
            t = target_path(tape, ideas, a, b, label, name, fixed)
            comparison = part[name] = dict(targetSharpe=fixed['sharpe'], halted=False)
            for version, x in zip((5, 6), paths(tape, a, b, slip), strict=True):
                stats = paired(x, t)
                assert isclose(stats['v5'], refs[version][label][name]['sharpe'], abs_tol=1e-9)
                assert isclose(stats['v6'], fixed['sharpe'], abs_tol=1e-9)
                comparison[f'vsV{version}'] = dict(
                    referenceSharpe=stats['v5'], delta=stats['delta'], ci95=stats['ci95']
                )
            print(label, name, comparison, flush=True)
    return dict(
        targetAudit=sha256(data).hexdigest(),
        locked=lock_hash,
        data=SNAPSHOT,
        symbols=SYMBOLS,
        targetLimits=target['limits'],
        short=True,
        slipBpPerSide=dict(base=3, double=6),
        seed=SEED,
        rng='NumPy PCG64',
        samples=SAMPLES,
        blockSessions=BLOCK,
        method='目标版年化夏普减去固定风险 V5 或量能波动调整 V6 的年化夏普。每组按相同日期配对交易日净收益，含空仓日。20 日循环分块有放回抽样，截至原样本长度。差值的第 2.5、97.5 百分位构成 95% 区间。',
        scope='各区段独立起账，全期连续运行。均未触发 11% 回撤熔断，恢复规则不影响这些观测。重抽已实现日收益，未重新执行仓位和熔断规则。区间仅用于诊断，未校正重复筛选偏差。跨零时无法确认改善。',
        selectionAdjusted=False,
        liveApproved=False,
        periods=periods,
    )


if __name__ == '__main__':
    summary = study()
    (HERE / 'target_uncertainty6.json').write_text(
        json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    )
