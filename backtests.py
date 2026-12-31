"""Stateless range backtests for the historical research view.

An independent account is started with the requested capital on the first
whole session in the selection. Prior sessions supply features only. Nothing
in this module reads or changes the forward account or the broker.
"""

from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, timedelta
from functools import lru_cache
from hashlib import sha256
import json
from math import isclose, sqrt
from statistics import mean, stdev
from itertools import groupby

from engine import BARS, ROOT, WARM, Settings, metrics
from research import DATASETS, panel
from marketdata import NON_FULL_DAYS
import strategies
import opening_flow as flow
import long_history
import livefeed

LIVE_KEY = 'live'


# NYSE Group's 2020–22 and 2022–24 calendars, including the revised
# Juneteenth closure. Only for classifying gaps in historical reports.
_NON_FULL = {
    2020: '0101 0120 0217 0410 0525 0703 0907 1126 1127 1224 1225'.split(),
    2021: '0101 0118 0215 0402 0531 0705 0906 1125 1126 1224'.split(),
    2022: '0117 0221 0415 0530 0620 0704 0905 1124 1125 1226'.split(),
    2023: '0102 0116 0220 0407 0529 0619 0703 0704 0904 1123 1124 1225'.split(),
    **NON_FULL_DAYS,
}


def _date(text):
    if isinstance(text, str):
        try:
            if date.fromisoformat(text).isoformat() == text:
                return text
        except ValueError:
            pass
    raise ValueError('日期请使用 YYYY-MM-DD 格式')


def _tape(key, start=None, *, extended=True):
    if key == flow.KEY:
        recent = flow.panel()
        if (extended and getattr(recent, 'fingerprint', None) == flow.SNAPSHOT
                and (start is None or _date(start) < recent.days[WARM])
                and long_history.PREFIX.is_file()):
            return long_history.panel()
        return recent
    if key == LIVE_KEY:
        return livefeed.load_recent_panel()
    if not isinstance(key, str) or key not in DATASETS:
        raise ValueError('请选择已导入的行情样本')
    return panel(key)


def sync_live():
    """Force refresh of the live recent real-market backtest panel."""
    _details.cache_clear()
    _stress.cache_clear()
    return livefeed.load_recent_panel(force=True)


def description(key):
    if key == flow.KEY:
        return "真实历史行情 · Alpaca SIP 美股复权 5 分钟线"
    if key == LIVE_KEY:
        return "真实近期行情 · CNBC 美股复权 5 分钟线（同步至最近收盘日）"
    if key == 'recent':
        return (
            'Alpaca SIP 分钟聚合 · 美股复权 · 截至 2026-09-30，按四股共同完整交易日对齐，排除提前收市日。'
        )
    return DATASETS[key][2]


def options(key):
    """Dates after the feature warm-up. Endpoints and split dates are inclusive."""
    tape = _tape(key)
    dates = tape.days
    extended = isinstance(tape, long_history.LongPanel)
    recent = flow.panel() if extended else tape
    confirm = WARM + int((len(recent.days) - WARM) * 0.8)
    opening_mode = key in (flow.KEY, LIVE_KEY)
    return dict(
        key=key,
        days=dates[WARM:],
        symbols=list(recent.symbols),
        longSymbols=list(tape.symbols) if extended else None,
        recentStart=recent.days[WARM],
        defaults=list(getattr(tape, 'default_symbols', tape.symbols)),
        published=key == flow.KEY and getattr(recent, 'fingerprint', None) == flow.SNAPSHOT,
        syncable=key == LIVE_KEY,
        start=dates[tape.split],
        end=dates[-1],
        split=dates[tape.split],
        confirm=recent.days[confirm],
        note=description(key),
        models={flow.MODEL: flow.NAME} if opening_mode else dict(strategies.MODELS),
        details={} if opening_mode else dict(strategies.DETAILS),
        default=flow.MODEL if opening_mode else strategies.DEFAULT,
    )


def bars(key, symbol, day):
    """One common historical regular session. Bar timestamps denote opens."""
    day = _date(day)
    tape = _tape(key, day)
    if not isinstance(symbol, str) or symbol not in tape.symbols:
        raise ValueError('所选股票不在该样本中')
    i = bisect_left(tape.days, day)
    if i < WARM or i == len(tape.days) or tape.days[i] != day:
        raise ValueError('请选择预热之后的共同完整交易日')
    session = tape.data[symbol][day]
    if any(r[1] is None for r in session):
        raise ValueError('当天部分五分钟行情缺失，未插值，无法显示完整分时图')
    return [[r[0].strftime('%Y-%m-%d %H:%M'), *r[1:]] for r in session]


def _config(raw, tape):
    if not isinstance(raw, dict) or not isinstance(raw.get('symbols', []), list):
        raise ValueError('参数应为对象，股票范围应为代码数组')
    try:
        factory = flow.FlowSettings if isinstance(tape, flow.OpeningPanel) else Settings
        cfg = factory(**{**raw, 'symbols': tuple(raw.get('symbols', []))})
    except (TypeError, OverflowError) as exc:
        raise ValueError('回测参数不正确') from exc
    if len(set(cfg.symbols)) != len(cfg.symbols):
        raise ValueError('请勿重复选择股票')
    if not set(cfg.symbols).issubset(tape.symbols):
        raise ValueError('行情样本未包含所选的全部股票')
    return cfg


def _limits(tape, start, end):
    dates = tape.days
    if _date(start) > _date(end):
        raise ValueError('开始日期不能晚于结束日期')
    if start < dates[WARM] or end > dates[-1]:
        raise ValueError(f'可回测范围为 {dates[WARM]} 至 {dates[-1]}，此前 {WARM} 日用于预热')
    left, right = bisect_left(dates, start), bisect_right(dates, end)
    if left >= right:
        raise ValueError('区间内没有共同完整交易日，请扩大范围')
    return left, right


def _replay(engine):
    """Collect signal and execution records separately, including rejected limits."""
    if hasattr(engine, 'quotes'):
        engine.quotes = False
    signals, impacts = [], []
    while engine.step():
        if engine.pending and engine.pending['signal'] == engine.clock:
            p = engine.pending
            signals.append(dict(**p, at=p['signal'], price=p['reference']))
        if engine.index % BARS == 0:
            impacts.append(engine.slippage)
    if not engine.done or engine.position or engine.pending:
        raise ValueError('回测未能在日内平仓，未生成不完整报告')
    return signals, impacts


def _new_position(symbol):
    return dict(
        symbol=symbol,
        first=None,
        last=None,
        trades=0,
        bought=0,
        sold=0,
        peakQty=0,
        closeQty=0,
        pnl=0.0,
        fees=0.0,
        wins=0,
        long=0,
        short=0,
    )


def _reconcile(engine, impacts):
    """Reconstruct signed intraday inventories from actual fill order.

    Entry and exit can share a timestamp. Counting only positions at completed
    bars would lose those round trips. Aggregate position counts are meaningful
    because the engine permits just one open stock at a time.
    """
    universe = engine.cfg.symbols or engine.tape.symbols
    totals = {
        s: dict(
            symbol=s,
            trades=0,
            wins=0,
            active=0,
            pnl=0.0,
            fees=0.0,
            peakQty=0,
            closeQty=0,
            bought=0,
            sold=0,
            long=0,
            short=0,
        )
        for s in universe
    }
    days = []
    previous, paid, cursor = engine.cfg.capital, 0.0, 0
    for snapshot, impact in zip(engine.daily, impacts, strict=True):
        day = snapshot['day']
        stocks = {s: _new_position(s) for s in universe}
        while cursor < len(engine.events) and engine.events[cursor]['at'][:10] == day:
            event = engine.events[cursor]
            cursor += 1
            row = stocks[event['symbol']]
            action, qty = event['action'], event['qty']
            if action in ('买入', '回补'):
                row['bought'] += qty
                row['closeQty'] += qty
            elif action in ('卖出', '卖空'):
                row['sold'] += qty
                row['closeQty'] -= qty
            else:
                raise ValueError('无法识别的成交方向')
            row['peakQty'] = max(row['peakQty'], abs(row['closeQty']))
            row['fees'] += event['cost']
            if event['pnl'] is None:
                row['first'] = row['first'] or event['at']
                row['long' if action == '买入' else 'short'] += qty
            else:
                row['last'] = event['at']
                row['pnl'] += event['pnl']
                row['wins'] += int(event['pnl'] > 0)
                row['trades'] += 1
        for symbol, row in stocks.items():
            if row['closeQty']:
                raise ValueError(f'{day} {symbol} 日终股数未归零')
            info = totals[symbol]
            for field in ('trades', 'wins', 'pnl', 'fees', 'bought', 'sold', 'long', 'short'):
                info[field] += row[field]
            info['peakQty'] = max(info['peakQty'], row['peakQty'])
            info['active'] += int(row['trades'] > 0)
        pnl = snapshot['nav'] - previous
        if not isclose(sum(row['pnl'] for row in stocks.values()), pnl, abs_tol=1e-6):
            raise ValueError(f'{day} 分股损益与组合净值变动不符')
        days.append(
            dict(
                **snapshot,
                openNav=previous,
                pnl=pnl,
                impact=impact - paid,
                peakQty=max(r['peakQty'] for r in stocks.values()),
                closeQty=sum(r['closeQty'] for r in stocks.values()),
                fees=sum(r['fees'] for r in stocks.values()),
                trades=sum(r['trades'] for r in stocks.values()),
                symbols=list(stocks.values()),
            )
        )
        previous, paid = snapshot['nav'], impact
    if (
        cursor != len(engine.events)
        or sum(s['trades'] for s in totals.values()) != len(engine.trades)
        or not isclose(sum(s['fees'] for s in totals.values()), engine.fees, abs_tol=1e-6)
    ):
        raise ValueError('成交记录与账本未能对齐')
    for row in totals.values():
        row['win'] = row['wins'] / row['trades'] if row['trades'] else None
        row['contribution'] = row['pnl'] / engine.cfg.capital
    return days, list(totals.values())


def _calendar(daily, start, end):
    # Session endpoints used for simulation and calendar endpoints used for
    # fourteen-day reporting differ when the user selects a Saturday or holiday.
    records = list(daily)
    if start < daily[0]['day']:
        records.insert(0, dict(day=start, ret=0.0))
    if end > daily[-1]['day']:
        records.append(dict(day=end, ret=0.0))
    return records


def _coverage(tape, start, end):
    left, right = date.fromisoformat(start), date.fromisoformat(end)
    available, partial = set(tape.days), set(tape.excluded)
    excluded, unverified, short_days, weekends = [], [], [], 0
    for n in range((right - left).days + 1):
        stamp = left + timedelta(days=n)
        day = stamp.isoformat()
        if day in available:
            continue
        if day in partial:
            excluded.append(day)
        elif stamp.weekday() >= 5:
            weekends += 1
        elif day in getattr(tape, 'non_full_days', ()) or stamp.strftime('%m%d') in _NON_FULL.get(stamp.year, ()):
            short_days.append(day)
        else:
            # Absence in all tickers does not establish a market holiday.
            unverified.append(day)
    coverage = dict(weekends=weekends, nonFullDays=short_days, excluded=excluded, unverified=unverified)
    if hasattr(tape, 'skipped'):
        coverage['skipped'] = sorted(day for day in tape.skipped if start <= day <= end)
    return coverage


def _windows(days, calendar, coverage):
    dates = [row['day'] for row in days]
    missing = sorted(coverage['excluded'] + coverage['unverified'])
    windows = []
    for row in strategies.weekly_windows(calendar):
        start = bisect_left(dates, row['start'])
        end = bisect_right(dates, row['end'])
        pnl = days[end - 1]['nav'] - days[start]['openNav'] if start < end else 0.0
        gaps = bisect_right(missing, row['end']) - bisect_left(missing, row['start'])
        windows.append(
            dict(
                **row,
                pnl=pnl,
                days=end - start,
                gaps=gaps,
                trades=sum(d['trades'] for d in days[start:end]),
            )
        )
    return windows


def annual_performance(engine):
    """Calendar-year performance of a continuous account including idle sessions.

    Only the drawdown peak resets on January 1. Include the prior close in the
    peak. Do not carry a prior-year high into this year's intraday drawdown.
    """
    rows = []
    opening = engine.cfg.capital
    path = iter(engine.curve)
    for year, group in groupby(engine.daily, key=lambda r: r['day'][:4]):
        days = list(group)
        peak, drawdown = opening, 0.0
        for day in days:
            for _ in range(BARS):
                stamp, nav, _ = next(path)
                if stamp[:10] != day['day']:
                    raise ValueError('年度净值与交易日不一致')
                peak = max(peak, nav)
                drawdown = max(drawdown, 1 - nav / peak)
        returns = [r['ret'] for r in days]
        vol = stdev(returns) if len(returns) > 1 else 0
        close = days[-1]['nav']
        rows.append(
            dict(
                year=int(year),
                start=days[0]['day'],
                end=days[-1]['day'],
                days=len(days),
                trades=sum(t['exited'].startswith(year) for t in engine.trades),
                pnl=close - opening,
                total=close / opening - 1,
                mdd=drawdown,
                sharpe=mean(returns) / vol * sqrt(252) if vol else None,
            )
        )
        opening = close
    return rows


def _anniversary(day, years=1):
    """A February 29 anniversary falls on February 28 in shorter years."""
    year = day.year + years
    try:
        return day.replace(year=year)
    except ValueError:
        return date(year, 2, 28)


def _cagr(total, start, end, coverage):
    """Whole anniversaries plus the elapsed fraction of the next calendar year."""
    if coverage['excluded'] or coverage['unverified'] or total < -1:
        return None
    first, stop = date.fromisoformat(start), date.fromisoformat(end) + timedelta(days=1)
    if _anniversary(first) > stop:
        return None
    whole = stop.year - first.year
    if _anniversary(first, whole) > stop:
        whole -= 1
    last = _anniversary(first, whole)
    following = _anniversary(first, whole + 1)
    elapsed = whole + (stop - last) / (following - last)
    return (1 + total) ** (1 / elapsed) - 1


def annual_targets(days, start, end, coverage):
    """Count full rolling and January–December years on one continuous NAV.

    Both use [start, anniversary) with the NAV immediately before each boundary.
    Weekends and idle sessions therefore stay invested in cash. Exclude any
    window with missing or unverified sessions, rather than assuming zero P&L.
    """
    threshold = 0.10
    calendar = dict(count=0, met=0, excluded=0)
    rolling = dict(**calendar, worst=None, worstStart=None, worstEnd=None)
    dates = [date.fromisoformat(d['day']) for d in days]
    nav = [days[0]['openNav'], *(d['nav'] for d in days)]
    missing = sorted(date.fromisoformat(d) for d in coverage['excluded'] + coverage['unverified'])
    step = timedelta(days=1)
    cursor, stop = date.fromisoformat(start), date.fromisoformat(end) + step
    while (after := _anniversary(cursor)) <= stop:
        left = bisect_left(dates, cursor)
        right = bisect_left(dates, after)
        gap = bisect_left(missing, cursor) != bisect_left(missing, after)
        valid = not gap and left < right and nav[left] > 0
        if valid:
            total = nav[right] / nav[left] - 1
            if rolling['worst'] is None or total < rolling['worst']:
                rolling.update(
                    worst=total, worstStart=cursor.isoformat(), worstEnd=(after - step).isoformat()
                )
        for group in (rolling, calendar) if (cursor.month, cursor.day) == (1, 1) else (rolling,):
            if valid:
                group['count'] += 1
                group['met'] += int(
                    total >= threshold or isclose(total, threshold, rel_tol=0, abs_tol=1e-12)
                )
            else:
                group['excluded'] += 1
        cursor += step
    for group in (calendar, rolling):
        group['rate'] = group['met'] / group['count'] if group['count'] else None
    return dict(threshold=threshold, calendar=calendar, rolling=rolling)


@lru_cache(maxsize=4)
def _details(tape, model, cfg, left, right):
    e = flow.make(model, tape, cfg, start=left, end=right)
    signals, impacts = _replay(e)
    days, symbols = _reconcile(e, impacts)
    return dict(
        model=model,
        config={**asdict(cfg), 'symbols': list(cfg.symbols)},
        start=tape.days[left],
        end=tape.days[right - 1],
        stats=dict(metrics(e), pauses=getattr(e, "pauses", 0), probes=getattr(e, "probes", 0)),
        years=annual_performance(e),
        days=days,
        symbols=symbols,
        trades=e.trades,
        events=e.events,
        signals=signals,
        rejections=e.rejections,
        points=[[tape.days[left] + ' 09:30', cfg.capital, 0.0], *e.curve],
    )


@lru_cache(maxsize=48)
def _stress(tape, model, cfg, left, right):
    engine = flow.make(model, tape, cfg, start=left, end=right)
    if hasattr(engine, 'quotes'):
        engine.quotes = False
    engine.run()
    return (
        dict(metrics(engine), pauses=getattr(engine, "pauses", 0), probes=getattr(engine, "probes", 0)),
        engine.daily,
    )


def _scenarios(base, tape, cfg, left, right, stress, start, end):
    def append(label, setting, result):
        rows.append(
            dict(
                label=label, slip=setting.slip, commission=setting.commission, delay=setting.delay, **result
            )
        )

    rows = []
    append('所选参数', cfg, dict(**base['stats'], weekly=base['weekly']))
    if stress:
        friction = replace(cfg, slip=min(100, cfg.slip * 2), commission=min(50, cfg.commission * 2))
        delay = min(2, cfg.delay + 1)
        fee_label = (
            '双倍滑点及佣金'
            if cfg.slip <= 50 and cfg.commission <= 25
            else f'滑点 {friction.slip:g} bp · 佣金 {friction.commission:g} USD'
        )
        variants = (
            (fee_label, friction),
            ('入场再延迟 5 分钟', replace(cfg, delay=delay)),
            (fee_label + ' + 再延迟 5 分钟', replace(friction, delay=delay)),
        )
        seen = {cfg}
        for label, variant in variants:
            if variant not in seen:
                stats, daily = _stress(tape, base['model'], variant, left, right)
                weekly = strategies.weekly_stats(_calendar(daily, start, end))
                append(label, variant, dict(**stats, weekly=weekly))
                seen.add(variant)
    return rows


def run(payload):
    return _run(payload, flow.MODEL)


def minute_plans(row):
    """The minute study has its own ledger. Bind its output to every original signal."""
    return dict(**row['config'], pauses=row['stats']['pauses'], days=[d['day'] for d in row['days']],
                start=row['start'], end=row['end'], signals=row['signals'],
                target=flow.RangeFlow.target_rate, steps=[[0.04, 0.5], [0.06, 0.25]])


def _network(row):
    path = ROOT / 'experiments/latency9.json'
    if not path.is_file() or row['start'] != long_history.START or row['end'] != '2026-09-30':
        return None
    raw = json.dumps(minute_plans(row), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    record = json.loads(path.read_text())
    if sha256(raw.encode()).hexdigest() != record['plansSha256']:
        return None
    return dict(results=record['results'], mixed=record['repeatedMixed'])


def replay_v8(payload):
    return _run(payload, flow.RELATIVE)


def replay_v7(payload):
    """Replay saved research without exposing the old model through HTTP."""
    return _run(payload, flow.FUSION)


def replay_v6(payload):
    """For archived research scripts only. The public handler accepts just the new model."""
    return _run(payload, flow.ADAPTIVE)


def _run(payload, opening_model):
    """Select all complete sessions inside the requested inclusive date range."""
    if not isinstance(payload, dict):
        raise ValueError('回测请求须为参数对象')
    if set(payload) - {'key', 'model', 'start', 'end', 'config', 'stress'}:
        raise ValueError('包含不支持的回测选项')
    key = payload.get('key', 'archive')
    opening_key = key in (flow.KEY, LIVE_KEY)
    tape = _tape(key, payload.get('start'), extended=key == flow.KEY and opening_model == flow.MODEL)
    model = payload.get('model', opening_model if opening_key else strategies.DEFAULT)
    if not isinstance(model, str) or (
        model != opening_model if opening_key else model not in strategies.MODELS
    ):
        raise ValueError('请选择已登记的回测策略')
    config = payload.get('config', {})
    if opening_key and type(config) is dict:
        config = {'short': True, 'delay': 1, 'symbols': list(tape.default_symbols), **config}
        if not config['symbols']:
            raise ValueError('请至少选择一只股票')
    cfg = _config(config, tape)
    start = payload.get('start', tape.days[WARM if opening_key else tape.split])
    end = payload.get('end', tape.days[-1])
    left, right = _limits(tape, start, end)
    stress = payload.get('stress', True)
    if not isinstance(stress, bool):
        raise ValueError('请选择是否进行压力测试')
    base = _details(tape, model, cfg, left, right).copy()
    coverage = _coverage(tape, start, end)
    # Cache keys use trading dates. Weekend endpoints can change the length
    # of the requested calendar range without changing those keys.
    base['stats'] = dict(base['stats'], cagr=_cagr(base['stats']['total'], start, end, coverage))
    base['targets'] = annual_targets(base['days'], start, end, coverage)
    calendar = _calendar(base['days'], start, end)
    base['weekly'] = strategies.weekly_stats(calendar)
    base['month'] = strategies.weekly_stats(calendar, window=30)
    base['sides'] = []
    for side in [1, -1]:
        trades = [r for r in base['trades'] if r['side'] == side]
        base['sides'].append(
            dict(
                side=side,
                trades=len(trades),
                pnl=sum(r['pnl'] for r in trades),
                win=sum(r['pnl'] > 0 for r in trades) / len(trades) if trades else None,
            )
        )
    if not isclose(sum(r['pnl'] for r in base['sides']), base['stats']['pnl'], abs_tol=1e-5):
        raise ValueError('多空盈亏与账户不一致')
    base['windows'] = _windows(base['days'], calendar, coverage)
    nonoverlap = base['windows'][:: strategies.WINDOW]
    positive = sum(w['ret'] > 0 for w in nonoverlap)
    base['weekly']['nonoverlap'] = dict(
        count=len(nonoverlap), positive=positive, rate=positive / len(nonoverlap) if nonoverlap else None
    )
    clean = [w for w in base['windows'] if w['gaps'] == 0]
    coverage['affectedWindows'] = len(base['windows']) - len(clean)
    coverage['cleanWindows'] = len(clean)
    coverage['cleanRate'] = sum(w['ret'] > 0 for w in clean) / len(clean) if clean else None
    scenarios = _scenarios(base, tape, cfg, left, right, stress, start, end)
    if stress and model == flow.MODEL and isinstance(tape, long_history.LongPanel):
        base['network'] = _network(base)
    for scenario in scenarios[1:]:
        scenario['cagr'] = _cagr(scenario['total'], start, end, coverage)
    note = description(key)
    if coverage['excluded'] or coverage['unverified']:
        warnings = []
        if coverage['excluded']:
            warnings.append(f"{len(coverage['excluded'])} 个部分股票缺少行情的日期")
        if coverage['unverified']:
            warnings.append(f"{len(coverage['unverified'])} 个休市或缺数原因待核实的工作日")
        note += " 区间含 " + "、".join(warnings) + "。这些日期按零收益处理，可能影响十四日盈利比例。"
    # No caller, including concurrent HTTP handlers, can mutate the cached result.
    return deepcopy(
        dict(
            **base,
            key=key,
            note=note,
            coverage=coverage,
            requestedStart=start,
            requestedEnd=end,
            scenarios=scenarios,
        )
    )
