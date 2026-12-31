"""A single, opt-in, in-memory Schwab chart watcher per local server."""

from copy import deepcopy
from datetime import datetime, time, timedelta
from threading import Condition, Thread
from time import monotonic

from engine import NAMES
from marketdata import ET, NON_FULL_DAYS
import schwab

_SECONDS = 60
_OPEN = time(9, 30)
_CLOSE = time(16)


def _now():
    return datetime.now(ET)


class Monitor:
    """No network on construction or status. Only explicit start enables reads."""

    def __init__(self):
        self._cv = Condition()
        self._closed = False
        self._generation = 0
        self._clear()
        self._worker = Thread(target=self._loop, name="schwab-watch", daemon=True)
        self._worker.start()

    def _clear(self):
        self._generation += 1
        self._active = False
        self._day = self._updated = self._error = ""
        self._symbols = ()
        self._results = {}
        self._due = 0.0

    def _expire(self, now):
        if self._day and self._day != now.date().isoformat():
            self._clear()

    def command(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or payload.get("action") not in ("start", "stop", "status"):
            raise ValueError("不支持的跟踪操作")
        action = payload["action"]
        with self._cv:
            if self._closed:
                raise ValueError("跟踪服务已关闭")
            now = _now()
            self._expire(now)
            if action == "start":
                if self._active:
                    raise ValueError("嘉信跟踪已在运行，请先停止原任务")
                symbols = payload.get("symbols")
                if (
                    not isinstance(symbols, list)
                    or not 1 <= len(symbols) <= 4
                    or any(not isinstance(s, str) or s not in NAMES for s in symbols)
                    or len(set(symbols)) != len(symbols)
                ):
                    raise ValueError("请选择 1 至 4 只不同的白名单美股")
                if not schwab.configured():
                    raise ValueError("嘉信只读凭据未配置")
                if (
                    now.weekday() >= 5
                    or now.year not in NON_FULL_DAYS
                    or now.strftime("%m%d") in NON_FULL_DAYS[now.year]
                    or not _OPEN <= now.time() < _CLOSE
                ):
                    raise ValueError("仅在已收录的完整交易日纽约 09:30–16:00 可启动跟踪")
                self._clear()
                self._active = True
                self._day = now.date().isoformat()
                self._symbols = tuple(symbols)
                self._cv.notify_all()
            elif action == "stop":
                self._clear()
                self._cv.notify_all()
            return dict(
                active=self._active,
                day=self._day,
                symbols=list(self._symbols),
                updated=self._updated,
                error=self._error,
                results=deepcopy(self._results),
            )

    def close(self):
        with self._cv:
            self._closed = True
            self._clear()
            self._cv.notify_all()
        self._worker.join(timeout=12)

    def _loop(self):
        while True:
            with self._cv:
                if self._closed:
                    return
                now = _now()
                self._expire(now)
                if not self._active:
                    # Drop stopped/error snapshots even if no tab is open.
                    midnight = datetime.combine(now.date() + timedelta(days=1), time(), ET)
                    self._cv.wait(min(60, (midnight - now).total_seconds()) if self._day else None)
                    continue
                close = datetime.combine(now.date(), _CLOSE, ET)
                delay = min(self._due - monotonic(), (close - now).total_seconds())
                if delay > 0:
                    self._cv.wait(delay)
                    continue
                self._due = monotonic() + _SECONDS
                batch = self._generation, self._symbols, self._day, now >= close
            self._refresh(*batch)

    def _refresh(self, generation, symbols, day, final):
        # No lock held over network I/O. After a stop/restart, discard any
        # in-flight response and never publish an old batch into the new run.
        results = {}
        for symbol in symbols:
            with self._cv:
                self._expire(_now())
                if generation != self._generation:
                    return
            try:
                results[symbol] = schwab.read_day(symbol, day)
            except Exception:
                with self._cv:
                    self._expire(_now())
                    if generation == self._generation:
                        self._active = False
                        self._error = "跟踪已停止，请核对嘉信授权和连接，数据可能已过期"
                return
        with self._cv:
            now = _now()
            self._expire(now)
            if generation == self._generation:
                self._updated = now.strftime("%Y-%m-%d %H:%M:%S")
                self._results = results
                if final:
                    self._active = False
