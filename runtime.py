"""Process-owned, monotonic paper clock. No browser, network or live order path.

The checkpoint contains only the cursor and user interventions. Recovery builds
an Engine from the same inputs and replays every intervention at its exact bar
boundary. The worker never catches up to wall time after a restart or sleep.
"""

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
from threading import Condition, RLock, Thread
from time import monotonic

from engine import BARS, ROOT, Engine, Settings
from research import panel


SPEEDS = (1, 4, 12, 40, 160)
SCREEN = ROOT / 'experiments' / 'screen.json'


def _exclusive(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = (directory / 'paper.lock').open('a+b')
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise ValueError('此模拟账户已被另一个进程占用，无法重复启动') from exc
    return handle


def _strict_days(key, tape, config):
    """Only accept an unambiguous earlier assessment of this exact dataset."""
    if config.short:  # The strict evaluation only tested long trades.
        return {}
    try:
        report = json.loads(SCREEN.read_text(encoding='utf-8'))[key]
        if report['fingerprint'] != tape.fingerprint:
            return {}
        allowed = set(config.symbols or tape.symbols)
        result = {}
        for w in report['windows']:
            start, end = w['start'], w['end']
            if not (w['history_end'] < start <= end) or not isinstance(w['eligible'], list):
                return {}
            selected = sorted(allowed.intersection(w['eligible']))
            for day in tape.days[tape.split :]:
                if start <= day <= end:
                    if day in result:
                        return {}
                    result[day] = selected
        return result
    except (OSError, AttributeError, KeyError, ValueError, TypeError):
        return {}


def _speed(value):
    if type(value) is not int or value not in SPEEDS:
        raise ValueError('请选择支持的回放速度')
    return value


class PaperRuntime:
    """Read snapshots under lock. Only command() and the worker mutate state."""

    def __init__(self, directory):
        self._path = Path(directory) / 'paper.json'
        self._owner = _exclusive(self._path.parent)
        self.lock = RLock()
        self._condition = Condition(self.lock)
        self._closed = False
        self.revision = 0
        try:
            if self._path.exists():
                saved = json.loads(self._path.read_text(encoding='utf-8'))
                self._restore(saved)
            else:
                self._initialize({})
                self._save()
            self._thread = Thread(target=self._clock, name='paper-clock', daemon=True)
            self._thread.start()
        except BaseException:
            self._owner.close()
            raise

    def close(self):
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self.running = False
            self._condition.notify_all()
        self._thread.join()
        self._owner.close()

    def _initialize(self, request):
        key = request.get('key', 'archive')
        manual, strict = request.get('manual', False), request.get('strict', False)
        speed = _speed(request.get('speed', 4))
        config = request.get('config', {})
        if type(key) is not str or type(manual) is not bool or type(strict) is not bool:
            raise ValueError('数据源或交易模式无效')
        if type(config) is not dict or type(config.get('symbols', [])) is not list:
            raise ValueError('请检查账户设置与股票列表')
        try:
            cfg = Settings(**{**config, 'symbols': tuple(config.get('symbols', ()))})
        except (TypeError, OverflowError) as exc:
            raise ValueError('账户参数无效') from exc
        tape = panel(key)
        engine = Engine(tape, cfg)
        engine.manual = manual
        schedule = _strict_days(key, tape, cfg) if strict else {}
        if strict:
            engine.universe = set(schedule.get(engine.day, ()))
        # Only swap the account after all validation, including data checks.
        self.engine, self.speed, self.strict, self.key = engine, speed, strict, key
        self._schedule = schedule
        self._identity = {
            'version': 1,
            'key': key,
            'strict': strict,
            'manual': manual,
            'config': asdict(cfg),
            'fingerprint': tape.fingerprint,
            'schedule': hashlib.sha256(json.dumps(schedule, sort_keys=True).encode()).hexdigest(),
        }
        self.session = secrets.token_urlsafe(18)
        self.running = self._resume = self.blocked = False
        self.error = ''
        self.signals, self.logs, self._journal = [], [], []
        self._log('模拟账户就绪' if not strict else '严格筛选 · 仅允许通过历史检查的标的')

    def _save(self):
        self.revision += 1
        state = dict(self._identity, speed=self.speed, index=self.engine.index, actions=self._journal)
        with NamedTemporaryFile('w', encoding='utf-8', dir=self._path.parent, delete=False) as tmp:
            try:
                json.dump(state, tmp, allow_nan=False, ensure_ascii=False, separators=(',', ':'))
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self._path)
            finally:
                tmp.close()
                Path(tmp.name).unlink(missing_ok=True)

    def _restore(self, saved):
        self._initialize(saved)
        if any(
            saved.get(field) != self._identity[field] for field in ('version', 'fingerprint', 'schedule')
        ):
            raise ValueError(
                '历史数据、策略或准入表已变更，无法安全恢复。请备份并移走 paper.json 后新建模拟'
            )
        cursor = saved['index']
        if type(cursor) is not int or not 0 <= cursor <= self.engine.n:
            raise ValueError('模拟进度超出范围')
        for index, action in saved['actions']:
            if type(index) is not int or not self.engine.index <= index <= cursor:
                raise ValueError('历史操作时序错误')
            self._replay_to(index)
            self._intervene(action)
        self._replay_to(cursor)
        self._log('服务重启 · 已恢复模拟，等待手动继续')

    def _replay_to(self, index):
        while self.engine.index < index:
            if not self._step():
                raise ValueError('无法复现已保存的模拟账户，拒绝跳过待确认信号')

    def _log(self, reason):
        self.logs.append(dict(at=self.engine.clock, reason=reason))
        del self.logs[:-200]

    def _fail(self, exc):
        self.revision += 1
        self.running = self._resume = False
        self.error = f'模拟任务异常，已停止。请检查数据和本地存储后重启服务（{type(exc).__name__}）'
        self._log(self.error)

    def _step(self):
        e = self.engine
        if e.done or e.waiting or self.blocked:
            return False
        if self.strict and e.index % BARS == 0:
            day = e.tape.days[e.start + e.index // BARS]
            e.universe = set(self._schedule.get(day, ()))
        pending, n, rejected = e.pending, len(e.events), len(e.rejections)
        halted, daily = e.halted, e.daily_halt
        if not e.step():
            return False
        if pending and e.pending is not pending:
            self.signals[-1]['status'] = (
                '已成交' if len(e.events) > n else '限价拒绝' if len(e.rejections) > rejected else '已取消'
            )
        for event in e.events[n:]:
            self._log(f"{event['action']} {event['symbol']} × {event['qty']} · {event['reason']}")
        if len(e.rejections) > rejected:
            self._log(f"{pending['symbol']} 超出预设限价，未成交")
        if e.pending and e.pending is not pending:
            p = e.pending
            self.signals.append(
                dict(p, at=p['signal'], price=p['reference'], status='待确认' if e.waiting else '待成交')
            )
            self._log(e.note)
        if (e.halted and not halted) or (e.daily_halt and not daily):
            self._log('组合熔断' if e.halted else '日内熔断')
        if e.done:
            self.running = False
            self._log('历史回放完成')
        if e.waiting:
            self._resume, self.running = self.running, False
        return True

    def _play(self):
        self.running = True
        self._deadline = monotonic() + 1 / self.speed

    def _intervene(self, request):
        """Replayable command subset. Do not persist unvalidated request fields."""
        action, e = request.get('action'), self.engine
        record = dict(action=action)
        if self.blocked and action != 'reconcile':
            raise ValueError('模拟接口状态未知，请先核对终态')
        if action == 'fault':
            self.running = self._resume = False
            self.blocked = True
            self.session = secrets.token_urlsafe(18)
            e.note = '模拟接口状态未知，账户已锁定'
            self._log(e.note)
        elif action == 'reconcile':
            outcome = request.get('outcome')
            if not self.blocked or outcome not in ('filled', 'canceled'):
                raise ValueError('请核实故障演练的终态')
            record['outcome'] = outcome
            if e.pending:
                self.signals[-1]['status'] = '已移除 · 故障核对'
            e.pause_entries()
            self.blocked = False
            self.session = secrets.token_urlsafe(18)
            label = '已成交' if outcome == 'filled' else '已撤销'
            e.note = f'演练核对为{label}，未补记成交或重发委托，开仓已冻结'
            self._log(e.note)
        elif action == 'manual':
            value = request.get('manual')
            if type(value) is not bool:
                raise ValueError('请选择自动或人工确认')
            record['manual'] = value
            if value and not e.manual and e.pending and not e.waiting:
                e.pending['approved'] = False
                self.signals[-1].update(approved=False, status='待确认')
                e.note = '已接管 · 等待确认'
                self._resume, self.running = self.running, False
            e.manual = value
            self._log('切换至手动确认' if value else '后续信号切换至自动模拟')
        elif action in ('accept', 'skip'):
            if not e.waiting or request.get('signal') != e.pending['signal']:
                raise ValueError('信号已变化，请刷新后核对')
            record['signal'] = e.pending['signal']
            e.decide(action == 'accept')
            self.signals[-1].update(approved=action == 'accept', status='已确认' if e.pending else '已跳过')
            self._log(e.note)
            if self._resume:
                self._play()
            self._resume = False
        elif action in ('freeze', 'flatten'):
            if action == 'flatten':
                if not e.position or any(request.get(k) != e.position[k] for k in ('opened', 'symbol')):
                    raise ValueError('持仓已变化，请刷新后核对')
                record.update(opened=e.position['opened'], symbol=e.position['symbol'])
                e.exit_next = e.exit_next or '手动平仓'
            if e.pending:
                self.signals[-1]['status'] = '已取消'
            e.pause_entries()
            if action == 'flatten':
                e.note = '已冻结开仓，下根开盘模拟平仓'
            self._log(e.note)
            if self._resume:
                self._play()
            self._resume = False
        elif action == 'unfreeze':
            automatic = e.halted or e.daily_halt
            if e.exit_next or (automatic and not (e.frozen and hasattr(e, 'recovery'))):
                raise ValueError('熔断或平仓排队期间无法恢复开仓')
            e.frozen = False
            e.note = '已解除手动冻结，自动风控仍生效' if automatic else '已允许新开仓'
            self._log(e.note)
        else:
            raise ValueError('不支持的模拟指令')
        self._journal.append((e.index, record))

    def command(self, request):
        with self.lock:
            if self._closed or self.error:
                raise ValueError(self.error or '模拟服务已关闭')
            if type(request) is not dict or request.get('session') != self.session:
                raise ValueError('模拟账户已变化，请刷新后核对')
            action, e = request.get('action'), self.engine
            if self.blocked and action != 'reconcile':
                raise ValueError('模拟接口状态未知，请先核对终态')
            if action == 'reset':
                if self.running or e.waiting:
                    raise ValueError('请先暂停任务并处理待确认信号')
                self._initialize(request)
            elif action == 'pause':
                self.running = self._resume = False
                self._log('手动暂停')
            elif action == 'speed':
                self.speed = _speed(request.get('speed'))
                if self.running:
                    self._play()
            elif e.done:
                raise ValueError('回放已完成，请新建模拟')
            elif action in ('play', 'step', 'next'):
                if e.waiting:
                    raise ValueError('请先处理待确认信号')
                if action == 'play':
                    if self.running:
                        return
                    self._play()
                    self._log('继续模拟')
                else:
                    if self.running:
                        raise ValueError('请先暂停再单步或快进')
                    count = len(e.events)
                    try:
                        for _ in range(1 if action == 'step' else BARS):
                            if not self._step() or e.waiting or len(e.events) != count:
                                break
                    except Exception as exc:
                        self._fail(exc)
                        raise ValueError(self.error) from exc
            else:
                self._intervene(request)
            try:
                self._save()
            except Exception as exc:
                self._fail(exc)
                raise ValueError(self.error) from exc
            self._condition.notify_all()

    def _clock(self):
        while True:
            with self.lock:
                if self._closed:
                    return
                if not self.running:
                    self._condition.wait()
                    continue
                # Coalesce fast ticks. Bound work per lock acquisition and skip
                # elapsed time after sleeps, rather than filling in unseen hours.
                batch = max(1, self.speed // 40)
                due = self._deadline + (batch - 1) / self.speed
                delay = due - monotonic()
                if delay > 0:
                    self._condition.wait(delay)
                    continue
                try:
                    for _ in range(batch):
                        if not self.running or not self._step():
                            break
                    self._save()
                    self._deadline = max(self._deadline + batch / self.speed, monotonic())
                except Exception as exc:
                    self._fail(exc)
