"""Read models for the local trading desk. No order submission or market clock here."""

from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import json

from engine import BARS, Engine, NAMES, ROOT, Settings, WARM, metrics
from marketdata import import_csv
from research import DATASETS, panel

_import_lock = Lock()


def datasets():
    result = {}
    for key, (name, path, note) in list(DATASETS.items()):
        symbols = sorted(json.loads((path / 'manifest.json').read_text())['symbols'])
        result[key] = dict(name=name, symbols=symbols, note=note)
    return result


def add_data(files):
    """A first import creates an isolated panel. Never replace active/saved market data."""
    if not isinstance(files, dict) or not 1 <= len(files) <= 12:
        raise ValueError('请一次选择 1 至 12 份 CSV')
    if any(s not in NAMES or not isinstance(csv, str) for s, csv in files.items()):
        raise ValueError('请按美股白名单中的代码命名，如 MU.csv')
    parent = ROOT / 'data'
    target = parent / 'custom'
    with _import_lock, TemporaryDirectory(dir=parent) as tmp:
        if target.exists():
            raise ValueError('自有数据目录已存在。请先保留原数据，另建项目副本导入。')
        stage = Path(tmp) / 'next'
        for s, csv in files.items():
            (Path(tmp) / s).write_text(csv, encoding='utf-8')
        import_csv([(s, Path(tmp) / s) for s in files], directory=stage, source='本地交易台导入')
        from engine import Tape

        t = Tape.load(stage)
        stage.rename(target)
        DATASETS['custom'] = ('自有数据', target, '请独立核对美股身份、复权、缺口和行情授权。')
        return dict(days=len(t.days), symbols=t.symbols)


def pack_bars(rows):
    return [[r[0].strftime('%Y-%m-%d %H:%M'), *r[1:]] for r in rows]


def simulate(engine):
    signals = []
    while engine.step():
        p = engine.pending
        if p and p['signal'] == engine.clock:
            signals.append(dict(**p, at=engine.clock, price=p['reference'], status='研究'))
    return engine, signals


@lru_cache(maxsize=4)
def preview(tape, cfg):
    # The preview is a separate account ending strictly BEFORE the first replay session.
    return simulate(Engine(tape, cfg, max(WARM, tape.split - 20), tape.split))


def series(t, s, day, count, selected):
    """Keep the most recent 78-155 candles on screen, or pin one specific session."""
    d = t.days.index(day)
    if selected and selected in t.data[s] and selected in t.days and selected <= day:
        rows = t.data[s][selected][: (count if selected == day else BARS)]
    else:
        rows = t.data[s][day][:count]
        if count < BARS:
            rows = t.data[s][t.days[d - 1]] + rows
    return pack_bars(rows)


def snapshot(rt, symbol='', selected='', period='all'):
    with rt.lock:
        paper = rt.engine
        t = paper.tape
        cfg = paper.cfg
        # This never advances the actual session and never reads a future paper bar.
        show_preview = not (paper.index or rt.running or paper.frozen or rt.strict or rt.blocked)
        e, signals = preview(t, cfg) if show_preview else (paper, rt.signals)
        events = e.events[:]
        pos = e.position and e.position.copy()
        pending = e.pending and e.pending.copy()
        auto = pos or pending or (events[-1] if events else {})
        if symbol not in t.symbols:
            symbol = auto.get('symbol') or next(iter(cfg.symbols or t.symbols))
        d = e.start + max(0, e.index - 1) // BARS
        count = (e.index - 1) % BARS + 1 if e.index else 0
        available = t.days[e.start : d + 1] if e.index else []
        pinned = selected if selected in available else ''
        books = []
        for s in t.symbols:
            bars = t.data[s][e.day][:count]
            prior = t.data[s][t.days[d - 1]]
            quote = (bars or prior)[-1][4]
            recent = [row[4] for row in (prior + bars)[-32:]]
            fills = [f for f in events if f['symbol'] == s]
            pnl = sum((f['pnl'] or 0) for f in fills)
            if pos and pos['symbol'] == s:
                pnl += pos['floating']
            books.append(
                dict(
                    symbol=s,
                    name=NAMES[s],
                    change=quote / prior[-1][4] - 1,
                    lastFill=fills[-1]['at'] if fills else None,
                    count=len(fills),
                    enabled=s in e.universe,
                    pnl=pnl,
                    spark=recent,
                    **e.last.get(s, dict(price=quote, msg='等待开盘', rv=None, direction=0, score=0))
                )
            )
        lookback = {'1': 1, '5': 5, '20': 20}.get(period)
        offset = max(0, (d - e.start + 1 - lookback) * BARS) if lookback else 0
        prev = e.curve[offset - 1][1] if offset else cfg.capital
        curve = [[t.days[e.start + offset // BARS] + ' 09:30', prev, 0]]
        curve.extend(e.curve[offset:])
        closed = [x['pnl'] for x in e.trades]
        stats = metrics(e)
        stats.update(
            realized=sum(closed),
            floating=pos['floating'] if pos else 0,
            peak=e.peak,
            best=max(closed, default=None),
            wins=sum(p > 0 for p in closed),
            dd=e.dd,
            nav=e.nav,
            cash=e.cash,
            today=e.nav - e.open_nav,
        )
        return dict(
            session=rt.session,
            key=rt.key,
            speed=rt.speed,
            running=rt.running,
            error=rt.error,
            strict=rt.strict,
            blocked=rt.blocked,
            manual=paper.manual,
            waiting=paper.waiting,
            halted=paper.halted,
            frozen=paper.frozen,
            dailyHalt=paper.daily_halt,
            exitNext=paper.exit_next,
            index=paper.index,
            total=paper.n,
            clock=paper.clock,
            done=paper.done,
            note=paper.note,
            config=asdict(cfg),
            account=paper.nav,
            accountDD=paper.dd,
            symbol=symbol,
            books=books,
            preview=show_preview,
            shownTime=e.clock,
            days=available,
            pinned=pinned,
            bars=series(t, symbol, e.day, count, pinned),
            points=curve,
            stats=stats,
            events=events,
            signals=[x.copy() for x in signals],
            rejections=e.rejections[:],
            logs=rt.logs[-100:],
            position=pos,
            pending=pending,
            day=e.day,
            start=t.days[paper.start],
            end=t.days[-1],
        )


@lru_cache(maxsize=16)
def individual(tape, cfg, symbol):
    # Pure independent research. The API only reveals observations as far as the desk clock.
    return simulate(Engine(tape, replace(cfg, symbols=(symbol,)), WARM, len(tape.days)))


def study(rt, symbol, selected):
    with rt.lock:
        e = rt.engine
        t, cfg, session = e.tape, e.cfg, rt.session
        limit = (e.start - WARM) * BARS + e.index
    if symbol not in t.symbols:
        raise ValueError('当前样本缺少该股票')
    sim, signals = individual(t, cfg, symbol)
    count = (limit - 1) % BARS + 1
    d = WARM + (limit - 1) // BARS
    days = t.days[WARM : d + 1]
    fills = [x for x in sim.events if x['bar'] < limit]
    last = fills[-1]['at'][:10] if fills else days[-1]
    day = selected if selected in days else last
    cut = sim.curve[limit - 1][0]
    return dict(
        session=session,
        symbol=symbol,
        days=days,
        day=day,
        until=cut,
        hits=sorted({x['at'][:10] for x in fills}),
        bars=series(t, symbol, days[-1], count, day),
        events=[x for x in fills if x['at'].startswith(day)],
        signals=[x for x in signals if x['at'] <= cut and x['at'].startswith(day)],
    )


def report(key):
    t = panel(key)
    f = ROOT / 'reports' / (key + '.json')
    if not f.exists():
        raise ValueError('还没有该样本的报告。请在项目目录执行 python3 research.py ' + key)
    result = json.loads(f.read_text())
    if result['fingerprint'] != t.fingerprint:
        raise ValueError('报告与当前行情或策略版本不符，请重新运行回测。')
    result['other'] = []
    for name in ('momentum', 'reversal', 'audit', 'screen'):
        f = ROOT / 'experiments' / (name + '.json')
        if not f.exists():
            continue
        aux = json.loads(f.read_text())
        r = aux.get(key, {})
        if r.get('fingerprint') != t.fingerprint:
            continue
        if name == 'audit':
            result['audit'] = r['bootstrap']
        elif name == 'screen':
            result['screen'] = {k: r[k] for k in ('eligibility_checks', 'selections', 'empty_windows')}
        else:
            result['other'].extend(
                {**row, 'description': aux['models'][row['model']]}
                for row in r['runs']
                if row['period'] == 'out_of_sample'
            )
    return result
