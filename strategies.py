"""Causal five-minute models used by both the live clock and the historical lab.

Only the original baseline needs the prior-day volume reference. Every new
signal is a function of the current session's completed prefix and current
portfolio state. Prices are adjusted research prices in archived experiments.
"""

from datetime import date, timedelta
from math import floor, prod
from statistics import median

from engine import Engine, Settings

MODELS = {
    'baseline': '原版区间突破',
    'volume15': '15 分钟放量突破',
    'openfade': '早盘超跌反弹',
    'bounce': '早盘回升确认',
    'relative': '逆市相对强度',
    'leader': '首小时动量',
    'pullback': '强势回踩',
    'reclaim': '均价线收复',
    'noon': '午间趋势延续',
    'closing': '尾盘相对强度',
    'trend15': '均价同向放量突破',
    'protected15': '回撤减仓放量突破',
    'blend15': '早盘突破与尾盘延续',
}
DETAILS = {
    'baseline': '原版对照。10:05 至 14:30 突破 09:35 至 10:00 区间，量比至少 1.2，同向广度至少 55%。动态止损，目标为止损距离 1.8 倍。',
    'volume15': '10:05 至 14:30，收盘突破此前 3 根高低区间，本根量至少为此前 6 根均量的 2.5 倍。全池超过半数股票近 15 分钟同向，以此替代 BTC 方向。',
    'openfade': '09:45 买入自 09:35 开盘以来跌幅最大且至少下跌 0.3% 的股票，10:45 起平仓。',
    'bounce': '10:00 买入自 09:35 开盘以来跌幅最大、仍跌至少 0.5% 且最后 5 分钟收涨的股票，12:00 起平仓。',
    'relative': '10:00，若全池至少半数股票自 09:35 开盘以来没有上涨，买入仍上涨且表现最强的股票。',
    'leader': '10:30，按 09:35 开盘至当前收盘的涨幅排序，买入涨幅最大且上涨的股票。',
    'pullback': '10:30，买入 09:35 至 10:15 涨幅至少 0.5%、随后 15 分钟回落且仍高于 09:35 开盘价的最强股票。',
    'reclaim': '10:05 至 12:00，买入先跌破、随后收复当日成交量加权收盘均价且仍高于 09:35 开盘价的最强股票。',
    'noon': '12:00，若全池超过半数股票自 09:35 开盘以来上涨，买入其中涨幅最大的股票。',
    'closing': '14:00，买入从 09:35 开盘到午间、从午间至当前均上涨的股票，按两段涨幅的较小值排名。',
}
DETAILS['trend15'] = DETAILS['volume15'] + ' 仅在收盘价位于日内成交量加权收盘均价的同向一侧时开仓。'
DETAILS['protected15'] = (
    DETAILS['volume15']
    + ' 回撤达 0.75% 后新仓风险减半，达 1.5% 后降至四分之一。收盘浮盈达 1.5% 时从下一根起将止损移至入场价，未扣成本。'
)
DETAILS['blend15'] = (
    '10:05 至 13:55 按 15 分钟放量突破。若此前未成交，14:00 按尾盘相对强度筛选。每日最多一笔。'
)
for _code in MODELS:
    if _code != 'baseline':
        DETAILS[_code] += ' 按成交价止损 1.5%、止盈 2.5%，最晚 15:50 平仓。开启模拟做空时允许反向规则。'


# Preserve the previous paper-only default, independent of a new report or its holdout.
DEFAULT = 'closing'
WINDOW = 14
_BREAKOUT = ('volume15', 'trend15', 'protected15', 'blend15')
STOP = 0.015
TARGET = 0.025
_WINDOWS = {
    'volume15': (6, 59),
    'trend15': (6, 59),
    'protected15': (6, 59),
    'blend15': (6, 53),
    'openfade': (2, 2),
    'bounce': (5, 5),
    'relative': (5, 5),
    'leader': (11, 11),
    'pullback': (11, 11),
    'reclaim': (6, 29),
    'noon': (29, 29),
    'closing': (53, 53),
}
_TIMED_EXIT = {'openfade': 14, 'bounce': 29}  # Signal close at 10:45 or 12:00.


def weekly_windows(daily, window=WINDOW):
    """Full overlapping calendar-day windows. Missing days earn zero."""
    if type(window) is not int or window <= 0:
        raise ValueError('窗口长度必须为正整数')
    if not daily:
        return []
    days = [date.fromisoformat(r['day']) for r in daily]
    if any(a >= b for a, b in zip(days, days[1:])):
        raise ValueError('日收益日期需严格递增')
    by_day = {d: r['ret'] for d, r in zip(days, daily)}
    series = [1 + by_day.get(days[0] + timedelta(days=n), 0) for n in range((days[-1] - days[0]).days + 1)]
    result = []
    for n in range(len(series) - window + 1):
        start = days[0] + timedelta(days=n)
        ret = prod(series[n : n + window]) - 1
        result.append(
            dict(
                start=start.isoformat(),
                end=(start + timedelta(days=window - 1)).isoformat(),
                ret=0.0 if abs(ret) < 1e-12 else ret,
            )
        )
    return result


def weekly_stats(daily, window=WINDOW):
    values = [x['ret'] for x in weekly_windows(daily, window)]
    count = len(values)
    positive = sum(v > 0 for v in values)
    flat = values.count(0.0)
    return dict(
        count=count,
        window=window,
        positive=positive,
        flat=flat,
        negative=count - positive - flat,
        rate=positive / count if count else None,
        median=median(values) if count else None,
        worst=min(values, default=None),
        best=max(values, default=None),
    )


def make_engine(model, tape, cfg=Settings(), start=None, end=None):
    if not isinstance(model, str) or model not in MODELS:
        raise ValueError('未知策略')
    if model == 'baseline':
        return Engine(tape, cfg, start, end)
    return Intraday(tape, cfg, start, end, model=model)


class Intraday(Engine):
    def __init__(self, *args, model, **kw):
        super().__init__(*args, **kw)
        self.model = model
        # Only historical batch comparisons disable display-only features.
        self.quotes = True

    def _features(self, b):
        px = b[-1][4]
        previous = b[-7:-1]
        mean = sum(x[5] for x in previous) / 6 if len(previous) == 6 else 0.0
        rv = b[-1][5] / mean if mean else None
        basis = (
            b[-4][4]
            if self.model in _BREAKOUT and len(b) >= 4 and not (self.model == 'blend15' and len(b) == 54)
            else b[1][1] if len(b) >= 2 else b[0][1]
        )
        r = px / basis - 1
        return dict(
            price=px,
            mid=basis,
            change=r,
            rv=rv,
            msg='观察中',
            direction=0,
            score=0.0,
            fraction=STOP,
            top=max((x[2] for x in previous[-3:]), default=px),
            base=min((x[3] for x in previous[-3:]), default=px),
        )

    def _rank(self, x, bars, side, breadth):
        """Return positive strength only after all conditions hold for this side."""
        model, px = self.model, x['price']
        change = side * x['change']
        if model == 'blend15' and len(bars) == 54:
            model = 'closing'
        if model in _BREAKOUT:
            boundary = x['top'] if side > 0 else x['base']
            if side * (px - boundary) <= 0:
                return 0.0
            if x['rv'] is None or x['rv'] < 2.5:
                x['msg'] = '量能不足'
                return 0.0
            if breadth <= 0.5:
                x['msg'] = '广度不足'
                return 0.0
            if model == 'trend15':
                volume = sum(b[5] for b in bars)
                if not volume or side * (px * volume - sum(b[4] * b[5] for b in bars)) <= 0:
                    x['msg'] = '日内均价反向'
                    return 0.0
            return side * (px / boundary - 1) * x['rv']
        if model == 'openfade':
            return -change if change <= -0.003 else 0.0
        if model == 'bounce':
            return -change if change <= -0.005 and side * (px - bars[-1][1]) > 0 else 0.0
        if change <= 0:
            return 0.0
        if model == 'relative':
            return change if breadth <= 0.5 else 0.0
        if model == 'leader':
            return change
        if model == 'pullback':
            early = side * (bars[8][4] / bars[1][1] - 1)
            return early if early >= 0.005 and side * (px - bars[8][4]) < 0 else 0.0
        if model == 'reclaim':
            vol = sum(v[5] for v in bars[:-1])
            if not vol:
                return 0.0
            vwap = sum(v[4] * v[5] for v in bars[:-1]) / vol
            return change if side * (bars[-2][4] - vwap) < 0 and side * (px - vwap) > 0 else 0.0
        if model == 'noon':
            return change if breadth > 0.5 else 0.0
        if model == 'closing':
            early = side * (bars[29][4] / bars[1][1] - 1)
            late = side * (px / bars[29][4] - 1)
            return max(0.0, min(early, late))
        raise ValueError('未知策略')

    def _scan(self, i, refs):
        lo, hi = _WINDOWS[self.model]
        limit = 3 if self.model in ('volume15', 'trend15', 'protected15') else 1
        if self.position:
            if i == _TIMED_EXIT.get(self.model):
                self.exit_next = self.exit_next or '定时退出'
            if self.model == 'protected15':
                p = self.position
                move = p['side'] * (p['mark'] / p['entry'] - 1)
                if move >= STOP:
                    # The current bar has already been processed by Engine.hit.
                    # The revised stop can therefore act on the next bar only.
                    p['stop'] = p['entry']
        blocked = self.halted or self.daily_halt or self.frozen
        if not self.quotes and (
            blocked or self.position or self.pending or self.taken >= limit or not lo <= i <= hi
        ):
            return
        state = self.last = {s: self._features(rows) for s, rows in self.history.items()}
        if self.position:
            state[self.position['symbol']]['msg'] = '持仓中'
        if blocked or self.position or self.pending or self.taken >= limit:
            if self.halted:
                self.note = '组合熔断'
            elif self.daily_halt:
                self.note = '日内熔断'
            elif self.frozen:
                self.note = '禁止新开仓'
            elif self.exit_next:
                self.note = '下根开盘平仓'
            elif self.position:
                self.note = '持仓监控 · 止盈止损有效'
            elif self.pending:
                self.note = '等待模拟成交'
            else:
                self.note = '已达当日笔数上限'
            return
        if not lo <= i <= hi:
            self.note = '等待策略时点' if i < lo else '不再新开仓'
            return
        choices = []
        for side in (1, -1) if self.cfg.short else (1,):
            breadth = sum(side * x['change'] > 0 for x in state.values()) / len(state)
            for s, x in state.items():
                if s not in self.universe:
                    x['msg'] = '仅观察'
                    continue
                if s in self.seen:
                    x['msg'] = '已触发'
                    continue
                score = self._rank(x, self.history[s], side, breadth)
                if score > 0:
                    x.update(direction=side, score=score, msg='多头候选' if side > 0 else '空头候选')
                    choices.append((score, s, side, breadth))
        if not choices:
            self.note = '等待符合条件的股票'
            return
        _, s, side, breadth = max(choices)
        x = state[s]
        self.seen.add(s)
        px = x['price']
        scale = 0.5 if self.dd >= 0.04 else 1.0
        if self.model == 'protected15':
            scale = 0.25 if self.dd >= 0.015 else 0.5 if self.dd >= 0.0075 else 1.0
        unit = (
            px
            * 1.005
            * (STOP + 2 * self.cfg.slip / 10000 + 0.00003 + (self.cfg.borrow / 36000 if side < 0 else 0))
            + 0.000195
        )
        qty = floor(
            min(
                (self.nav * self.cfg.risk / 100 * scale - 2 * self.cfg.commission - 0.02) / unit,
                self.nav * 0.20 * scale / (px * 1.005),
            )
        )
        if qty <= 0:
            self.note = '风险预算不足一股'
            return
        self.pending = dict(
            symbol=s,
            side=side,
            qty=qty,
            reference=px,
            limit=px * (1 + side * 0.005),
            fraction=STOP,
            stop=px * (1 - side * STOP),
            target=px * (1 + side * TARGET),
            rv=x['rv'],
            breadth=round(breadth, 3),
            signal=self.clock,
            due=self.index + 1 + self.cfg.delay,
            approved=not self.manual,
            model=self.model,
        )
        self.note = s + ' · ' + ('等待跟单确认' if self.manual else '下一根开盘模拟成交')

    def _enter(self, p, quote, stamp):
        super()._enter(p, quote, stamp)
        if self.position:
            self.position['target'] = self.position['entry'] * (1 + self.position['side'] * TARGET)
            self.events[-1]['reason'] = MODELS[self.model]
