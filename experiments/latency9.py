"""Replay frozen 10:00 orders on observed 1m bars under whole-minute delays.

python -B -m experiments.latency9 --source /path/to/1m --plans /path/to/plans.json --output /tmp/latency.json

Input includes all signals (also rejected limits), ordered trading days including
idle days, and the strategy's target, risk, delay, slip and commission assumptions.
No broker connection. Minute candles cannot identify second-level execution.
"""

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from math import floor, isfinite, sqrt
from pathlib import Path
from random import Random
from statistics import mean, stdev, median, quantiles

from backtests import _cagr
from experiments.minute_audit8 import FLAT, OPEN, Ledger, fee, hit, source_days
from opening_flow import FlowSettings


SEED = 20261230
NETWORK = {0: 90, 1: 5, 2: 2, 5: 1, None: 2}
OUTAGE = {0: 98, None: 2}
DEFAULT_STEPS = [[0.08, 0.5]]


def _clock(index):
    hour, minute = divmod(OPEN + index, 60)
    return f'{hour:02}:{minute:02}'


def _validate(plans):
    days = plans['days']
    if not days or days != sorted(set(days)):
        raise ValueError('Expected unique ordered trading dates')
    start, end = plans.get('start', days[0]), plans.get('end', days[-1])
    if not start <= days[0] <= days[-1] <= end or any(
        date.fromisoformat(d).isoformat() != d for d in [start, end, *days]
    ):
        raise ValueError('Expected inclusive ISO calendar bounds')
    if plans.get('pauses') or not 0 < plans['target'] < 1:
        raise ValueError('Requires a valid target and an unpaused schedule of all orders')
    cfg = FlowSettings(
        capital=plans.get('capital', 50000),
        slip=plans['slip'],
        commission=plans['commission'],
        borrow=plans.get('borrow', 5),
        risk=plans['risk'],
        delay=plans['delay'],
        short=True,
    )
    if cfg.risk <= 0.25:
        raise ValueError('Requires the expanded 8% / 11% risk controls')
    last_threshold, last_factor = 0.0, 1.0
    for threshold, factor in plans.get('steps', DEFAULT_STEPS):
        if not last_threshold < threshold < 0.11 or not 0 < factor <= last_factor:
            raise ValueError('Expected increasing drawdowns and non-increasing scales')
        last_threshold, last_factor = threshold, factor
    valid_days = set(days)
    previous = ''
    for p in plans['signals']:
        d = p['signal'][:10]
        if (
            d <= previous
            or d not in valid_days
            or p['signal'] != d + ' 10:00'
            or p['side'] not in (1, -1)
            or p.get('probeScale') is not None
            or not 0 < p['fraction'] < 1
            or any(not isfinite(p[k]) or p[k] <= 0 for k in ('riskFactor', 'reference', 'limit'))
        ):
            raise ValueError('Expected at most one non-trial 10:00 order per session')
        previous = d
    return cfg, start, end


def _quantity(p, cfg, ledger, steps):
    # Use the signal price, before seeing the delayed quote. Never reuse recorded shares.
    dd = 1 - ledger.cash / ledger.peak
    scale = next((factor for threshold, factor in reversed(steps) if dd + 1e-12 >= threshold), 1.0)
    budget = ledger.cash * cfg.risk / 100 * scale * p['riskFactor']
    worst = p['reference'] * 1.005
    borrow = cfg.borrow / 36000 if p['side'] < 0 else 0.0
    unit = worst * (p['fraction'] + 2 * cfg.slip / 10000 + 0.00003 + borrow) + 0.000195
    qty = floor(min((budget - 2 * cfg.commission - 0.02) / unit, ledger.cash * 0.65 * scale / worst))
    return qty, scale


def simulate(plans, sessions, extra=0, close_delay=0, seed=SEED, outage_only=False):
    """extra=None draws a reproducible network path, independently per order."""
    cfg, start, end = _validate(plans)
    if extra not in NETWORK or close_delay not in (0, 1) or (outage_only and extra is not None):
        raise ValueError('Invalid delay scenario')
    rng = Random(seed)
    network = OUTAGE if outage_only else NETWORK
    steps = plans.get('steps', DEFAULT_STEPS)
    ledger = Ledger(cfg.capital)
    pnl, delays, reasons = {}, Counter(), Counter()
    counts = dict(filled=0, reduced=0, limitRejected=0, interrupted=0, noQuote=0, tooSmall=0, ties=0)
    gaps = Counter()
    result = dict(extraMinutes=extra, closeDelayMinutes=close_delay, complete=False)
    if extra is None:
        result['networkModel'] = 'outage' if outage_only else 'mixed'
    flat = FLAT + close_delay
    slip = cfg.slip / 10000
    costs = 0.0
    for p in plans['signals']:
        d, symbol, side = p['signal'][:10], p['symbol'], p['side']
        qty, scale = _quantity(p, cfg, ledger, steps)
        if qty < 1:
            counts['tooSmall'] += 1
            continue
        delay = extra if extra is not None else rng.choices(list(network), weights=list(network.values()))[0]
        if delay is None:
            counts['interrupted'] += 1
            continue
        delays[str(delay)] += 1
        first = 30 + cfg.delay * 5 + delay
        rows = sessions[d, symbol]
        if rows[first] is None:
            counts['noQuote'] += 1
            continue
        entry = rows[first][0] * (1 + side * slip)
        if side * (entry - p['limit']) > 0:
            counts['limitRejected'] += 1
            continue
        counts['filled'] += 1
        counts['reduced'] += scale < 1
        stop = entry * (1 - side * p['fraction'])
        target = entry * (1 + side * plans['target'])
        opening = ledger.cash
        initial = fee(entry, qty, side < 0, cfg.commission)
        if side < 0:
            initial += entry * qty * cfg.borrow / 36000
        cash = opening - (side * entry * qty + initial)
        daily_brake = False
        for i in range(first, flat + 1):
            bar = rows[i]
            if bar is None:
                if i == flat or daily_brake:
                    return dict(result, **counts, missingExit=f'{d} {symbol} {_clock(i)}')
                gaps[d + ' ' + symbol] += 1
                continue
            if daily_brake or i == flat:
                outcome = bar[0], '风险熔断' if daily_brake else '尾盘清仓', False
            else:
                outcome = hit(side, stop, target, bar)
            if outcome:
                quote, reason, tie = outcome
                price = quote * (1 - side * slip)
                closing = fee(price, qty, side > 0, cfg.commission)
                costs += initial + closing
                ledger.cash = cash + (side * price * qty - closing)
                pnl[d] = ledger.cash / opening - 1
                counts['ties'] += tie
                reasons[reason] += 1
                nav = ledger.cash
            else:
                nav = cash + side * qty * bar[3]
                daily_brake = nav <= opening * (1 - 0.0125)
            ledger.mark(nav)
            if ledger.mdd + 1e-12 >= 0.11:
                # Frozen signals cannot identify valid recovery candidates or later cooldowns.
                return dict(result, **counts, pausedAt=f'{d} {symbol} {_clock(i)}', mdd=ledger.mdd)
            if outcome:
                break
    assert len(pnl) == counts['filled']
    daily = [pnl.get(d, 0.0) for d in plans['days']]
    vol = stdev(daily) if len(daily) > 1 else 0
    summary = ledger.summary()
    result.update(
        **counts,
        **summary,
        complete=True,
        fees=costs,
        observedExitReasons=dict(reasons),
        missingHeldMinutes=sum(gaps.values()),
        gaps=dict(gaps),
        delays=dict(delays),
        sharpe=mean(daily) / vol * sqrt(252) if vol else None,
        cagr=_cagr(summary['total'], start, end, dict(excluded=[], unverified=[])),
    )
    return result


def repeat(plans, sessions, paths):
    """Fixed market path. Vary order delivery only, without resampling prices."""
    outcomes = [simulate(plans, sessions, extra=None, seed=SEED + i) for i in range(paths)]
    result = dict(paths=paths, firstSeed=SEED, complete=sum(x['complete'] for x in outcomes))
    if paths < 2 or result['complete'] != paths:
        return result
    for k in ('cagr', 'mdd', 'filled', 'interrupted'):
        v = [x[k] for x in outcomes]
        if None not in v:
            q = quantiles(v, n=20, method='inclusive')
            result[k] = dict(p05=q[0], median=median(v), p95=q[-1])
    return result


def study(source, plans, paths=0):
    cfg, start, end = _validate(plans)
    orders = [dict(p, opened=p['signal']) for p in plans['signals']]
    sessions, hashes = source_days(source, orders)
    scenarios = [(0, 0), (1, 0), (2, 0), (5, 0), (None, 0), (0, 1)]
    return dict(
        source=hashes,
        start=start,
        end=end,
        days=len(plans['days']),
        orders=len(orders),
        capital=cfg.capital,
        slipBp=cfg.slip,
        commission=cfg.commission,
        borrowPct=cfg.borrow,
        riskPct=cfg.risk,
        target=plans['target'],
        plannedEntryET=_clock(30 + cfg.delay * 5),
        steps=plans.get('steps', DEFAULT_STEPS),
        repeatedMixed=repeat(plans, sessions, paths),
        network=dict(
            seed=SEED,
            extraMinutePct={
                key: {str(k) if k is not None else 'interrupted': v for k, v in model.items()}
                for key, model in [('mixed', NETWORK), ('outage', OUTAGE)]
            },
        ),
        assumptions=[
            '冻结 10:00 的全部入场计划，按各自净值重算整数股数，首次报价加滑点后超限或缺失即放弃。',
            '延迟以原计划为起点。extraMinutes 为空时，按固定随机种子逐单独立抽样，断网则错过入场。概率为情景假设，非网络实测。',
            '保护单随成交生效，跳空止损用开盘价，同一分钟内双触发先止损。定时退出以纽约时间 15:50 或延迟至 15:51 的开盘价计。',
            '仅用有记录的分钟盯市。持有中缺少分钟时不补价，继续观察下一根，无法排除期间触及保护价。缺少强制平仓报价则中止。',
            '逐分钟收盘更新回撤。新单按日初回撤达到的最高档系数缩减预算和名义金额上限，各档不累乘。日亏 1.25% 下一分钟开盘退出。达到 11% 即中止，固定计划无法重建恢复试单，不外推收益。',
            '一分钟数据不能推断秒级延迟、排队或部分成交。年化按输入日历区间，夏普包含空仓日。',
        ],
        results=[simulate(plans, sessions, extra, close) for extra, close in scenarios]
        + [simulate(plans, sessions, extra=None, outage_only=True)],
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('source', 'plans', 'output'):
        parser.add_argument('--' + arg, type=Path, required=True)
    parser.add_argument('--paths', type=int, default=100)
    args = parser.parse_args()
    raw = args.plans.read_bytes()
    report = study(args.source, json.loads(raw), args.paths)
    report['plansSha256'] = sha256(raw).hexdigest()
    args.output.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
