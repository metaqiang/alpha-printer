"""Real-time US equity market data feed (quotes, 5-minute OHLCV bars, and recent panel).

Uses real US exchange data only (CNBC real-time quote service and adjusted 5-minute
bar service) with Python standard-library HTTPS clients. No synthetic or simulated
prices are ever generated.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from math import isfinite
from threading import RLock
from time import monotonic
from urllib.parse import quote as urlquote
from urllib.request import Request, urlopen

from engine import BARS, NAMES, WARM
from marketdata import BAR, ET, NON_FULL_DAYS
import opening_flow as flow

_UA = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
_QUOTE_URL = (
    'https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol'
    '?symbols={symbols}&output=json'
)
_BARS_URL = (
    'https://ts-api.cnbc.com/harmony/app/bars/{symbol}/5M/{start}/{end}/adjusted/EST5EDT.json'
)
_MAX_BYTES = 16 * 1024 * 1024
_TIMEOUT = 15
_MAX_WORKERS = 6

# Cache completed historical sessions (strictly prior to today) by (symbol, today_iso, lookback_days).
_HISTORY_LOCK = RLock()
_HISTORY_CACHE: dict[tuple[str, str, int], tuple[float, dict[str, list[tuple]]]] = {}
_HISTORY_TTL = 1800.0  # 30 min; cleared automatically on NY date rollover

_PANEL_LOCK = RLock()
_PANEL_CACHE: dict[tuple[tuple[str, ...], str], tuple[float, flow.OpeningPanel]] = {}
_PANEL_TTL = 900.0  # 15 min


class LiveFeedError(RuntimeError):
    """Raised when real-time market data cannot be retrieved or verified."""


def _now() -> datetime:
    return datetime.now(ET)


def is_full_trading_day(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    return day.strftime('%m%d') not in NON_FULL_DAYS.get(day.year, ())


def recent_full_days(before_day: date, count: int) -> list[date]:
    """Return `count` most recent full trading days strictly before `before_day`, oldest first."""
    out: list[date] = []
    cursor = before_day
    while len(out) < count:
        cursor -= timedelta(days=1)
        if is_full_trading_day(cursor):
            out.append(cursor)
    return out[::-1]


def next_full_trading_day(after_day: date) -> date:
    cursor = after_day + timedelta(days=1)
    while not is_full_trading_day(cursor):
        cursor += timedelta(days=1)
    return cursor


def _validate_symbol(symbol: str) -> str:
    if not isinstance(symbol, str) or symbol not in NAMES:
        raise ValueError(f'不支持的美股代码: {symbol!r}')
    return symbol


def _http_json(url: str, timeout: float = _TIMEOUT) -> dict:
    req = Request(url, headers={'User-Agent': _UA, 'Accept': 'application/json'})
    try:
        with urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise LiveFeedError(f'行情接口返回异常状态 ({resp.status})')
            raw = resp.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise LiveFeedError('行情响应过大，已中止解析')
            return json.loads(raw)
    except LiveFeedError:
        raise
    except Exception as exc:
        raise LiveFeedError(f'实时行情获取失败：{type(exc).__name__}') from exc


def _float_field(value, *, positive: bool = False) -> float | None:
    if value is None or value == '':
        return None
    try:
        if isinstance(value, str):
            value = value.replace(',', '').replace('%', '').strip()
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(num):
        return None
    if positive and num <= 0:
        return None
    return num


def _parse_quote_time(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return ''
    try:
        dt = datetime.fromisoformat(raw).astimezone(ET)
        return dt.strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        return raw[:19]


def parse_quotes(payload: dict, symbols: list[str] | tuple[str, ...]) -> dict[str, dict]:
    """Parse batched CNBC quote payload into validated real-time quote dicts."""
    root = payload.get('FormattedQuoteResult', {}) if isinstance(payload, dict) else {}
    rows = root.get('FormattedQuote')
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise LiveFeedError('实时报价响应结构无效')
    wanted = set(symbols)
    result: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        sym = row.get('symbol')
        if sym not in wanted:
            continue
        price = _float_field(row.get('last'), positive=True)
        prev = _float_field(row.get('previous_day_closing'), positive=True)
        if price is None:
            continue
        change = _float_field(row.get('change'))
        if change is None and prev is not None:
            change = price - prev
        change_pct = None
        raw_pct = _float_field(row.get('change_pct'))
        if raw_pct is not None:
            change_pct = raw_pct / 100.0
        elif prev is not None and prev > 0:
            change_pct = price / prev - 1.0
        result[sym] = dict(
            symbol=sym,
            price=price,
            open=_float_field(row.get('open'), positive=True),
            high=_float_field(row.get('high'), positive=True),
            low=_float_field(row.get('low'), positive=True),
            previousClose=prev,
            change=change,
            changePct=change_pct,
            volume=_float_field(row.get('volume')),
            marketState=str(row.get('curmktstatus') or ''),
            quoteTime=_parse_quote_time(row.get('last_time')),
            exchange=str(row.get('exchange') or ''),
            source='CNBC 实时行情',
        )
    missing = [s for s in symbols if s not in result]
    if missing:
        raise LiveFeedError(f"缺少实时报价：{', '.join(missing)}")
    return result


def fetch_quotes(symbols: list[str] | tuple[str, ...]) -> dict[str, dict]:
    """Fetch batched real-time US equity quotes for all requested symbols."""
    cleaned = [_validate_symbol(s) for s in symbols]
    if not cleaned:
        raise ValueError('请至少指定一只美股代码')
    joined = '|'.join(urlquote(s, safe='') for s in cleaned)
    payload = _http_json(_QUOTE_URL.format(symbols=joined), timeout=10)
    return parse_quotes(payload, cleaned)


def parse_bars(
    payload: dict,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, list[tuple]], dict[str, tuple]]:
    """Parse CNBC 5M bars into regular-session completed bars and forming bars.

    Returns:
      - sessions: {YYYY-MM-DD: [(dt_et, open, high, low, close, volume), ...]}
        containing ONLY completed regular-session 5-minute bars (09:30–15:55 ET).
      - forming: {YYYY-MM-DD: (dt_et, open, high, low, close, volume)}
        for any currently in-progress 5-minute regular-session bar (dt <= now < dt + 5m).
    """
    now = now or _now()
    bar_data = payload.get('barData') if isinstance(payload, dict) else None
    raw_bars = bar_data.get('priceBars') if isinstance(bar_data, dict) else None
    if not isinstance(raw_bars, list):
        raise LiveFeedError('5 分钟历史 K 线响应结构无效')

    completed_by_day: dict[str, dict[datetime, tuple]] = {}
    forming: dict[str, tuple] = {}
    for row in raw_bars:
        if not isinstance(row, dict):
            continue
        millis = row.get('tradeTimeinMills')
        if type(millis) not in (int, float) or not isfinite(millis):
            continue
        dt = datetime.fromtimestamp(millis / 1000.0, ET)
        if not (time(9, 30) <= dt.time() < time(16, 0)):
            continue
        if dt.minute % 5 or dt.second or dt.microsecond:
            continue
        o = _float_field(row.get('open'), positive=True)
        h = _float_field(row.get('high'), positive=True)
        low = _float_field(row.get('low'), positive=True)
        c = _float_field(row.get('close'), positive=True)
        v = _float_field(row.get('volume'))
        if None in (o, h, low, c, v) or v < 0:
            continue
        if not (0 < low <= min(o, c) <= max(o, c) <= h):
            continue
        day = dt.date().isoformat()
        bar = (dt, o, h, low, c, v)
        if dt + BAR <= now:
            if v > 0:
                completed_by_day.setdefault(day, {})[dt] = bar
        elif dt <= now:
            forming[day] = bar

    sessions = {
        day: [slot_map[k] for k in sorted(slot_map)]
        for day, slot_map in sorted(completed_by_day.items())
    }
    return sessions, forming


def fetch_symbol_bars(
    symbol: str,
    start_day: date,
    end_day: date,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, list[tuple]], dict[str, tuple]]:
    symbol = _validate_symbol(symbol)
    start_str = start_day.strftime('%Y%m%d000000')
    end_str = end_day.strftime('%Y%m%d235959')
    url = _BARS_URL.format(symbol=urlquote(symbol, safe=''), start=start_str, end=end_str)
    payload = _http_json(url, timeout=_TIMEOUT)
    return parse_bars(payload, now=now)


def _complete_full_sessions(sessions: dict[str, list[tuple]], before_day: str | None = None) -> dict[str, list[tuple]]:
    """Keep only complete 78-bar regular full trading days (exact 09:30–15:55 grid)."""
    out: dict[str, list[tuple]] = {}
    for day, bars in sorted(sessions.items()):
        if before_day is not None and day >= before_day:
            continue
        d = date.fromisoformat(day)
        if not is_full_trading_day(d) or len(bars) != BARS:
            continue
        start_dt = datetime.combine(d, time(9, 30), ET)
        if all(b[0] == start_dt + i * BAR and b[5] > 0 for i, b in enumerate(bars)):
            out[day] = bars
    return out


def fetch_market_bundle(
    symbols: list[str] | tuple[str, ...],
    *,
    lookback_calendar_days: int = 55,
    force_history: bool = False,
    now: datetime | None = None,
) -> dict:
    """Fetch synchronized real-time quotes, today's live 5m bars, and >=20 prior full sessions.

    Prior completed days are cached in memory per NY trading day so routine live
    refreshes only fetch today's 5m bars plus one batched real-time quote request.
    """
    now = now or _now()
    cleaned = tuple(_validate_symbol(s) for s in symbols)
    if not cleaned:
        raise ValueError('请至少选择一只美股')
    today = now.date()
    today_iso = today.isoformat()
    start_day = today - timedelta(days=lookback_calendar_days)

    cached_history: dict[str, dict[str, list[tuple]]] = {}
    need_history: list[str] = []
    if not force_history:
        ts_now = monotonic()
        with _HISTORY_LOCK:
            for s in cleaned:
                hit = _HISTORY_CACHE.get((s, today_iso, lookback_calendar_days))
                if hit and ts_now - hit[0] < _HISTORY_TTL:
                    cached_history[s] = hit[1]
                else:
                    need_history.append(s)
    else:
        need_history = list(cleaned)

    today_sessions: dict[str, list[tuple]] = {s: [] for s in cleaned}
    forming_today: dict[str, tuple | None] = {s: None for s in cleaned}
    need_today_only = [s for s in cleaned if s not in need_history]

    def load_full(sym: str):
        sessions, forming = fetch_symbol_bars(sym, start_day, today, now=now)
        prior = _complete_full_sessions(sessions, before_day=today_iso)
        return sym, prior, sessions.get(today_iso, []), forming.get(today_iso)

    def load_today(sym: str):
        # Fetch a 2-day window to guarantee today's full prefix regardless of UTC rollover.
        sessions, forming = fetch_symbol_bars(sym, today - timedelta(days=1), today, now=now)
        return sym, sessions.get(today_iso, []), forming.get(today_iso)

    with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(cleaned) + 1)) as pool:
        quote_fut = pool.submit(fetch_quotes, cleaned)
        full_futs = [pool.submit(load_full, s) for s in need_history]
        today_futs = [pool.submit(load_today, s) for s in need_today_only]

        quotes = quote_fut.result()
        ts_now = monotonic()
        for fut in full_futs:
            sym, prior, tbars, fbar = fut.result()
            cached_history[sym] = prior
            today_sessions[sym] = tbars
            forming_today[sym] = fbar
            with _HISTORY_LOCK:
                _HISTORY_CACHE[(sym, today_iso, lookback_calendar_days)] = (ts_now, prior)
        for fut in today_futs:
            sym, tbars, fbar = fut.result()
            today_sessions[sym] = tbars
            forming_today[sym] = fbar

    # Also check if today itself has finished all 78 bars (after 16:00 ET on a full trading day).
    today_complete = is_full_trading_day(today) and all(
        len(today_sessions[s]) == BARS
        and all(
            today_sessions[s][i][0] == datetime.combine(today, time(9, 30), ET) + i * BAR
            and today_sessions[s][i][5] > 0
            for i in range(BARS)
        )
        for s in cleaned
    )

    common_prior = sorted(set.intersection(*(set(cached_history[s]) for s in cleaned)))
    if len(common_prior) < WARM:
        raise LiveFeedError(
            f'历史完整交易日不足 {WARM} 天（当前仅 {len(common_prior)} 天），无法可靠计算开盘基准'
        )

    return dict(
        fetchedAt=now.strftime('%Y-%m-%d %H:%M:%S'),
        today=today_iso,
        todayIsFullDay=is_full_trading_day(today),
        todayComplete=today_complete,
        symbols=cleaned,
        quotes=quotes,
        history=cached_history,
        commonPriorDays=common_prior,
        todayBars=today_sessions,
        formingBars=forming_today,
        source='CNBC 实时美股行情',
    )


def load_recent_panel(
    symbols: list[str] | tuple[str, ...] | None = None,
    *,
    lookback_calendar_days: int = 110,
    force: bool = False,
    now: datetime | None = None,
) -> flow.OpeningPanel:
    """Build a real-data OpeningPanel from recent CNBC 5-minute bars up to the latest full close."""
    now = now or _now()
    cleaned = tuple(sorted(_validate_symbol(s) for s in (symbols or flow.AVAILABLE)))
    today = now.date()
    today_iso = today.isoformat()
    cache_key = (cleaned, today_iso)
    if not force:
        with _PANEL_LOCK:
            hit = _PANEL_CACHE.get(cache_key)
            if hit and monotonic() - hit[0] < _PANEL_TTL:
                return hit[1]

    start_day = today - timedelta(days=lookback_calendar_days)
    # Include today only if 16:00 ET regular session has finished; otherwise end yesterday.
    end_day = today if now.time() >= time(16, 0) else today - timedelta(days=1)

    def load_one(sym: str):
        sessions, _ = fetch_symbol_bars(sym, start_day, end_day, now=now)
        return sym, _complete_full_sessions(sessions)

    data: dict[str, dict[str, list[tuple]]] = {}
    with ThreadPoolExecutor(max_workers=min(_MAX_WORKERS, len(cleaned))) as pool:
        for sym, sessions in pool.map(load_one, cleaned):
            data[sym] = sessions

    panel = flow.OpeningPanel(data)
    panel.default_symbols = tuple(s for s in flow.DEFAULT if s in panel.symbols) or panel.symbols
    digest_input = json.dumps(
        dict(source='cnbc-live', symbols=list(panel.symbols), days=panel.days),
        separators=(',', ':'),
    ).encode()
    panel.fingerprint = sha256(digest_input).hexdigest()
    with _PANEL_LOCK:
        _PANEL_CACHE[cache_key] = (monotonic(), panel)
    return panel


def clear_caches():
    with _HISTORY_LOCK:
        _HISTORY_CACHE.clear()
    with _PANEL_LOCK:
        _PANEL_CACHE.clear()
