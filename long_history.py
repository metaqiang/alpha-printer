"""Ten-year research panel. Read only the fixed local six-stock extension.

The header holds symbol order and the archive's full-session calendar. The
payload starts 20 sessions before START, in day, symbol, bar, OHLCV order.
It includes the 20 common dates so the join can be verified on every load.
"""

from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import file_digest, sha256
import json
from math import isnan
from struct import Struct
from threading import Lock

from engine import BARS, ROOT, WARM
from marketdata import BAR, ET
import opening_flow as flow

START = '2016-10-03'
PREFIX = ROOT / 'data/long/early.bin'
PREFIX_HASH = '2311da6dcbd9c3ea4f73ad758dc72465796bc9875e051c533dc0696e8085b94e'
FINGERPRINT = sha256((PREFIX_HASH + flow.SNAPSHOT).encode('ascii')).hexdigest()
_ROW = Struct('<5d')
_lock = Lock()


@lru_cache(maxsize=32)
def _digest(path, version):
    # Recheck only changed files on setup requests. The loaders independently
    # verify the actual bytes again before using any bar in the simulation.
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def _matches(path, expected):
    info = path.stat()
    return _digest(path, (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)) == expected


def available():
    """Don't offer this extension for a custom or missing local snapshot."""
    try:
        if not PREFIX.is_file():
            return False
        raw = (flow.DIRECTORY / 'manifest.json').read_bytes()
        if sha256(raw).hexdigest() != flow.SNAPSHOT:
            return False
        return _matches(PREFIX, PREFIX_HASH) and all(
            _matches(flow.DIRECTORY / (s + '.csv'), info['sha256'])
            for s, info in json.loads(raw)['symbols'].items()
        )
    except OSError:
        return False


def _non_full(calendar):
    # Calendar is independently pinned by early6, not inferred from bar counts.
    days = set(calendar)
    start = date(2016, 1, 1)
    weekdays = (start + timedelta(days=i) for i in range((date(2020, 1, 1) - start).days))
    return {d.isoformat() for d in weekdays if d.weekday() < 5 and d.isoformat() not in days}


class LongPanel(flow.OpeningPanel):
    def __init__(self, data, calendar):
        super().__init__(data)
        self.default_symbols = flow.DEFAULT
        self.fingerprint = FINGERPRINT
        self.non_full_days = _non_full(calendar)
        # Only observations available at 10:00 can invalidate today's opening.
        # Full sessions, including skipped and interrupted days, stay in the NAV.
        self.skipped = set()
        for i, day in enumerate(self.days):
            if any(row[5] is None for s in self.symbols for row in self.data[s][day][:6]):
                self.skipped.update(self.days[max(WARM, i) : i + WARM + 1])
            if WARM <= i + 1 < len(self.days) and any(
                self.data[s][day][-1][4] is None for s in self.symbols
            ):
                self.skipped.add(self.days[i + 1])

    def refs(self, d):
        if self.days[d] in self.skipped:
            return {}
        return super().refs(d)


def _decode(raw, recent):
    if recent.fingerprint != flow.SNAPSHOT or sha256(raw).hexdigest() != PREFIX_HASH:
        raise ValueError('十年行情校验失败，请检查本机历史快照')
    offset = raw.index(b'\n')
    symbols, calendar = json.loads(raw[:offset])
    early = calendar[calendar.index(START) - WARM :]
    if tuple(symbols) != flow.DEFAULT or early[-WARM:] != recent.days[:WARM]:
        raise ValueError('十年行情的股票或交易日不一致')
    rows = _ROW.iter_unpack(memoryview(raw)[offset + 1 :])
    data = {s: {} for s in symbols}
    for day in early:
        opening = datetime.fromisoformat(day + 'T09:30').replace(tzinfo=ET)
        clock = [opening + k * BAR for k in range(BARS)]
        for s in symbols:
            bars = []
            for stamp in clock:
                values = next(rows)
                if isnan(values[0]):
                    values = (None,) * 5
                bars.append((stamp, *values))
            if day in recent.data[s]:
                if bars != recent.data[s][day]:
                    raise ValueError(f'{s} {day} 历史快照重叠行情不一致')
            else:
                data[s][day] = bars
    if next(rows, None) is not None:
        raise ValueError('十年行情长度不一致')
    for s in symbols:
        data[s].update(recent.data[s])
    return LongPanel(data, calendar)


@lru_cache(maxsize=1)
def _load(recent):
    try:
        return _decode(PREFIX.read_bytes(), recent)
    except OSError as exc:
        raise ValueError('本机未接入十年行情') from exc


def panel():
    # The backend primer and a user opening the page may race on cold start.
    with _lock:
        return _load(flow.panel())
