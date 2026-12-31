"""Local replay tickets. This module has no network transport or live trading path."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo


_ET = ZoneInfo("America/New_York")
_SIDES = ("BUY", "SELL", "SELL_SHORT", "BUY_TO_COVER")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS controls (
    id INTEGER PRIMARY KEY CHECK (id=1),
    mode TEXT NOT NULL CHECK (mode IN ('auto', 'manual')),
    paused INTEGER NOT NULL CHECK (paused IN (0,1))
);
INSERT OR IGNORE INTO controls VALUES (1,'manual',0);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY,
    signal_id TEXT NOT NULL UNIQUE,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY','SELL','SELL_SHORT','BUY_TO_COVER')),
    qty INTEGER NOT NULL CHECK (qty>0),
    price REAL NOT NULL CHECK (price>0),
    at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','unknown','filled','cancelled')),
    fill_price REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(symbol,side,at),
    CHECK ((status='filled') = (fill_price IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS by_status ON tickets(status);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    order_id INTEGER REFERENCES tickets(id),
    detail TEXT NOT NULL
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _positive_int(n):
    if isinstance(n, str) and re.fullmatch(r"[0-9]{1,18}", n):
        n = int(n)
    if type(n) is not int or not 0 < n < 2**63:
        raise ValueError("数量和订单编号必须是正整数")
    return n


def _plan(p):
    key = p.get("signal_id")
    if not isinstance(key, str) or not key.strip() or len(key) > 256 or not key.isprintable():
        raise ValueError("缺少有效的信号编号")
    symbol = p.get("symbol")
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9.-]{0,11}", symbol):
        raise ValueError("股票代码格式错误")
    side = p.get("side")
    if side not in _SIDES:
        raise ValueError("请选择有效的买卖方向")
    qty = _positive_int(p.get("qty"))
    price = p.get("price")
    if type(price) not in (int, float) or not 0 < price < 1e9 or not isfinite(price):
        raise ValueError("回放价格必须为有限正数且小于十亿美元")
    at = p.get("at")
    try:
        if not isinstance(at, str) or not re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d", at):
            raise ValueError
        dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_ET)
        stamp = dt.astimezone(_ET).isoformat()
    except (OverflowError, ValueError):
        raise ValueError("请提供包含日期、时间的回放时间戳") from None
    if type(p.get("fault", False)) is not bool:
        raise ValueError("故障演练开关必须为布尔值")
    return key.strip(), symbol.upper(), side, qty, float(price), stamp


def _event(db, action, detail, order_id=None):
    db.execute("INSERT INTO audit(at,action,order_id,detail) VALUES(?,?,?,?)",
               (_now(), action, order_id, detail))


def _controls(db):
    mode, paused = db.execute("SELECT mode,paused FROM controls WHERE id=1").fetchone()
    blocked = db.execute("SELECT 1 FROM tickets WHERE status='unknown' LIMIT 1").fetchone()
    return dict(mode=mode, paused=bool(paused), blocked=bool(blocked))


def _snapshot(db):
    # Do not let a display limit hide unresolved work. All records remain on disk.
    orders = db.execute("""SELECT * FROM tickets WHERE status IN ('pending','unknown')
                           OR id IN (SELECT id FROM tickets ORDER BY id DESC LIMIT 100)
                           ORDER BY id DESC""")
    events = db.execute("SELECT at,action,order_id,detail FROM audit ORDER BY seq DESC LIMIT 100")
    return dict(**_controls(db), orders=[dict(r) for r in orders], events=[dict(r) for r in events])


def _require_active(state):
    if state["blocked"]:
        raise ValueError("存在状态未知的订单，请先核对委托和成交记录")
    if state["paused"]:
        raise ValueError("已暂停，请先恢复模拟交易")


def _submit(db, state, p):
    plan = _plan(p)
    key, symbol, side, qty, price, stamp = plan
    old = db.execute("SELECT * FROM tickets WHERE signal_id=?", (key,)).fetchone()
    if old:
        if tuple(old[k] for k in ("signal_id", "symbol", "side", "qty", "price", "at")) != plan:
            raise ValueError("信号编号已用于不同的委托，请核对原单")
        _event(db, "duplicate", "重复请求已忽略，沿用原单", old["id"])
        return
    _require_active(state)
    # Independent of the UI's signal_id. A second tab may regenerate the same plan.
    if db.execute("SELECT 1 FROM tickets WHERE symbol=? AND side=? AND at=?",
                  (symbol, side, stamp)).fetchone():
        raise ValueError("该时刻已有同标的、同方向的回放委托，请核对原单")
    if state["mode"] == "manual":
        if p.get("fault"):
            raise ValueError("接口故障演练仅适用于自动模拟模式")
        status, detail = "pending", "等待手动确认模拟成交"
    elif p.get("fault"):
        # Persist the unknown outcome and the account interlock in one transaction.
        status, detail = "unknown", "模拟回报超时，已暂停，禁止重发或手动补单"
        db.execute("UPDATE controls SET paused=1")
    else:
        status, detail = "filled", "自动模拟成交"
    now = _now()
    order_id = db.execute("""
        INSERT INTO tickets(signal_id,symbol,side,qty,price,at,status,fill_price,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (*plan, status, price if status == "filled" else None, now, now)).lastrowid
    _event(db, "submit", f"{symbol} {side} × {qty} · {detail}", order_id)


def _command(db, action, p):
    if not isinstance(p, dict):
        raise ValueError("请求参数应为对象")
    state = _controls(db)
    if action == "submit":
        return _submit(db, state, p)
    if action == "mode":
        mode = p.get("mode")
        if mode not in ("auto", "manual"):
            raise ValueError("模式必须是 auto 或 manual")
        if mode == "auto" and db.execute(
                "SELECT 1 FROM tickets WHERE status IN ('pending','unknown') LIMIT 1").fetchone():
            raise ValueError("请先处理待确认或状态未知的订单")
        db.execute("UPDATE controls SET mode=?", (mode,))
        _event(db, action, "切换到手动跟单" if mode == "manual" else "切换到自动模拟")
        return
    if action in ("pause", "resume"):
        if action == "resume" and state["blocked"]:
            raise ValueError("尚有状态未知的订单，核对前无法恢复")
        db.execute("UPDATE controls SET paused=?", (int(action == "pause"),))
        _event(db, action, "已暂停模拟交易" if action == "pause" else "已恢复模拟交易")
        return
    if action not in ("confirm", "cancel", "reconcile"):
        raise ValueError("不支持的订单操作")

    order_id = _positive_int(p.get("id"))
    old = db.execute("SELECT status FROM tickets WHERE id=?", (order_id,)).fetchone()
    if not old:
        raise ValueError("模拟订单不存在")
    if action == "reconcile":
        if old["status"] != "unknown":
            raise ValueError("只能核对状态未知的委托")
        if p.get("result") not in ("filled", "not_filled"):
            raise ValueError("需确认已全部成交，或确认已终止且零成交")
        filled = p["result"] == "filled"
        detail = "核对完成，模拟单已全部成交" if filled else "核对完成，模拟单已终止且零成交"
        detail += "，仍处于暂停状态"
    else:
        if old["status"] != "pending":
            raise ValueError("只能操作待确认的手动委托")
        filled = action == "confirm"
        if filled:
            _require_active(state)
        detail = "手动确认模拟成交" if filled else "撤销本地跟单计划"
    db.execute("""UPDATE tickets SET status=?, fill_price=CASE WHEN ? THEN price END,
                  updated_at=? WHERE id=?""",
               ("filled" if filled else "cancelled", int(filled), _now(), order_id))
    _event(db, action, detail, order_id)


class Store:
    """File-backed replay ledger with one serialized write transaction per command."""

    def __init__(self, path):
        if not str(path) or str(path) == ":memory:":
            raise ValueError("请指定本地持久化账本路径")
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _connection(self):
        with closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db

    def snapshot(self):
        with self._connection() as db:
            db.execute("BEGIN")
            return _snapshot(db)

    def command(self, action, payload=None):
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("SAVEPOINT request")
            try:
                _command(db, action, {} if payload is None else payload)
            except ValueError as exc:
                db.execute("ROLLBACK TO request")
                _event(db, "rejected", str(exc))
                db.commit()
                raise
            result = _snapshot(db)
            db.commit()
            return result
