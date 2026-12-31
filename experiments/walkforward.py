"""Exploratory quarterly walk-forward comparison with a continuous simulated account.

TZ=UTC0 python3 -m experiments.walkforward
"""

import argparse
from dataclasses import dataclass, field
from hashlib import sha256
import json
import multiprocessing as mp
import os
from pathlib import Path
from types import SimpleNamespace

from engine import WARM, Settings, metrics
from experiments.fortnight import batch, digest, frequency, select, score, tier
from research import panel
from strategies import MODELS, make_engine, weekly_stats, weekly_windows

OUT = Path(__file__).with_suffix('.json')
TRAIN = 498
CAPITAL = 50000
KEY = 'recent'
POLICY = [
    '每个自然季度开始前仅用此前 498 个完整交易日训练。四股共同交易日，另有 20 日预热。按季执行，期间不更换模型。',
    '主组从 13 个模型的仅做多及允许做空版本中选一组。对照组只在 13 个仅做多版本中选择。',
    '复用 14 日训练评分及分档，基准至少 30 笔、盈利、回撤低于 6% 且未熔断。双倍滑点也达标者优先。全部不合格则整季空仓。完全平局优先仅做多。',
    '按 14 日盈利占比、年化夏普、回撤保护分别占 55%、25%、20% 排名。前两项基准与双倍滑点按 2 比 1 加权，回撤取最差值。',
    '训练独立起算，执行账户从 5 万美元连续计账。净值、峰值、回撤与组合熔断跨季度延续。空仓期间零收益，计入全部完整窗口。',
    '额外延迟 5 分钟入场，基准单边 3 bp、压力单边 6 bp，另估行业费，固定佣金为零。假设有券，做空按年费 5% 计一天。',
    '研究者已看过历史结果。此为事后探索，不能作为独立样本外证据或实盘依据。',
]


def quarter(day):
    return day[:4] + 'Q' + str((int(day[5:7]) - 1) // 3 + 1)


def periods(days):
    starts = [i for i in range(WARM + TRAIN, len(days)) if quarter(days[i]) != quarter(days[i - 1])]
    for start, end in zip(starts, starts[1:] + [len(days)]):
        yield start - TRAIN, start, end


def train(pool, left, start):
    stages = dict(validation=(left, start, 3, 0), validationStress=(left, start, 6, 0))
    results = []
    fields = ['trades', 'total', 'rate', 'mdd', 'sharpe', 'halted']
    for short in [False, True]:
        for model, raw in batch(pool, KEY, MODELS, short, stages):
            pair = {k: {f: m[f] for f in fields} for k, m in raw.items()}
            results.append(dict(model=model, short=short, tier=tier(pair), score=score(pair), **pair))
    return results


def choose(rows, allow_short=True):
    best = select([r for r in rows if allow_short or not r['short']])
    return best if tier(best) else None


def stats(daily, trades, initial, mdd, halted, fees, impact):
    state = SimpleNamespace(
        cfg=Settings(capital=initial),
        daily=daily,
        trades=trades,
        nav=daily[-1]['nav'],
        maxdd=mdd,
        halted=halted,
        fees=fees,
        slippage=impact,
        start=0,
        end=len(daily),
        tape=SimpleNamespace(days=[r['day'] for r in daily]),
    )
    main = metrics(state)
    if abs(main['pnl'] - sum(t['pnl'] for t in trades)) > 1e-5:
        raise ArithmeticError('交易损益与账户净值不符')
    sides = []
    for side in (1, -1):
        pnls = [t['pnl'] for t in trades if t['side'] == side]
        sides.append(dict(side=side, count=len(pnls), pnl=sum(pnls)))
    return dict(
        **main,
        openNav=initial,
        nav=state.nav,
        sides=sides,
        **weekly_stats(daily, window=14),
        month=weekly_stats(daily, window=30),
        nonoverlap=frequency(weekly_windows(daily, window=14)[::14])
    )


@dataclass
class Account:
    cash: float = CAPITAL
    peak: float = CAPITAL
    mdd: float = 0.0
    halted: bool = False
    fees: float = 0.0
    impact: float = 0.0
    daily: list = field(default_factory=list)
    trades: list = field(default_factory=list)
    quarterly: list = field(default_factory=list)

    def execute(self, t, left, start, end, picked):
        model = picked['model'] if picked else None
        short = bool(picked and picked['short'])
        cfg = Settings(capital=self.cash, short=short, delay=1, slip=3)
        # A frozen engine still marks each day and preserves prior drawdowns.
        e = make_engine(model or 'reclaim', t, cfg, start, end)
        if hasattr(e, 'quotes'):
            e.quotes = False
        if not picked:
            e.pause_entries()
        e.halted, e.peak, e.maxdd = self.halted, self.peak, self.mdd
        e.dd = 1 - self.cash / self.peak
        e.run()
        if not e.done or e.pending or e.position or (not picked and e.trades):
            raise ArithmeticError('季度未结清或空仓期存在成交')
        # Quarter-specific drawdown uses the true inherited high-water mark.
        period_dd = max([1 - self.cash / self.peak] + [point[2] for point in e.curve])
        actual = stats(e.daily, e.trades, self.cash, period_dd, e.halted, e.fees, e.slippage)
        self.quarterly.append(
            dict(
                quarter=quarter(t.days[start]),
                trainStart=t.days[left],
                trainEnd=t.days[start - 1],
                model=model,
                short=short,
                tier=picked['tier'] if picked else 0,
                score=picked['score'] if picked else None,
                startPeak=self.peak,
                endPeak=e.peak,
                priorHalt=self.halted,
                **actual
            )
        )
        self.daily.extend(e.daily)
        self.trades.extend(e.trades)
        self.fees += e.fees
        self.impact += e.slippage
        self.cash, self.peak, self.mdd, self.halted = e.cash, e.peak, e.maxdd, e.halted

    def report(self):
        summary = stats(self.daily, self.trades, CAPITAL, self.mdd, self.halted, self.fees, self.impact)
        summary.update(quarters=len(self.quarterly), idle=sum(q['model'] is None for q in self.quarterly))
        return dict(quarterly=self.quarterly, summary=summary)


def run(t, pool):
    mixed, long_only = Account(), Account()
    training = []
    for left, start, end in periods(t.days):
        candidates = train(pool, left, start)
        training.append(dict(quarter=quarter(t.days[start]), candidates=candidates))
        for account, allow in ((mixed, True), (long_only, False)):
            account.execute(t, left, start, end, choose(candidates, allow_short=allow))
        print(quarter(t.days[start]), mixed.cash, long_only.cash, flush=True)
    if not training:
        raise ValueError('没有满足训练期要求的季度')
    code = sha256(digest().encode() + Path(__file__).read_bytes()).hexdigest()
    return dict(
        key=KEY,
        window=14,
        trainDays=TRAIN,
        delay=1,
        code=code,
        fingerprint=t.fingerprint,
        policy=POLICY,
        symbols=t.symbols,
        liveApproved=False,
        **mixed.report(),
        longOnly=long_only.report(),
        training=training
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=min(6, os.cpu_count() or 1))
    parser.add_argument('--output', type=Path, default=OUT)
    args = parser.parse_args()
    t = panel(KEY)
    ctx = mp.get_context('fork' if 'fork' in mp.get_all_start_methods() else 'spawn')
    if args.workers > 1:
        with ctx.Pool(args.workers) as pool:
            result = run(t, pool)
    else:
        result = run(t, None)
    temp = args.output.with_suffix('.json.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
    temp.replace(args.output)
