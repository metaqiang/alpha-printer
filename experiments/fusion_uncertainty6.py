"""Paired Sharpe uncertainty for the fixed unconfirmed rule versus 0.90% V6.

TZ=UTC0 /opt/anaconda3/bin/python -B -m experiments.fusion_uncertainty6
This is an audit of a selected candidate. No fitting or selection takes place.
"""

from dataclasses import asdict
from hashlib import sha256
import json
from math import isclose
from pathlib import Path

import numpy as np

from backtests import _cagr, _coverage
from engine import WARM, metrics
from experiments import target_audit6 as audit
from experiments.recovery6 import path_hash
from experiments.transfer6 import Fusion
from experiments.uncertainty6 import BLOCK, SAMPLES, SEED, SYMBOLS, paired, six_equities
from opening_flow import FlowSettings, OpeningFlow, SNAPSHOT
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent
MODE = 'unconfirmed'


def independently_discount(tape, d, idea):
    """Recompute the conditional sizing override without either signal helper."""
    if idea is None:
        return None
    volume, s, sign, px, scale = idea
    days = tape.days[d - WARM : d]
    prior = [tape.data[s][day] for day in days]
    bars = tape.data[s][tape.days[d]][:6]
    _, opening, high, low, first_close, first_volume = bars[0]
    assert len(prior) == WARM == 20 and sign * (px - opening) > 0
    first_range_broken = px > high if sign > 0 else px < low
    first_active = first_volume * WARM > sum(day[0][5] for day in prior)
    if first_range_broken and first_active and sign * (first_close - opening) > 0:
        return idea
    width = sum(abs(day[5][4] / day[0][1] - 1) for day in prior[-14:]) / 14
    prev_close = prior[-1][-1][4]
    anchor = max(opening, prev_close) if sign > 0 else min(opening, prev_close)
    band = anchor * (1 + sign * width)
    factor = max(0.5, min(1.0, (band - opening) / (px - opening)))
    return volume, s, sign, px, scale * factor


def audited_path(tape, ideas, a, b, label, scenario, slip, fusion, frozen):
    cfg = FlowSettings(
        symbols=SYMBOLS, short=True, risk=0.90, capital=50000, slip=slip, delay=1, commission=0, borrow=5
    )
    assert audit.COSTS[scenario] == (slip, cfg.delay, cfg.commission)
    engine = Fusion(tape, cfg, a, b, MODE) if fusion else OpeningFlow(tape, cfg, a, b)
    engine.quotes = False
    engine.run()
    actual = metrics(engine)
    independent = audit.evaluate(tape, ideas, a, b, label, audit.PROPOSAL, scenario, True)
    if independent['haltedAt'] is not None or engine.pauses or engine.probes:
        raise ValueError('The independent replay cannot verify a post-halt account')
    assert [d['day'] for d in engine.daily] == tape.days[a:b]
    assert path_hash(engine.trades) == independent['pathSha256']
    for k in ('total', 'pnl', 'mdd', 'sharpe', 'fees', 'impact', 'trades'):
        assert isclose(actual[k], independent[k], rel_tol=0, abs_tol=1e-8), (label, scenario, k)
    if not fusion:
        assert independent['pathSha256'] == frozen['pathSha256']
    x = np.array([r['ret'] for r in engine.daily], dtype=float)
    assert isclose(float(np.prod(1 + x) - 1), independent['total'], abs_tol=1e-10)
    span = (actual['start'], actual['end'])
    summary = dict(
        net=actual['total'],
        cagr=_cagr(actual['total'], *span, _coverage(tape, *span)),
        mdd=actual['mdd'],
        sharpe=actual['sharpe'],
        rate14=weekly_stats(engine.daily)['rate'],
        trades=actual['trades'],
        pauses=engine.pauses,
        pathSha256=independent['pathSha256'],
    )
    return x, summary


def study():
    chosen = (HERE / 'transfer6.json').read_bytes()
    ref = json.loads(chosen)
    assert ref['selected'] == MODE and ref['trainingEnd'] == '2025-09-30'
    original = (HERE / 'target_audit6.json').read_bytes()
    v6 = json.loads(original)
    assert v6['data'] == SNAPSHOT and tuple(v6['symbols']) == SYMBOLS
    assert v6['limits'] == asdict(audit.PROPOSAL)
    tape = six_equities()
    split, cut = tape.days.index('2023-09-28'), tape.days.index('2025-10-01')
    assert tape.days[cut - 1] == ref['trainingEnd']
    base = {d: audit.pick(tape, d, True) for d in range(WARM, len(tape.days))}
    candidate = {d: independently_discount(tape, d, idea) for d, idea in base.items()}
    periods = {}
    for label, a, b in [
        ('development', WARM, split),
        ('validation', split, cut),
        ('confirmation', cut, len(tape.days)),
        ('full', WARM, len(tape.days)),
    ]:
        rows = periods[label] = dict(start=tape.days[a], end=tape.days[b - 1], days=b - a)
        for cost, slip in [('base', 3), ('double', 6)]:
            args = tape, base, a, b, label, cost, slip, False, v6['both'][label][cost]
            x, left = audited_path(*args)
            y, right = audited_path(tape, candidate, a, b, label, cost, slip, True, None)
            if label in ('development', 'validation'):
                key = label + str(slip)
                for actual, recorded in [(left, ref['baseline'][key]), (right, ref['variants'][MODE][key])]:
                    for k, value in recorded.items():
                        assert isclose(actual[k], value, rel_tol=0, abs_tol=1e-8), (key, k)
            stats = paired(x, y)
            assert isclose(stats['v5'], left['sharpe'], abs_tol=1e-9)
            assert isclose(stats['v6'], right['sharpe'], abs_tol=1e-9)
            lo, hi = stats['ci95']
            rows[cost] = dict(
                v6=left,
                fusion=right,
                delta=stats['delta'],
                ci95=stats['ci95'],
                includesZero=lo <= 0 <= hi,
            )
            print(
                label,
                cost,
                round(right['sharpe'], 4),
                round(right['cagr'], 4),
                round(right['mdd'], 4),
                round(stats['delta'], 4),
                [round(v, 4) for v in stats['ci95']],
                flush=True,
            )
    return dict(
        selected=MODE,
        transferSha256=sha256(chosen).hexdigest(),
        targetAuditSha256=sha256(original).hexdigest(),
        data=SNAPSHOT,
        symbols=SYMBOLS,
        limits=v6['limits'],
        short=True,
        slipBpPerSide=dict(base=3, double=6),
        seed=SEED,
        rng='NumPy PCG64',
        samples=SAMPLES,
        blockSessions=BLOCK,
        selectionAdjusted=False,
        liveApproved=False,
        method='差值为 Fusion 年化夏普减去风险预算 0.90% 的 V6 年化夏普。区段独立起账，全期连续计账。同一交易日净收益配对，含空仓日，样本标准差年化，按零无风险利率计算。20 交易日循环分块有放回重抽 10000 次并截到原长度。取差值第 2.5 和 97.5 百分位。',
        verification='独立重算首根五分钟方向、量比及突破，按缺口修正的历史边界计算减仓比例。复核两套规则的逐笔交易哈希和汇总。两者所有区段均未触发暂停。',
        scope='仅诊断已实现收益路径。重抽时不重新估计信号、下单或触发熔断。未修正反复筛选或重复使用历史数据的偏差，区间包含零时无法确认改善。各区段及滑点情形相互重叠。',
        periods=periods,
    )


if __name__ == '__main__':
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(study(), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
