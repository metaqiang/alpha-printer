"""Walk-forward strict screening, run with python3 -m experiments.screen.

Every assessment has its own historical training capital. The two forward
accounts are continuous and share only the list of eligible symbols.
"""
from collections import Counter
import json
from math import isclose, sqrt
from pathlib import Path
from statistics import mean, stdev

from engine import Engine, Settings, WARM, BARS, metrics
from research import panel


WINDOW, LOOKBACK = 20, 126
THRESHOLDS = dict(days=60, trades=30, multiplier=2.58, profit_factor=1.2,
                  max_drawdown=.04, training_cost_bp=6)


def decide(m, returns):
    """All complete days count, with zeros for days spent in cash."""
    avg = mean(returns) if returns else None
    se = stdev(returns)/sqrt(len(returns)) if len(returns)>1 else None
    lower = avg - THRESHOLDS['multiplier']*se if se is not None else None
    rejection = []
    if m['days'] < THRESHOLDS['days']:
        rejection.append('历史交易日不足 60')
    if m['trades'] < THRESHOLDS['trades']:
        rejection.append('成交不足 30 笔')
    if lower is None or lower <= 0:
        rejection.append('日收益均值减 2.58 倍标准误未高于零')
    if m['pf'] is None or m['pf'] < THRESHOLDS['profit_factor']:
        rejection.append('利润因子不足 1.2 或无法估计')
    if m['mdd'] >= THRESHOLDS['max_drawdown']:
        rejection.append('最大回撤达到 4%')
    return dict(eligible=not rejection, reasons=rejection, daily_mean=avg,
                standard_error=se, lower=lower, **m)


def screen_one(tape, symbol, start, stop):
    eng = Engine(tape, Settings(symbols=(symbol,), slip=THRESHOLDS['training_cost_bp']),
                 start=start, end=stop).run()
    assert eng.done and not eng.position and not eng.pending
    assert eng.daily[-1]['day'] < tape.days[stop]
    assert len(eng.daily) == stop-start
    return decide(metrics(eng), [row['ret'] for row in eng.daily])


def advance(eng, start, stop, allowed):
    assert eng.index == (start-eng.start)*BARS and not eng.position and not eng.pending
    initial, n = eng.nav, len(eng.trades)
    # Settings(symbols=()) means all symbols, so set the universe directly,
    # including the empty set. Keep the same Engine, peak, halt and equity.
    eng.universe = set(allowed)
    for _ in range((stop-start)*BARS):
        if not eng.step():
            raise RuntimeError('模拟进度中断')
    assert not eng.position and not eng.pending
    assert all(t['symbol'] in allowed for t in eng.trades[n:])
    if not allowed:
        assert initial == eng.nav and n == len(eng.trades)
    return dict(start_nav=initial, end_nav=eng.nav, trades=len(eng.trades)-n,
                total=eng.nav/initial-1, cumulative_mdd=eng.maxdd, halted=eng.halted)


def evaluate(key):
    t = panel(key)
    accounts = {str(bp):Engine(t, Settings(slip=bp)) for bp in (3,6)}
    windows, rejected = [], Counter()
    for start in range(t.split, len(t.days), WINDOW):
        stop = min(start+WINDOW, len(t.days))
        first = max(WARM, start-LOOKBACK)
        assert first >= WARM and t.days[start-1] < t.days[start]
        stats = {s:screen_one(t, s, first, start) for s in t.symbols}
        eligible = [s for s, row in stats.items() if row['eligible']]
        rejected.update(reason for row in stats.values() for reason in row['reasons'])
        windows.append(dict(warmup_start=t.days[first-WARM], history_start=t.days[first],
                            history_end=t.days[start-1], history_days=start-first,
                            start=t.days[start], end=t.days[stop-1], days=stop-start,
                            eligible=eligible, stats=stats,
                            realized={k:advance(e,start,stop,eligible) for k,e in accounts.items()}))
    for e in accounts.values():
        assert e.done and len(e.daily) == len(t.days)-t.split
        assert isclose(e.nav-e.cfg.capital, sum(x['pnl'] for x in e.trades), abs_tol=1e-7)
    return dict(fingerprint=t.fingerprint, symbols=t.symbols, excluded_dates=t.excluded,
                eligibility_checks=len(windows)*len(t.symbols),
                selections=sum(len(w['eligible']) for w in windows),
                empty_windows=sum(not w['eligible'] for w in windows),
                reasons=rejected, out_of_sample={k:metrics(e) for k,e in accounts.items()},
                windows=windows)


if __name__ == '__main__':
    report = dict(window=WINDOW, lookback=LOOKBACK, warmup=WARM, thresholds=THRESHOLDS,
                  method=[
        '每 20 个共同交易日重选一次，历史评估上限 126 日，量比预热另算 20 日。评估末日严格早于执行首日。',
        '逐股限制入场范围，保留全池广度。独立历史账户按单边 6 bp 计算。日收益包含空仓日，标准误为样本标准差除以交易日数平方根，不作独立性保证。',
        '无法估计利润因子时不准入。拒绝原因可重叠。空列表保持现金，现金利息为零。',
        '两个样本外账户分别使用单边 3 和 6 bp，独立连续记账，不分段重置。零交易时夏普和胜率无定义。',
        '固定样本与完整日筛选仍有偏差。近期样本仅验证流程，多次考察同一历史使本次结果无法作为全新盲测。'
    ])
    for dataset in ('archive','sample'):
        result = report[dataset] = evaluate(dataset)
        print(dataset, result['selections'], result['empty_windows'], result['out_of_sample'], flush=True)
    Path(__file__).with_suffix('.json').write_text(json.dumps(report,ensure_ascii=False,
                                                    indent=2,allow_nan=False)+'\n',encoding='utf-8')
