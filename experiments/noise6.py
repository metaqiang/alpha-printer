"""Boundaries around the opening auction, on a sealed historical prefix only.

TZ=UTC0 /opt/anaconda3/bin/python -B -m experiments.noise6
"""

from collections import Counter
from functools import lru_cache
import json
from math import isclose
from pathlib import Path

from backtests import _cagr, _coverage, annual_performance
from engine import BARS, ROOT, WARM, metrics
from experiments.risk6 import read_prefix, SYMBOLS
from opening_flow import FlowSettings, OpeningFlow, DEFAULT, STOP, TARGET, risk_factor
from strategies import weekly_stats

SOURCE = dict(
    title='Beat the Market: An Effective Intraday Momentum Strategy for S&P500 ETF (SPY)',
    pdf='https://concretumgroup.com/wp-content/uploads/2026/02/Beat-the-Market.pdf',
    research='https://www.sfi.ch/en/publications/n-24-97-beat-the-market-an-effective-intraday-momentum-strategy-for-s-p500-etf-spy',
    pages=[6, 7, 8, 9, 13],
)
RULES = {
    'control': '原开盘量能趋势。按过去 20 日量比及开盘已实现波动调节风险。',
    'breakout': '仅在穿越缺口修正后噪声边界的候选股中取开盘量比最高者。保留固定止盈止损。',
    'trailing': '在突破过滤上叠加每半小时的边界和 VWAP 双线保护。任一失守即下一根开盘离场。',
    'participation': '保留原候选。量比不足 2 倍时，按缺口修正后的突破进度缩放原预算至 50% 至 100%。量比达到 2 倍免减。',
    'extension': '保留原候选。突破时以边界距离与已走距离之比缩减原预算，最低保留 50%，避免追逐过度延伸的行情。',
}


@lru_cache(maxsize=65536)
def prior(tape, symbol, d, i):
    """Use only earlier completed sessions for the same elapsed session time."""
    dates = tape.days[d - 14 : d]
    assert len(dates) == 14 and dates[-1] < tape.days[d]
    rows = tape.data[symbol]
    distance = sum(abs(rows[day][i][4] / rows[day][0][1] - 1) for day in dates) / 14
    return rows[dates[-1]][-1][4], distance


class NoiseFlow(OpeningFlow):
    quotes = False

    def __init__(self, tape, config, start, end, mode):
        super().__init__(tape, config, start, end)
        self.mode = mode
        self.progress = {}

    def progress_at(self, symbol, i):
        """Signed move in the opening direction relative to the relevant band."""
        d = self.start + self.index // BARS
        bars = self.history[symbol]
        assert len(bars) == i + 1 and self.day == self.tape.days[d]
        prev, width = prior(self.tape, symbol, d, i)
        op, last = bars[0][1], bars[-1][4]
        sign = 1 if last > op else -1
        anchor = max(op, prev) if sign > 0 else min(op, prev)
        band = anchor * (1 + sign * width)
        distance = sign * (band - op)
        assert distance > 0
        return sign * (last - op) / distance

    def sizing(self, bars, rv):
        scale, volatility = risk_factor(bars, rv)
        # The parent adds the one selected ticker to seen immediately before sizing.
        assert len(self.seen) == 1
        chosen = next(iter(self.seen))
        assert bars is self.history[chosen]
        fraction = self.progress.get(chosen, 1.0)
        if self.mode == 'participation' and rv < 2:
            scale *= min(1.0, max(0.5, fraction))
        if self.mode == 'extension' and fraction > 1:
            scale *= max(0.5, 1 / fraction)
        return scale, volatility

    def _scan(self, i, refs):
        if i == 5:
            original = self.universe
            if self.mode != 'control':
                self.progress = {s: self.progress_at(s, i) for s in original}
            if self.mode in ('breakout', 'trailing'):
                self.universe = {s for s in original if self.progress[s] > 1}
            try:
                super()._scan(i, refs)
            finally:
                self.universe = original
        elif self.mode == 'trailing' and self.position and not self.exit_next and i % 6 == 5 and i < 76:
            # Observe the finished bar, then queue an exit. No same-bar fills.
            s, sign = self.position['symbol'], self.position['side']
            bars = self.history[s]
            op, last = bars[0][1], bars[-1][4]
            weighted = sum(b[4] * b[5] for b in bars) / sum(b[5] for b in bars)
            outside = sign * (last - op) > 0 and self.progress_at(s, i) > 1
            if not outside or sign * (last - weighted) <= 0:
                self.exit_next = '边界或均价失守'


def run(tape, a, b, mode, slip):
    config = FlowSettings(
        capital=50000, symbols=SYMBOLS, risk=0.90, short=True, slip=slip, delay=1, commission=0, borrow=5
    )
    e = NoiseFlow(tape, config, a, b, mode)
    assert (e.cap, e.brake, e.trigger, e.day_limit) == (0.65, 0.08, 0.11, 0.0125)
    e.run()
    stats = metrics(e)
    start, end = stats['start'], stats['end']
    assert len(e.daily) == b - a and len(e.curve) == BARS * (b - a)
    assert len({t['opened'][:10] for t in e.trades}) == len(e.trades)
    nav = {day['day']: day['nav'] / (1 + day['ret']) for day in e.daily}
    for t in e.trades:
        assert t['opened'][11:] == '10:05' and t['signal'][11:] == '10:00'
        assert t['exited'][:10] == t['opened'][:10]
        opening = nav[t['opened'][:10]]
        assert t['riskBudget'] <= opening * 0.009 + 1e-7
        assert t['qty'] * t['entry'] <= opening * 0.65 + 1e-7
        if t['reason'] == '边界或均价失守':
            assert t['exited'][14:] in ('00', '30')
    assert isclose(sum(t['pnl'] for t in e.trades), stats['pnl'], abs_tol=1e-6)
    annual = _cagr(stats['total'], start, end, _coverage(tape, start, end))
    assert annual is not None
    windows = weekly_stats(e.daily)
    return dict(
        start=start,
        end=end,
        days=stats['days'],
        net=stats['total'],
        pnl=stats['pnl'],
        cagr=annual,
        mdd=stats['mdd'],
        sharpe=stats['sharpe'],
        trades=stats['trades'],
        shortTrades=sum(t['side'] < 0 for t in e.trades),
        rate14=windows['rate'],
        windows14=windows['count'],
        pauses=e.pauses,
        probes=e.probes,
        halted=e.halted,
        fees=e.fees,
        impact=e.slippage,
        rejections=len(e.rejections),
        exits=dict(Counter(t['reason'] for t in e.trades)),
        years=annual_performance(e),
    )


def study():
    tape = read_prefix(ROOT / 'data' / 'market')
    assert SYMBOLS == DEFAULT == tape.symbols and (WARM, BARS, STOP, TARGET) == (20, 78, 0.015, 0.025)
    report = dict(
        source=SOURCE,
        symbols=SYMBOLS,
        rules=RULES,
        cutoff=tape.days[-1],
        liveApproved=False,
        method='借鉴 SPY 论文边界，移植到六只股票。以此前 14 个完整交易日同一时刻相对开盘的平均绝对涨跌幅为宽度。上沿锚定今开与上一完整交易日收盘较高者，下沿锚定较低者。均价用已完成五分钟收盘价按成交量加权近似。美东时间 10:00 仅扫描一次，开盘量比至少 1.25 倍且均价同向。10:05 开盘计滑点后通过 0.5% 限价才成交。无反手或再入场。保留原组合保护与恢复逻辑。',
        config=dict(
            capital=50000,
            riskPct=0.90,
            cap=0.65,
            short=True,
            borrowPct=5,
            commission=0,
            slipsBp=[3, 6],
            delayMinutes=5,
            stop=STOP,
            target=TARGET,
            warmupDays=WARM,
        ),
        metrics='net 为净收益率，pnl 为净利润美元。各段各成本独立起算。CAGR 按周年法，日收益样本标准差年化夏普，回撤按五分钟收盘净值，14 日窗口含空仓。多项试验均披露。',
    )
    for label, a, b in [('development', WARM, WARM + 497), ('validation', WARM + 497, WARM + 995)]:
        segment = report[label] = {}
        for mode in RULES:
            results = segment[mode] = {}
            for key, slip in [('base', 3), ('double', 6)]:
                row = results[key] = run(tape, a, b, mode, slip)
                print(
                    label,
                    mode,
                    slip,
                    *[
                        round(row[k], 5)
                        for k in ('net', 'cagr', 'mdd', 'sharpe', 'trades', 'rate14', 'pauses')
                    ],
                    flush=True
                )
    return report


if __name__ == '__main__':
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(study(), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
