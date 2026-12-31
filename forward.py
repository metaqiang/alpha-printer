"""Wall-clock, paper-only trading. No archive data, no broker order transport.

Vendor bars are shared only after every symbol has finished its bucket. The
practice source uses a private session index to exercise the same intraday
rules but exposes only actual wall-clock times.
"""

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, time, timedelta
import json
import os
from pathlib import Path
from random import Random
import secrets
from tempfile import NamedTemporaryFile
from threading import Condition, Lock, RLock, Thread
from time import monotonic

from engine import BARS, WARM, Settings, NAMES
from marketdata import BAR, ET, NON_FULL_DAYS
from runtime import PaperRuntime, _exclusive
import schwab
import strategies
import opening_flow as flow
import opening_reference

DEFAULT_SYMBOLS = flow.DEFAULT
SPEEDS = (1, 2, 5)  # seconds of actual time per practice bar
_MAX_BARS = BARS * 10
_MAX_ORDERS = 1000
_READ_SECONDS = 30
_MAX_FEED_LAG = timedelta(seconds=120)
_CONFIRM_BUFFER = timedelta(seconds=30)
_PRACTICE_OPEN_VOLUME = 600_000
_PRACTICE_WIDTH = 0.008


def _now():
    return datetime.now(ET)


def _stamp(now, seconds=True):
    return now.strftime('%Y-%m-%d %H:%M:%S' if seconds else '%Y-%m-%d %H:%M')


def _market_open(day):
    return datetime.combine(datetime.fromisoformat(day).date(), time(9, 30), ET)


def _next_open(now):
    """First bucket whose opening price is not already in the past."""
    base = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    return base if now == base else base + BAR


def _session_today(now):
    return (
        now.year in NON_FULL_DAYS
        and now.weekday() < 5
        and now.strftime('%m%d') not in NON_FULL_DAYS[now.year]
    )


def _seconds(value):
    if type(value) is not int or value not in SPEEDS:
        raise ValueError('演练间隔仅支持 1、2 或 5 秒')
    return value


def _practice_anchor(symbol):
    return 75 + sum(map(ord, symbol)) % 175


def _practice_refs(model, symbols, bars=None, index=0):
    """Fixed practice inputs. Only a completed earlier round can set the prior close."""
    if model not in flow.WITH_BANDS:
        return dict.fromkeys(symbols, _PRACTICE_OPEN_VOLUME)
    result = {}
    for s in symbols:
        # The retained price strip spans ten rounds. Ignore the entire current
        # prefix, including on a mid-round restart with a truncated strip.
        rows = bars[s] if bars is not None else ()
        previous = rows[-index - 1][4] if len(rows) > index else _practice_anchor(s)
        result[s] = flow.FusionReference(
            volume=_PRACTICE_OPEN_VOLUME,
            first_volume=_PRACTICE_OPEN_VOLUME / 6,
            width=_PRACTICE_WIDTH,
            previous_close=previous,
        )
    return result


def _broker_reference(model, symbol, day):
    if model not in flow.WITH_BANDS:
        return flow.reference(opening_reference.history(symbol, day))
    ref = opening_reference.fusion(symbol, day)
    # Construction verifies the fields, including legitimate zero-width histories.
    if not isinstance(ref, flow.FusionReference):
        raise ValueError('缺少有效的嘉信开盘量价基准')
    return ref


class _Tape:
    """One growing session. No bars are loaded from backtest reports."""

    def __init__(self, symbols, day):
        self.symbols = symbols
        self.split = WARM
        self.days = [None] * WARM + [day]
        self.data = {s: {day: []} for s in symbols}
        # Legacy synthetic baseline uses this two-bar notional volume reference.
        self._references = {s: [200_000] * BARS for s in symbols}

    def refs(self, d):
        assert d == WARM
        return self._references


# Only these JSON-safe fields are restored. A restart never enables trading.
_FIELDS = (
    'index',
    'cash',
    'nav',
    'peak',
    'open_nav',
    'dd',
    'maxdd',
    'fees',
    'slippage',
    'position',
    'pending',
    'exit_next',
    'manual',
    'frozen',
    'halted',
    'daily_halt',
    'last',
    'taken',
    'day',
)
_ACCOUNT = (
    'started',
    'last_bar',
    'count',
    'bars',
    'points',
    'events',
    'signals',
    'rejections',
    'logs',
    'totals',
    'blocked',
    'deferred',
)


class ForwardRuntime(PaperRuntime):
    """Reuse manual decision and interlock semantics, never the archive loader."""

    def __init__(self, directory, broker_lock=None):
        self._path = Path(directory) / 'forward.json'
        self._owner = _exclusive(self._path.parent)
        self._broker_lock = broker_lock or Lock()
        self.lock = RLock()
        self._condition = Condition(self.lock)
        self._closed = False
        self._generation = self.revision = 0
        self._random = Random()
        try:
            if self._path.exists():
                self._restore(json.loads(self._path.read_bytes()))
            else:
                self._initialize({})
            self._thread = Thread(target=self._clock, name='paper-forward', daemon=True)
            self._thread.start()
        except BaseException:
            self._owner.close()
            raise

    @property
    def waiting(self):
        return self.engine.waiting

    def _initialize(self, request):
        source = request.get('source', 'synthetic')
        model = request.get('model', flow.MODEL)
        manual = request.get('manual', False)
        speed = _seconds(request.get('speed', 1))
        config = request.get('config', {})
        if source not in ('synthetic', 'schwab') or type(manual) is not bool:
            raise ValueError('模拟行情来源或执行模式无效')
        if not isinstance(model, str) or (model not in flow.FAMILY and model not in strategies.MODELS):
            raise ValueError('请选择模拟策略')
        if source == 'schwab' and model == 'baseline':
            raise ValueError('原版基准需要前 20 日同刻成交量，请另选策略')
        if type(config) is not dict or type(config.get('symbols', [])) is not list:
            raise ValueError('请检查模拟参数和股票代码')
        try:
            factory = flow.FlowSettings if model in (*flow.WITH_BANDS, flow.ADAPTIVE) else Settings
            cfg = factory(
                **{
                    'short': source == 'synthetic' and model in ('volume15', *flow.FAMILY),
                    'delay': 1 if model in flow.FAMILY else 0,
                    **config,
                    'symbols': tuple(config.get('symbols') or DEFAULT_SYMBOLS),
                }
            )
        except (TypeError, OverflowError) as exc:
            raise ValueError('模拟参数无效') from exc
        cap = len(flow.AVAILABLE) if model in flow.FAMILY else 4
        if (
            len(cfg.symbols) > cap
            or len(set(cfg.symbols)) != len(cfg.symbols)
            or config.get('symbols') == []
        ):
            raise ValueError(f'请选择 1 至 {cap} 只不同的美股')
        day = _now().date().isoformat()
        self._opening_cache = {}
        tape = _Tape(cfg.symbols, day)
        if model in flow.FAMILY:
            tape._references = _practice_refs(model, cfg.symbols) if source == 'synthetic' else {}
        engine = flow.make(model, tape, cfg)
        engine.manual = manual
        engine.note = '等待启动 · 合成演练' if source == 'synthetic' else '等待启动 · 嘉信行情模拟'
        self.engine, self.cfg, self.source, self.model, self.speed = engine, cfg, source, model, speed
        self._generation += 1
        self._journal = []
        self.session = secrets.token_urlsafe(18)
        self.blocked = self.running = self._resume = False
        self.error = self.started = self.last_bar = ''
        self.deferred = None
        self.count = 0
        self.bars = {s: [] for s in cfg.symbols}
        self.signals, self.events, self.points, self.logs, self.rejections = [], [], [], [], []
        self.totals = dict(
            wins=0,
            losses=0,
            closed=0,
            profit=0.0,
            loss=0.0,
            best=None,
            pnl={s: 0.0 for s in cfg.symbols},
            fills={s: 0 for s in cfg.symbols},
            reference={},
        )
        self._log(engine.note)
        if source == 'synthetic' and model in flow.WITH_BANDS:
            self._log(
                f'合成参考 · 首 5 分钟 {_PRACTICE_OPEN_VOLUME // 6:,} 股 · 半小时 {_PRACTICE_OPEN_VOLUME:,} 股'
                f' · 幅度 {_PRACTICE_WIDTH:.1%} · 前收取上轮收盘，首轮取初始价'
            )

    def _log(self, reason):
        self.logs.append(dict(at=_stamp(_now()), reason=reason))
        del self.logs[:-100]

    def _save(self):
        """Persist only this forward paper account, never broker transactions."""
        e = self.engine
        payload = dict(
            version=1,
            source=self.source,
            model=self.model,
            config=asdict(self.cfg),
            speed=self.speed,
            account={k: getattr(self, k) for k in _ACCOUNT},
            engine={k: getattr(e, k) for k in _FIELDS},
            recovery=(
                dict(cooldown=e.cooldown, probes=e.probes, pauses=e.pauses, probing=e.probing)
                if self.model in flow.FAMILY
                else None
            ),
            seen=sorted(e.seen),
            history={s: [r[1:] for r in rows] for s, rows in e.history.items()},
        )
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        with NamedTemporaryFile('w', dir=self._path.parent, encoding='utf-8', delete=False) as f:
            try:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
                f.close()
                os.replace(f.name, self._path)
            finally:
                f.close()
                Path(f.name).unlink(missing_ok=True)
        self.revision += 1

    def _restore(self, saved):
        if saved.get('version') != 1:
            raise ValueError('前向模拟保存版本不兼容')
        self._initialize(saved)
        e = self.engine
        for k in _ACCOUNT:
            setattr(self, k, saved['account'][k])
        for k in _FIELDS:
            setattr(e, k, saved['engine'][k])
        if self.model in flow.FAMILY:
            state = saved.get('recovery')
            if state is None:
                # Prior-format paused accounts must observe a full cooldown.
                e.cooldown, e.pauses = (5, 1) if e.halted else (0, 0)
            else:
                if (
                    not isinstance(state, dict)
                    or any(
                        type(state.get(k)) is not int or state[k] < 0
                        for k in ('cooldown', 'pauses', 'probes')
                    )
                    or type(state.get('probing')) is not bool
                    or state['cooldown'] > 5
                    or (state['cooldown'] and not e.halted)
                    or (state['probing'] and e.halted)
                ):
                    raise ValueError('模拟账户风控记录无效')
                e.cooldown, e.pauses = state['cooldown'], state['pauses']
                e.probing, e.probes = state['probing'], state['probes']
        if not 0 <= e.index <= BARS or set(self.bars) != set(self.cfg.symbols):
            raise ValueError('保存的模拟进度无效')
        self.totals.setdefault('reference', {s: b[0][1] for s, b in self.bars.items() if b})
        e.seen = set(saved['seen'])
        e.tape = self._tape_for(e.day, e.index)
        for s in self.cfg.symbols:
            rows = saved['history'][s]
            if len(rows) != e.index:
                raise ValueError('保存的 K 线数量与模拟进度不符')
            e.history[s] = [(_market_open(e.day) + i * BAR, *r) for i, r in enumerate(rows)]
            e.tape.data[s][e.day] = e.history[s].copy()
        if self.source == 'schwab' and e.pending and not self.blocked:
            self._cancel('服务重启，信号失效')
        if self.source == 'schwab' and e.position:
            e.frozen = True
        e.note = '服务重启 · 已锁定待核对' if self.blocked else '服务重启 · 模拟已暂停'
        self._log(e.note)

    def _cancel(self, reason):
        if self.engine.pending:
            self.signals[-1]['status'] = reason
            self.engine.pending = None
            if self.model in flow.FAMILY:
                self.engine.cancel_trial()
            self._log(reason)

    def _confirm_by(self):
        e = self.engine
        due = _market_open(e.day) + e.pending['due'] * BAR
        # Reserve one polling period for an acknowledgement. Applies only to
        # manual paper signals on the real-time feed, never to recorded fills.
        return due - _CONFIRM_BUFFER if self.model == flow.MODEL else due

    def _play(self):
        """Start the clock. Never retroactively generate paper activity."""
        now = _now()
        self.running = True
        self._generation += 1
        self._anchor = now.replace(microsecond=0)
        self._deadline = monotonic() + (self.speed if self.source == 'synthetic' else 0)
        if not self.started:
            self.started = _stamp(now)
            self.points = [[self.started, self.cfg.capital, 0.0]]
        self.engine.note = '合成演练运行中' if self.source == 'synthetic' else '等待嘉信已完成的 5 分钟线'

    def _start(self):
        e = self.engine
        if self.running:
            return
        if e.waiting:
            raise ValueError('请先处理待确认的模拟委托')
        if self.source == 'schwab':
            if not schwab.configured():
                raise ValueError('嘉信未授权，无法启动行情模拟')
            now = _now()
            self._eligible = _next_open(now)
            if e.position:
                # Missing protection/marks must never be invented after a data interruption.
                if e.day != now.date().isoformat() or now > _market_open(e.day) + (e.index + 1) * BAR:
                    raise ValueError('持仓期间行情中断，无法补做保护性交易。请核对并重置模拟。')
        self.error = ''
        self._play()
        self._log(self.engine.note)

    def command(self, request):
        with self._condition:
            if self._closed:
                raise ValueError('模拟服务已关闭')
            if type(request) is not dict or request.get('session') != self.session:
                raise ValueError('模拟账户已变化，请刷新后核对')
            action, e = request.get('action'), self.engine
            if self.blocked and action != 'reconcile':
                raise ValueError('模拟接口状态未知，请先核对终态')
            if action == 'unfreeze' and self.deferred:
                raise ValueError('保护性平仓尚未完成')
            if (
                self.source == 'schwab'
                and self.running
                and e.pending
                and e.pending['approved']
                and _now() >= _market_open(e.day) + e.pending['due'] * BAR
                and action in ('pause', 'freeze', 'manual')
            ):
                raise ValueError('该纸面委托所在的 K 线已开始，无法事后撤销。请等待本根收盘。')
            if action == 'reset':
                if self.running or e.waiting:
                    raise ValueError('请先暂停并处理待确认的委托')
                self._initialize(request)
            elif action == 'play':
                self._start()
            elif action == 'pause':
                if self.source == 'schwab' and e.position and self.running:
                    raise ValueError('请先停止开仓并平掉模拟持仓，再暂停行情处理')
                self.running = self._resume = False
                self._generation += 1
                if self.source == 'schwab':
                    self._cancel('暂停后原委托失效')
                e.note = '模拟已暂停'
                self._log(e.note)
            elif action == 'speed':
                if self.source != 'synthetic':
                    raise ValueError('嘉信行情随实际交易时间推进')
                self.speed = _seconds(request.get('speed'))
                if self.running:
                    self._deadline = monotonic() + self.speed
            else:
                if action == 'accept' and e.waiting and self.source == 'schwab':
                    if _now() >= self._confirm_by():
                        raise ValueError('已过确认截止时间，跳过这次入场')
                self._intervene(request)
                self._journal.clear()
                if self.source == 'schwab' and action == 'flatten':
                    # A user click inside a bar cannot sell at that bar's previous open.
                    self._delay_exit(_now())
            try:
                self._save()
            except Exception as exc:
                self._fail(exc)
                raise ValueError(self.error) from exc
            finally:
                self._condition.notify_all()

    def _delay_exit(self, now):
        e = self.engine
        if e.position and e.exit_next:
            due = (_next_open(now) - _market_open(e.day)) // BAR
            if due > e.index:
                if not self.deferred or due < self.deferred[0]:
                    self.deferred = [due, e.exit_next]
                e.exit_next = None

    def _tape_for(self, day, index=0):
        tape = _Tape(self.cfg.symbols, day)
        if self.model in flow.FAMILY:
            tape._references = (
                _practice_refs(self.model, self.cfg.symbols, self.bars, index)
                if self.source == 'synthetic'
                else {s: v for (d, s), v in self._opening_cache.items() if d == day}
            )
        return tape

    def _reset_day(self, day):
        e = self.engine
        if e.position or e.pending:
            raise ValueError('存在未结持仓或信号，不可跨日重置')
        e.day = day
        e.tape = self._tape_for(day)
        e.index = e.taken = 0
        e.seen.clear()
        e.last = {}
        e.history = {s: [] for s in self.cfg.symbols}
        e.daily_halt = False
        e.open_nav = e.nav
        self.deferred = None

    def _practice_prices(self):
        """Signed market shock and independent residuals, no performance target."""
        rng = self._random
        market = rng.gauss(0, 0.0017)
        output = {}
        for s, rows in self.bars.items():
            base = rows[-1][4] if rows else _practice_anchor(s)
            o = base * (1 + rng.gauss(0, 0.00025))
            c = o * (1 + market + rng.gauss(0, 0.0034))
            h = max(o, c) * (1 + abs(rng.gauss(0, 0.0015)))
            l = min(o, c) * (1 - abs(rng.gauss(0, 0.0015)))
            v = rng.randint(75_000, 125_000) * (rng.randint(4, 6) if rng.random() < 0.12 else 1)
            output[s] = [o, h, l, c, v]
        return output

    def _practice(self, now):
        if self.engine.done:
            self._reset_day(now.date().isoformat())
        end = now.replace(microsecond=0)
        if end <= self._anchor:
            return
        self._step_rows(self._practice_prices(), _stamp(self._anchor), _stamp(end), now)
        self._anchor = end

    def _step_rows(self, rows, opened, closed, now):
        e = self.engine
        if self.deferred and e.index >= self.deferred[0] and e.position:
            e.exit_next = self.deferred[1]
            self.deferred = None
        # Engine works in session indices. Its internal clock never crosses the API boundary.
        stamp = _market_open(e.day) + e.index * BAR
        for s, values in rows.items():
            e.tape.data[s][e.day].append((stamp, *values))
        old = e.pending
        before = e.recovery() if self.model in flow.FAMILY else None
        if not e.step():
            raise ValueError('当前不能推进模拟')
        if before is not None:
            after = e.recovery()
            if after['count'] > before['count']:
                self._log('组合熔断 · ' + after['message'])
            elif after['probing'] and not before['probing']:
                self._log('量价复核通过 · ' + after['message'])
            elif before['probing'] and not after['probing']:
                self._log('试单结束 · ' + after['message'])
            elif before['cooldown'] != after['cooldown']:
                self._log(after['message'])
        e.clock = closed
        self.count += 1
        self.last_bar = closed
        for s, values in rows.items():
            self.totals['reference'].setdefault(s, values[0])
            self.bars[s].append([opened, *values])
            del self.bars[s][:-_MAX_BARS]
        self.points.append([closed, round(e.nav, 4), round(e.dd, 7)])
        del self.points[: -(_MAX_BARS + 1)]
        if old and old is not e.pending:
            self.signals[-1]['status'] = '已成交' if e.events else '限价拒绝' if e.rejections else '已取消'
        for f in e.events:
            f.update(at=opened, bar=self.count - 1)
            self.events.append(f)
            self.totals['fills'][f['symbol']] += 1
            pnl = f['pnl']
            if pnl is None:
                if e.position:
                    e.position['opened'] = opened
            else:
                t = self.totals
                t['closed'] += 1
                t['wins'] += int(pnl > 0)
                t['losses'] += int(pnl < 0)
                t['profit'] += max(pnl, 0.0)
                t['loss'] -= min(pnl, 0.0)
                t['pnl'][f['symbol']] += pnl
                t['best'] = pnl if t['best'] is None else max(t['best'], pnl)
            self._log(f"{f['action']} {f['symbol']} × {f['qty']} · {f['reason']}")
        for bad in e.rejections:
            self.rejections.append(dict(bad, at=opened))
            self._log(f"{bad['symbol']} 超出限价")
        if e.pending and old is not e.pending:
            p = e.pending
            p['signal'] = closed
            if self.source == 'schwab':
                due = (_next_open(now + timedelta(microseconds=1)) - _market_open(e.day)) // BAR
                if self.model == flow.MODEL and due > p['due']:
                    self.signals.append(dict(p, at=closed, price=p['reference']))
                    self._cancel('错过预定入场时间，委托失效')
                    raise ValueError('信号延迟，禁止补开仓')
                p['due'] = max(p['due'], due)
                p['scheduled'] = _stamp(_market_open(e.day) + p['due'] * BAR, False)
                e.note = ('等待确认 · ' if e.waiting else '待模拟成交 · ') + p['scheduled'][11:] + ' ET'
                if e.waiting and self.model == flow.MODEL:
                    p['confirmBy'] = _stamp(self._confirm_by())
                    e.note = p['confirmBy'][11:] + ' ET 前确认 · 超时放弃'
            elif self.cfg.delay:
                e.note = f"额外等待 {self.cfg.delay} 根 · 模拟限价委托"
            self.signals.append(
                dict(p, at=closed, price=p['reference'], status='待确认' if e.waiting else '待成交')
            )
            self._log(e.note)
        if not e.position:
            self.deferred = None
        if self.source == 'schwab' and e.exit_next:
            self._delay_exit(now)
        if e.waiting:
            self._resume, self.running = self.running, False
        if e.done:
            e.note = (
                '本轮演练已收盘，等待下一轮' if self.source == 'synthetic' else '收盘 · 等待下个完整交易日'
            )
        for items in (self.events, self.signals, self.rejections):
            del items[:-_MAX_ORDERS]
        # Total accounting lives above. Limit engine-local staging to one step.
        for items in (e.events, e.trades, e.rejections, e.curve, e.daily, e.decisions):
            items.clear()

    def _received(self, day, feed, now):
        """Validate the entire aligned prefix before modifying the account."""
        e = self.engine
        base = _market_open(day)
        if day != now.date().isoformat() or not _session_today(now):
            return
        completed = min(BARS, (now - base) // BAR)
        if completed <= 0:
            return
        if set(feed) != set(self.cfg.symbols):
            raise ValueError('股票行情不完整')
        if self.model in flow.FAMILY and any(
            row[5] <= 0 for rows in feed.values() for row in rows[:completed]
        ):
            raise ValueError('已完成行情成交量无效')
        if any(len(rows) > BARS for rows in feed.values()):
            raise ValueError('异常的行情长度')
        for rows in feed.values():
            for i, row in enumerate(rows):
                if row[0] != _stamp(base + i * BAR, False):
                    raise ValueError('缺失或错位的已完成行情')
        references = None
        if self.model in flow.FAMILY and self.source == 'schwab':
            references = {
                s: self._opening_cache[(day, s)]
                for s in self.cfg.symbols
                if (day, s) in self._opening_cache
            }
            if len(references) != len(self.cfg.symbols):
                raise ValueError('缺少开盘量价基准')
        if e.day != day:
            self._reset_day(day)
        if references is not None:
            e.tape._references = references
        common = min(completed, min(map(len, feed.values())))
        if common < e.index:
            raise ValueError('已收盘数据倒退')
        for s, rows in feed.items():
            for i, bar in enumerate(e.history[s]):
                if list(bar[1:]) != list(rows[i][1:]):
                    raise ValueError('已处理的行情后来发生变更')
        # Bars that opened before startup or while paused may populate features only.
        warm = min(common, max(0, (self._eligible - base) // BAR))
        if warm > e.index and not e.position:
            if e.pending:
                raise ValueError('不能用历史数据补做开仓')
            for s, rows in feed.items():
                e.history[s] = [(base + i * BAR, *r[1:]) for i, r in enumerate(rows[:warm])]
                e.tape.data[s][day] = e.history[s].copy()
            e.index = warm
        if common < completed and now - (base + common * BAR + BAR) > _MAX_FEED_LAG:
            raise ValueError('行情不足或延迟')
        if common == e.index:
            return
        if common > e.index + 1 or now - (base + common * BAR) > _MAX_FEED_LAG:
            raise ValueError('错过行情，停止纸面交易')
        i = e.index
        self._step_rows(
            {s: rows[i][1:] for s, rows in feed.items()},
            _stamp(base + i * BAR, False),
            _stamp(base + (i + 1) * BAR, False),
            now,
        )

    def _read(self, day, symbols, generation):
        panels = {}
        if self.model in flow.FAMILY:
            # No synthetic or bundled research inputs for a broker-fed session.
            for s in symbols:
                with self._broker_lock:
                    with self.lock:
                        if not self.running or generation != self._generation or self._closed:
                            return {}
                        if (day, s) in self._opening_cache:
                            continue
                        model = self.model
                    value = _broker_reference(model, s, day)
                    with self.lock:
                        if not self.running or generation != self._generation or self._closed:
                            return {}
                        self._opening_cache = {k: v for k, v in self._opening_cache.items() if k[0] == day}
                        self._opening_cache[day, s] = value
        for s in symbols:
            with self._broker_lock:
                with self.lock:
                    if not self.running or generation != self._generation or self._closed:
                        return {}
                # Use the market-only transport. Account transactions are never requested.
                panels[s] = schwab.read_bars(s, day)
        return panels

    def _clock(self):
        while True:
            with self._condition:
                if self._closed:
                    return
                now = _now()
                if not self.running:
                    if self._resume and self.source == 'schwab' and self.waiting and not self.blocked:
                        expire = self._confirm_by()
                        if now < expire:
                            self._condition.wait(min(15, (expire - now).total_seconds()))
                            continue
                        try:
                            self._cancel('人工确认超时，已跳过')
                            self._resume = False
                            self._play()
                            self._save()
                        except Exception as exc:
                            self._fail(exc)
                        continue
                    self._condition.wait()
                    continue
                delay = self._deadline - monotonic()
                if delay > 0:
                    self._condition.wait(delay)
                    continue
                if self.source == 'synthetic':
                    try:
                        self._practice(now)
                        self._save()
                        self._deadline = monotonic() + self.speed
                    except Exception as exc:
                        self._fail(exc)
                    continue
                day = now.date().isoformat()
                self._deadline = monotonic() + _READ_SECONDS
                trading = _session_today(now) and time(9, 30) <= now.time() < time(16, 2)
                if self.engine.pending and (day != self.engine.day or not trading):
                    self.running = self._resume = False
                    self.error = self.engine.note = '已错过行情，模拟委托失效，请核对后再启动'
                    self._cancel(self.error)
                    try:
                        self._save()
                    except Exception as exc:
                        self._fail(exc)
                    continue
                if not trading or (now.time() >= time(16) and now < self._eligible + BAR):
                    if self.engine.position:
                        self._fail(ValueError('错过盘中行情'))
                        continue
                    self.engine.note = '非完整交易时段 · 等待开盘'
                    continue
                generation = self._generation
                symbols = self.cfg.symbols
            try:
                rows = self._read(day, symbols, generation)
                with self.lock:
                    if not self.running or generation != self._generation or self._closed or not rows:
                        continue
                    index = self.count
                    self._received(day, rows, _now())
                    if self.count != index:
                        try:
                            self._save()
                        except Exception as exc:
                            self._fail(exc)
            except Exception:
                with self.lock:
                    if self.running and generation == self._generation and not self._closed:
                        self.running = self._resume = False
                        self._cancel('行情异常，待开仓委托失效')
                        self.error = '嘉信行情缺失、延迟、授权失效或接口忙，模拟已停。请核对行情和持仓。'
                        self._log(self.error)
                        try:
                            self._save()
                        except Exception as exc:
                            self._fail(exc)

    def _status(self):
        e = self.engine
        if self.source != 'synthetic' or not self.running:
            return e.note
        if e.halted or e.frozen or e.daily_halt or e.pending or e.position:
            return e.note
        lo, hi = (5, 5) if self.model in flow.FAMILY else strategies._WINDOWS.get(self.model, (6, 59))
        width = 3 if self.model in ('baseline', 'volume15', 'trend15', 'protected15') else 1
        remaining = lo + 1 - e.index
        if e.index > hi or e.taken >= width:
            remaining += BARS
        if remaining > 0:
            return f'本轮 {e.index}/{BARS} · 距下次策略扫描 {remaining} 根'
        return f'本轮 {e.index}/{BARS} · {e.note}'

    def snapshot(self, symbol=''):
        with self.lock:
            e = self.engine
            now = _now()
            clock = _stamp(now)
            day = clock[:10]
            p = e.position
            active = p or e.pending or (self.events[-1] if self.events else {})
            if symbol not in self.cfg.symbols:
                symbol = active.get('symbol', self.cfg.symbols[0])
            t = self.totals
            floating = p['floating'] if p else 0.0
            books = []
            for s, rows in self.bars.items():
                last = next((x['at'] for x in reversed(self.events) if x['symbol'] == s), None)
                book = dict(
                    e.last.get(
                        s,
                        dict(
                            price=None,
                            msg='等待开盘' if self.running else '待启动',
                            direction=0,
                            rv=None,
                            score=0,
                        ),
                    )
                )
                quote = rows[-1][4] if rows else None
                book.update(
                    symbol=s,
                    name=NAMES[s],
                    enabled=True,
                    price=quote,
                    change=quote / t['reference'][s] - 1 if rows else None,
                    spark=[r[4] for r in rows[-32:]],
                    lastFill=last,
                    count=t['fills'][s],
                    pnl=t['pnl'][s] + (floating if p and p['symbol'] == s else 0.0),
                )
                books.append(book)
            win = t['wins'] / t['closed'] if t['closed'] else None
            payoff = (
                (t['profit'] / t['wins']) / (t['loss'] / t['losses']) if t['wins'] and t['losses'] else None
            )
            stats = dict(
                nav=e.nav,
                peak=e.peak,
                cash=e.cash,
                dd=e.dd,
                mdd=e.maxdd,
                pnl=e.nav - self.cfg.capital,
                total=e.nav / self.cfg.capital - 1,
                floating=floating,
                realized=t['profit'] - t['loss'],
                trades=t['closed'],
                wins=t['wins'],
                win=win,
                payoff=payoff,
                fees=e.fees,
                impact=e.slippage,
                best=t['best'],
                today=e.nav - e.open_nav if self.source == 'synthetic' or e.day == day else 0.0,
                sharpe=None,
            )
            return deepcopy(
                dict(
                    session=self.session,
                    version=f'{self.session}.{self.revision}.{clock}',
                    source=self.source,
                    key=self.source,
                    model=self.model,
                    started=self.started,
                    lastBar=self.last_bar,
                    running=self.running,
                    manual=e.manual,
                    waiting=e.waiting,
                    speed=self.speed,
                    intervalSeconds=self.speed if self.source == 'synthetic' else 300,
                    blocked=self.blocked,
                    strict=False,
                    frozen=e.frozen,
                    dailyHalt=e.daily_halt,
                    halted=e.halted,
                    recovery=e.recovery() if self.model in flow.FAMILY else None,
                    exitNext=e.exit_next or (self.deferred[1] if self.deferred else None),
                    error=self.error,
                    note=self._status(),
                    index=self.count,
                    sessionStep=e.index,
                    total=0,
                    done=False,
                    clock=clock,
                    day=day,
                    shownTime=clock,
                    start=self.started,
                    end='',
                    days=[],
                    pinned='',
                    preview=False,
                    config=asdict(self.cfg),
                    account=e.nav,
                    accountDD=e.dd,
                    stats=stats,
                    books=books,
                    symbol=symbol,
                    bars=self.bars[symbol][-156:],
                    points=self.points,
                    events=self.events,
                    signals=self.signals,
                    rejections=self.rejections,
                    logs=self.logs,
                    position=p,
                    pending=e.pending,
                )
            )
