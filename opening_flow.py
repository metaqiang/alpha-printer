"""Single published intraday rule shared by the backtest and paper desk."""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
from math import floor, isfinite, log, sqrt
from itertools import pairwise
from statistics import median
from threading import Lock
from engine import BARS, Engine, NAMES, ROOT, Tape, WARM, Settings
from marketdata import _analyze

MODEL = 'openingRangeFlow'
RELATIVE = 'openingRelativeFlow'
FUSION = 'openingFlowFusion'
ADAPTIVE = 'openingFlowAdaptive'
LEGACY = 'openingFlow'
WITH_BANDS = (MODEL, RELATIVE, FUSION)
FAMILY = (*WITH_BANDS, ADAPTIVE, LEGACY)
NAME = '开盘振幅与相对放量'
NAMES_BY_MODEL = {
    MODEL: NAME,
    RELATIVE: '开盘放量与相对强弱',
    FUSION: '开盘量价确认',
    ADAPTIVE: '开盘量能趋势',
    LEGACY: '开盘量能趋势 · 固定风险',
}
KEY = 'market'
STOP = 0.015
# Earlier simulations and their research scripts retain these two constants.
TARGET = 0.025
THRESHOLD = 1.25
DEFAULT = ('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA')
AVAILABLE = tuple('AAPL AMAT AMD AMZN AVGO INTC META MSFT MU NFLX NVDA QCOM TSLA'.split())
DIRECTORY = Path(os.environ.get('ALPHA_PRINTER_HISTORY') or ROOT / 'data' / KEY).expanduser()
_load_lock = Lock()
# The validated study pins every input byte via the hash of its manifest.
SNAPSHOT = 'a5cd58fd46acea7c13915c479723d3c52b6ab0a6dfe77fe6d36ff0e3d65222ce'


@dataclass(frozen=True)
class FlowSettings(Settings):
    """Only the current paper and research model accepts the expanded range."""

    MAX_RISK = 0.90
    risk: float = 0.90


def preset():
    return dict(
        key=KEY,
        model=MODEL,
        short=True,
        delay=1,
        period='full',
        stop=STOP,
        target=RangeFlow.target_rate,
        symbols=list(DEFAULT),
        maxSymbols=len(AVAILABLE),
    )


def reference(rows):
    """Mean opening half-hour volume, including exactly twenty earlier sessions."""
    if len(rows) != WARM or any(len(r) != 6 or not all(isfinite(v) and v > 0 for v in r) for r in rows):
        raise ValueError('开盘量基准不完整')
    return sum(sum(r) for r in rows) / WARM


@dataclass(frozen=True)
class FusionReference:
    """All inputs are known before the current session opens."""

    volume: float
    first_volume: float
    width: float
    previous_close: float

    def __post_init__(self):
        for x in (self.volume, self.first_volume, self.width, self.previous_close):
            if type(x) not in (int, float) or not isfinite(x) or x < 0:
                raise ValueError('开盘量价基准异常')
        if not (0 < self.first_volume < self.volume) or self.previous_close <= 0:
            raise ValueError('开盘量价基准异常')


def fusion_reference(volume_rows, opens, closes, last_close):
    """20 prior opening volumes and the last 14 complete sessions' half-hour moves."""
    if (
        len(opens) != 14
        or len(closes) != 14
        or any(type(x) not in (float, int) or not isfinite(x) or x <= 0 for x in (*opens, *closes))
    ):
        raise ValueError('缺少完整的开盘价格基准')
    avg = reference(volume_rows)
    first = sum(r[0] for r in volume_rows) / WARM
    width = sum(abs(c / o - 1) for o, c in zip(opens, closes, strict=True)) / 14
    return FusionReference(avg, first, width, last_close)


def confirmation(bars, ref):
    """Return the frozen unconfirmed-breakout reduction as of 10:00 ET."""
    if len(bars) != 6 or not isinstance(ref, FusionReference):
        raise ValueError('缺少完整的开盘量价数据')
    _, op, hi, lo, first_close, vol = bars[0]
    last = bars[-1][4]
    side = 1 if last > op else -1
    anchor = max(op, ref.previous_close) if side > 0 else min(op, ref.previous_close)
    band = anchor * (1 + side * ref.width)
    distance = side * (band - op)
    move = side * (last - op)
    confirmed = vol > ref.first_volume and (
        (first_close > op and last > hi) or (first_close < op and last < lo)
    )
    factor = 1.0
    if not confirmed and move > distance:
        # A flat history still has a defined conservative limit (50%).
        factor = max(0.5, 1 / (move / distance)) if distance > 0 else 0.5
    return dict(extensionFactor=factor, openingConfirmed=confirmed, openingBand=band)


class OpeningPanel(Tape):
    def fusion_for(self, d, symbol):
        dates = self.days[d - WARM : d]
        if len(dates) != WARM or dates[-1] >= self.days[d]:
            raise ValueError('缺少开盘基准交易日')
        past = [self.data[symbol][day] for day in dates]
        return fusion_reference(
            [[b[5] for b in day[:6]] for day in past],
            [day[0][1] for day in past[-14:]],
            [day[5][4] for day in past[-14:]],
            past[-1][-1][4],
        )

    def refs(self, d):
        if d not in self._refs:
            previous = self.days[d - WARM : d]
            self._refs[d] = {
                s: reference([[b[5] for b in self.data[s][day][:6]] for day in previous])
                for s in self.symbols
            }
        return self._refs[d]


def _read_snapshot(raw, timeline):
    # This path is only used for files with pre-verified byte identities.
    # Share validated exchange timestamps across symbols.
    rows = iter(raw.splitlines())
    next(rows)
    days = {}
    for day, clock in timeline.items():
        bars = []
        for ts in clock:
            row = next(rows)
            bars.append((ts, *map(float, row.split(b',')[1:])))
        days[day] = bars
    if next(rows, None) is not None:
        raise ValueError('行情长度不一致')
    return days


@lru_cache(maxsize=1)
def _load():
    if not (DIRECTORY / 'manifest.json').exists():
        raise ValueError('尚未接入历史行情，请配置已授权的数据目录')
    raw_manifest = (DIRECTORY / 'manifest.json').read_bytes()
    fingerprint = sha256(raw_manifest).hexdigest()
    manifest = json.loads(raw_manifest)
    symbols = sorted(manifest['symbols'])
    if not 1 <= len(symbols) <= len(AVAILABLE) or not set(symbols).issubset(NAMES):
        raise ValueError('请提供 1 至 13 只美股普通股的历史行情')
    if not manifest.get('coverage', {}).get('complete'):
        raise ValueError('历史行情不完整，请核对缺失交易日')
    data = {}
    timeline = None
    for symbol in symbols:
        path = DIRECTORY / (symbol + '.csv')
        if not path.is_file():
            raise ValueError('本机缺少 ' + symbol + ' 历史行情')
        raw = path.read_bytes()
        entry = manifest['symbols'][symbol]
        if sha256(raw).hexdigest() != entry['sha256']:
            raise ValueError(symbol + ' 行情校验失败')
        if fingerprint == SNAPSHOT and timeline:
            days = _read_snapshot(raw, timeline)
        else:
            days, meta = _analyze(raw, symbol)
            if (
                meta['excluded_days']
                or meta['zero_volume_bars']
                or len(days) < WARM + 5
                or any(meta[k] != entry[k] for k in ('rows', 'days', 'first', 'last'))
            ):
                raise ValueError(symbol + ' 行情完整性检查失败')
            if fingerprint == SNAPSHOT:
                timeline = {k: tuple(row[0] for row in rows) for k, rows in days.items()}
        data[symbol] = days
    tape = OpeningPanel(data)
    if (
        tape.excluded
        or tape.days[WARM] != manifest['coverage']['research_first']
        or tape.days[-1] != manifest['coverage']['research_last']
    ):
        raise ValueError('行情区间不一致')
    tape.default_symbols = tuple(s for s in DEFAULT if s in tape.symbols) or tape.symbols
    tape.fingerprint = fingerprint
    return tape


def panel():
    # The primer and the first browser request can arrive together.
    with _load_lock:
        return _load()


def features(rows, base, allow_short, long_volume=THRESHOLD, short_volume=THRESHOLD):
    px = rows[-1][4]
    if len(rows) < 6:
        return dict(price=px, rv=None, direction=0, msg='开盘观察', rules=[])
    if isinstance(base, FusionReference):
        base = base.volume
    if not base or not isfinite(base) or base < 0:
        raise ValueError('缺少可靠的开盘量基准')
    first = rows[:6]
    volume = sum(r[5] for r in first)
    closing = first[-1][4]
    anchor = first[0][1]
    weighted = sum(r[4] * r[5] for r in first) / volume if volume else anchor
    rv = volume / base
    side = 1 if closing > anchor else -1 if closing < anchor and allow_short else 0
    aligned = side * (closing - weighted) > 0
    threshold = short_volume if closing < anchor else long_volume
    qualified = rv >= threshold and aligned
    rules = [
        {'label': '开盘量比 ' + format(rv, '.2f') + '×', 'pass': rv >= threshold},
        {'label': '均价同向', 'pass': aligned},
    ]
    msg = (
        ('多头候选' if side > 0 else '空头候选')
        if qualified
        else '量能不足' if rv < threshold else '方向不符'
    )
    return dict(price=px, rv=rv, direction=side if qualified else 0, mid=weighted, msg=msg, rules=rules)


def risk_factor(bars, rv):
    """Use only six completed bars. Lower risk for weak volume or excess variation."""
    if len(bars) != 6 or not isfinite(rv) or rv <= 0:
        raise ValueError('开盘风险数据不完整')
    path = [bars[0][1], *(bar[4] for bar in bars)]
    sigma = sqrt(sum(log(y / x) ** 2 for x, y in pairwise(path)))
    volatility_scale = max(0.5, STOP / max(STOP, sigma))
    volume_scale = min(1.0, max(0.5, rv / 2))
    return sqrt(volatility_scale * volume_scale), sigma


class FixedOpeningFlow(Engine):
    """Frozen sizing rule for legacy paper accounts and study replication."""

    model = LEGACY
    target_rate = TARGET
    quotes = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        expanded = self.cfg.risk > Settings.MAX_RISK
        self.brake, self.trigger, self.day_limit, self.cap = (
            (0.08, 0.11, 0.0125, 0.65) if expanded else (0.04, 0.06, 0.0075, 0.20)
        )
        self.cooldown = self.pauses = self.probes = 0
        self.probing = False

    def reached(self, limit):
        # 1 - 44500 / 50000 is one binary rounding step below 0.11.
        return self.dd + 1e-12 >= limit

    def recovery(self):
        if self.halted:
            msg = (
                f'暂停开仓 · 还需跳过 {self.cooldown} 次扫描'
                if self.cooldown
                else '等待新信号 · 量比 ≥ 1.5×，波动 ≤ 2.5%'
            )
        elif self.probing:
            scale = (self.position or self.pending or {}).get('probeScale')
            msg = f'试单 · 风险预算 {scale:.0%}' if scale else '试单待核对'
        elif self.reached(self.brake):
            msg = '降仓 · 风险预算减半'
        else:
            msg = '正常'
        return dict(
            cooldown=self.cooldown,
            probing=self.probing,
            count=self.pauses,
            brake=self.brake,
            trigger=self.trigger,
            daily=self.day_limit,
            cap=self.cap,
            message=msg,
        )

    def cancel_trial(self):
        if self.probing and not self.pending and not self.position:
            self.probing = False
            self.halted = True

    def decide(self, yes):
        super().decide(yes)
        if not yes:
            self.cancel_trial()

    def pause_entries(self):
        super().pause_entries()
        self.cancel_trial()

    def _guard(self):
        # Only completed 10:00 observations consume a cooldown slot. A halted
        # account never overwrites the high-water mark to enable re-entry.
        self.daily_halt |= self.nav <= self.open_nav * (1 - self.day_limit)
        if self.probing:
            if self.pending or self.position:
                return
            self.probing = False
            if not self.taken:
                # A rejected, expired or declined order cannot count as a trial.
                self.halted = True
                return
        if not self.halted and self.reached(self.trigger):
            self.halted = True
            self.cooldown = 5
            self.pauses += 1

    def observations(self, refs):
        return {s: features(rows, refs.get(s), self.cfg.short) for s, rows in self.history.items()}

    def rank(self, symbol):
        return -self.last[symbol]['rv'], symbol

    def size_scale(self):
        return 0.5 if self.reached(self.brake) else 1.0

    def _scan(self, i, refs):
        # Exactly one decision per day, after six complete five-minute bars.
        if not self.quotes and i != 5:
            return
        if not refs and self.day in getattr(self.tape, 'skipped', ()):
            self.note = '开盘或历史基准缺失，今日不交易'
            return
        state = self.last = self.observations(refs)
        for s, item in state.items():
            if self.position and self.position['symbol'] == s:
                item['msg'] = '持仓中'
            elif self.pending and self.pending['symbol'] == s:
                item['msg'] = '待确认' if self.waiting else '待成交'
            elif s not in self.universe:
                item['msg'] = '仅观察'
            elif i > 5 and item['direction']:
                item['msg'] = '扫描结束'
        if self.frozen or self.daily_halt:
            self.note = '禁止新开仓' if self.frozen else '日内熔断'
            return
        if self.halted:
            if i != 5 or self.cooldown:
                if i == 5 and not self.position and not self.exit_next:
                    self.cooldown -= 1
                self.note = self.recovery()['message']
                return
        if self.pending or self.position:
            self.note = '持仓监控' if self.position else '等待确认' if self.waiting else '等待模拟成交'
            return
        if i != 5 or self.taken or self.seen:
            self.note = '等待开盘半小时收盘' if i < 5 else '本轮扫描结束'
            return
        candidates = [(x['rv'], s) for s, x in state.items() if s in self.universe and x['direction']]
        if self.halted:
            candidates = [
                (rv, s)
                for rv, s in candidates
                if rv >= 1.50 and risk_factor(self.history[s], rv)[1] <= 0.025
            ]
        if not candidates:
            self.note = self.recovery()['message'] if self.halted else '无符合条件的标的'
            return
        # Smaller ticker wins an exact volume-ratio tie. No fractional shares.
        rv, s = min(candidates, key=lambda pair: self.rank(pair[1]))
        x = state[s]
        side = x['direction']
        px = x['price']
        self.seen.add(s)
        scale = self.size_scale()
        if self.halted:
            scale = 0.25
            if self.reached(self.trigger + 0.005):
                scale = 0.10
            if self.reached(self.trigger + 0.0075):
                scale = 0.02
        factor, sigma = self.sizing(self.history[s], rv)
        detail = self.adjustment(s, refs)
        factor *= detail.get('extensionFactor', 1.0)
        budget = self.nav * self.cfg.risk / 100 * scale * factor
        unit = (
            px
            * 1.005
            * (STOP + 2 * self.cfg.slip / 10000 + 0.00003 + (self.cfg.borrow / 36000 if side < 0 else 0))
            + 0.000195
        )
        qty = floor(
            min(
                (budget - 2 * self.cfg.commission - 0.02) / unit,
                self.nav * self.cap * scale / (px * 1.005),
            )
        )
        if qty < 1:
            self.note = '风险预算不足一股'
            return
        if self.halted:
            self.probing = True
            self.halted = False
        self.pending = dict(
            probeScale=scale if self.probing else None,
            symbol=s,
            side=side,
            qty=qty,
            reference=px,
            limit=px * (1 + side * 0.005),
            fraction=STOP,
            stop=px * (1 - side * STOP),
            target=px * (1 + side * self.target_rate),
            rv=rv,
            breadth=None,
            signal=self.clock,
            due=self.index + 1 + self.cfg.delay,
            approved=not self.manual,
            model=self.model,
            riskBudget=budget,
            riskFactor=factor,
            openingVolatility=sigma,
            **detail,
        )
        self.note = s + (' · 等待跟单确认' if self.manual else ' · 等待模拟成交')

    def adjustment(self, symbol, refs):
        return {}

    @staticmethod
    def sizing(bars, rv):
        return 1.0, None

    def _enter(self, p, quote, stamp):
        super()._enter(p, quote, stamp)
        if self.position:
            self.position['target'] = self.position['entry'] * (
                1 + self.position['side'] * self.target_rate
            )
            if self.probing:
                self.probes += 1
            self.events[-1]['reason'] = NAMES_BY_MODEL[self.model] + (' · 恢复试单' if self.probing else '')


class OpeningFlow(FixedOpeningFlow):
    model = ADAPTIVE
    sizing = staticmethod(risk_factor)


class FusionFlow(OpeningFlow):
    """The same multiplicative discount for research and forward paper fills."""

    model = FUSION

    def adjustment(self, symbol, refs):
        # Forward accounts use verified reference summaries, never the archive.
        if isinstance(self.tape, OpeningPanel):
            ref = self.tape.fusion_for(self.start + self.index // BARS, symbol)
        else:
            ref = refs.get(symbol)
        return confirmation(self.history[symbol], ref)


class RelativeFlow(FusionFlow):
    """Compare each opening to every other selected stock, even ineligible peers."""

    model = RELATIVE
    target_rate = 0.05
    long_volume = 1.15
    short_volume = 1.25
    short_dispersion = 0.005
    peer_mean = 1.25
    peer_max = 2.0

    def observations(self, refs):
        state = {
            s: features(rows, refs.get(s), self.cfg.short, self.long_volume, self.short_volume)
            for s, rows in self.history.items()
        }
        if any(len(self.history[s]) < 6 for s in self.universe):
            return state
        symbols = sorted(self.universe)
        early = {s: self.history[s][2][4] / self.history[s][0][1] - 1 for s in symbols}
        for s in symbols:
            item = state[s]
            side = item['direction']
            if not side:
                continue
            rows = self.history[s][:6]
            mean_price = sum(b[4] for b in rows) / 6
            spread = sqrt(sum((b[4] - mean_price) ** 2 for b in rows) / 6) / rows[0][1]
            if side < 0:
                item['rules'].append(
                    {
                        'label': f'价格离散度 {spread:.2%}（门槛 {self.short_dispersion:.2%}）',
                        'pass': spread >= self.short_dispersion,
                    }
                )
                if spread < self.short_dispersion:
                    item.update(direction=0, msg='空头波动不足')
                    continue
            peers = [p for p in symbols if p != s]
            ratios = [state[p]['rv'] for p in peers]
            mean_rv = sum(ratios) / len(ratios) if peers else None
            max_rv = max(ratios, default=None)
            midpoint = median(early[p] for p in peers) if peers else None
            priority = bool(peers) and side * (early[s] - midpoint) > 0
            if peers:
                quiet = mean_rv < self.peer_mean and max_rv < self.peer_max
                item['rules'].append(
                    {'label': f'其余量比 均值 {mean_rv:.2f}× · 最高 {max_rv:.2f}×', 'pass': quiet}
                )
                if not quiet:
                    item.update(direction=0, msg='其他股票放量')
                    continue
            item.update(
                earlyReturn=early[s],
                peerMedianReturn=midpoint,
                relativePriority=priority,
                peerMeanVolume=mean_rv,
                peerMaxVolume=max_rv,
                priceDispersion=spread,
            )
        return state

    def rank(self, symbol):
        return (not self.last[symbol]['relativePriority'], *super().rank(symbol))

    @staticmethod
    def sizing(bars, rv):
        # Keep the log-return volatility for the recovery guard and for audit.
        return 1.0, risk_factor(bars, rv)[1]

    def adjustment(self, symbol, refs):
        fields = (
            'earlyReturn',
            'peerMedianReturn',
            'relativePriority',
            'peerMeanVolume',
            'peerMaxVolume',
            'priceDispersion',
        )
        return {**super().adjustment(symbol, refs), **{k: self.last[symbol][k] for k in fields}}


class RangeFlow(RelativeFlow):
    """Trade active openings only. Reject a reversal before the scheduled order."""

    model = MODEL
    first_range = 0.009
    max_pullback = 0.005
    quarter = 0.06

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.cfg.delay < 1:
            raise ValueError('请为行情传输与委托预留至少 5 分钟')
        self.brake = 0.04

    def size_scale(self):
        return 0.25 if self.reached(self.quarter) else super().size_scale()

    def recovery(self):
        state = super().recovery()
        state['quarter'] = self.quarter if self.quarter < self.trigger else None
        if not self.halted and not self.probing and self.reached(self.quarter):
            state['message'] = '降仓 · 风险预算降至四分之一'
        return state

    def observations(self, refs):
        state = super().observations(refs)
        for s in self.universe:
            item = state[s]
            side = item['direction']
            if not side:
                continue
            bars = self.history[s]
            _, opening, high, low, _, _ = bars[0]
            spread = (high - low) / opening
            move = side * (bars[5][4] / bars[4][4] - 1)
            active = spread + 1e-12 >= self.first_range
            stable = move + 1e-12 >= -self.max_pullback
            item['rules'].extend([
                {'label': f'首五分钟振幅 {spread:.2%}（门槛 {self.first_range:.2%}）', 'pass': active},
                {'label': f'末五分钟顺向涨跌 {move:.2%}（底线 -{self.max_pullback:.2%}）', 'pass': stable},
            ])
            item.update(firstRange=spread, signedLastMove=move)
            if not active or not stable:
                item.update(direction=0, msg='开盘振幅不足' if not active else '尾段反向波动过大')
        return state

    def adjustment(self, symbol, refs):
        row = self.last[symbol]
        return dict(**super().adjustment(symbol, refs),
                    firstRange=row['firstRange'], signedLastMove=row['signedLastMove'],
                    drawdownScale=self.size_scale())


def make(model, tape, cfg, start=None, end=None):
    if model == LEGACY:
        return FixedOpeningFlow(tape, cfg, start, end)
    if model == ADAPTIVE:
        return OpeningFlow(tape, cfg, start, end)
    if model == FUSION:
        return FusionFlow(tape, cfg, start, end)
    if model == RELATIVE:
        return RelativeFlow(tape, cfg, start, end)
    if model == MODEL:
        return RangeFlow(tape, cfg, start, end)
    # Prior strategies remain available to resume existing sessions.
    from strategies import make_engine

    return make_engine(model, tape, cfg, start, end)
