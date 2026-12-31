"""Schwab market-only and account-chart readers with an isolated, unwired order contract.

No OAuth application secrets, token persistence, ambient submit capability,
redirects or automatic retries. Forward simulation only requests market bars.
"""

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPSConnection
import json
from math import isfinite
import os
from pathlib import Path
from queue import Queue, Empty
import re
import sqlite3
from threading import BoundedSemaphore, Thread
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from engine import NAMES


ET = ZoneInfo("America/New_York")
_BUSY = BoundedSemaphore(1)
_MAX_BYTES = 4 * 1024 * 1024
_TIMEOUT = 10
_ACTIONS = {
    ("OPENING", True): "买入",
    ("CLOSING", False): "卖出",
    ("OPENING", False): "卖空",
    ("CLOSING", True): "回补",
}


class SchwabError(RuntimeError):
    """Messages never contain exception bodies, URLs or credentials."""


def _credentials():
    token = os.environ.get("SCHWAB_ACCESS_TOKEN", "")
    account = os.environ.get("SCHWAB_ACCOUNT_HASH", "")
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]{16,16384}=*", token) or not re.fullmatch(
        r"[A-Za-z0-9_-]{32,128}", account
    ):
        raise SchwabError("嘉信只读凭据未配置或格式错误")
    return token, account


def configured() -> bool:
    """Presence check only. Does not access Schwab or verify entitlements."""
    try:
        _credentials()
    except SchwabError:
        return False
    return True


def _get(token, path, params):
    with closing(HTTPSConnection("api.schwabapi.com", timeout=4)) as conn:
        conn.request(
            "GET",
            path + "?" + urlencode(params),
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        )
        with conn.getresponse() as res:
            if res.status in (401, 403):
                raise SchwabError("嘉信拒绝授权，请核对访问令牌和数据权限")
            if res.status != 200:
                raise SchwabError("嘉信未返回有效数据，请稍后手动重试")
            raw = res.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise SchwabError("嘉信返回数据过大，本次未加载")
            return json.loads(raw)


def _number(n, minimum=0):
    if type(n) not in (float, int) or not isfinite(n) or not minimum < n < 1e14:
        raise ValueError
    return n


def _bars(data, symbol, start, until):
    if data["symbol"] != symbol or not isinstance(data["candles"], list):
        raise ValueError
    result = {}
    for row in data["candles"]:
        dt = datetime.fromtimestamp(_number(row["datetime"]) / 1000, ET)
        if dt < start or dt + timedelta(minutes=5) > until:
            continue  # Omit extended hours and still-forming candles.
        if dt.minute % 5 or dt.second or dt.microsecond or dt in result:
            raise ValueError
        o, h, l, c = (_number(row[k]) for k in ("open", "high", "low", "close"))
        v = _number(row["volume"], -1)
        if not (l <= o <= h and l <= c <= h and v >= 0):
            raise ValueError
        result[dt] = [dt.strftime("%Y-%m-%d %H:%M"), o, h, l, c, v]
    return [result[dt] for dt in sorted(result)]


def _fills(data, symbol, start, until):
    if not isinstance(data, list) or len(data) >= 3000:
        raise ValueError  # Avoid passing a potentially truncated response as complete.
    events, seen = [], {}
    for tx in data:
        if (
            tx["type"] != "TRADE"
            or tx["status"] != "VALID"
            or tx.get("activityType") not in (None, "EXECUTION")
        ):
            continue
        aid = tx["activityId"]
        if not aid or type(aid) not in (int, str):
            raise ValueError
        if aid in seen:
            if seen[aid] != tx:
                raise ValueError
            continue
        seen[aid] = tx
        dt = datetime.fromisoformat(tx["time"])
        if dt.tzinfo is None:
            raise ValueError
        dt = dt.astimezone(ET)
        if not start <= dt <= until:
            continue
        for item in tx["transferItems"]:
            ins = item.get("instrument") or {}
            if ins.get("assetType") != "EQUITY" or ins.get("symbol") != symbol:
                continue
            qty = _number(item["amount"], -1e14)
            # Reject a contradictory cash flow instead of guessing the side.
            cost = item.get("cost")
            if not qty or (cost is not None and qty * _number(cost, -1e14) > 0):
                raise ValueError
            action = _ACTIONS[item["positionEffect"], qty > 0]
            events.append(
                (
                    dt,
                    dict(
                        at=dt.strftime("%Y-%m-%d %H:%M"),
                        symbol=symbol,
                        action=action,
                        qty=abs(qty),
                        price=_number(item["price"]),
                        pnl=None,
                        reason="嘉信成交",
                    ),
                )
            )
    return [row for _, row in sorted(events, key=lambda x: x[0])]


def _market_bars(symbol, start, until):
    """The paper engine has no dependency on any account or trade endpoint."""
    token, _ = _credentials()
    prices = _get(
        token,
        "/marketdata/v1/pricehistory",
        dict(
            symbol=symbol,
            periodType="day",
            frequencyType="minute",
            frequency=5,
            startDate=int(start.timestamp() * 1000),
            endDate=int(until.timestamp() * 1000),
            needExtendedHoursData="false",
            needPreviousClose="false",
        ),
    )
    return _bars(prices, symbol, start, until)


def _snapshot(symbol, start, until):
    def iso(dt):
        return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    token, account = _credentials()
    bars = _market_bars(symbol, start, until)
    transactions = _get(
        token,
        f"/trader/v1/accounts/{account}/transactions",
        dict(symbol=symbol, types="TRADE", startDate=iso(start), endDate=iso(until)),
    )
    return dict(bars=bars, fills=_fills(transactions, symbol, start, until))


def _symbol(symbol):
    if not isinstance(symbol, str) or symbol not in NAMES:
        raise ValueError("只支持白名单内的美股普通股")


def read_day(symbol: str, day: str) -> dict:
    """Return an account chart for the explicitly requested fills view."""
    return _bounded_read(symbol, day, _snapshot)


def read_bars(symbol: str, day: str) -> list:
    """Request regular-session market candles only. Never request transactions."""
    return _bounded_read(symbol, day, _market_bars)


def _bounded_read(symbol, day, reader):
    """Both read paths share input checks, the in-flight limit and hard timeout."""
    _symbol(symbol)
    try:
        d = date.fromisoformat(day)
        if d.isoformat() != day:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("请提供纽约日期 YYYY-MM-DD") from None
    start = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET)
    until = min(start.replace(hour=16, minute=0), datetime.now(ET))
    if start >= until:
        raise ValueError("所选日期的纽约常规交易时段尚未开始")
    _credentials()
    if not _BUSY.acquire(blocking=False):
        raise SchwabError("嘉信仍在查询，请稍后手动刷新")

    # Socket timeouts do not cover DNS or slow trickles. Bound the whole
    # request and allow at most one in-flight operation, even after timeout.
    result = Queue(maxsize=1)

    def run():
        try:
            value = reader(symbol, start, until)
        except SchwabError as exc:
            value = SchwabError(str(exc))
        except Exception:
            value = SchwabError("嘉信连接失败或数据不完整，本次未加载")
        finally:
            _BUSY.release()
        result.put(value)

    try:
        Thread(target=run, daemon=True, name="schwab-read").start()
    except Exception:
        _BUSY.release()
        raise SchwabError("嘉信读取任务无法启动") from None
    try:
        value = result.get(timeout=_TIMEOUT)
    except Empty:
        raise SchwabError("嘉信查询超时，未自动重试") from None
    if isinstance(value, SchwabError):
        raise value
    return value


def build_order(symbol: str, instruction: str, qty: int, limit) -> dict:
    """Construct a DAY limit order for contract testing. No network access."""
    _symbol(symbol)
    if instruction not in ("BUY", "SELL", "SELL_SHORT", "BUY_TO_COVER"):
        raise ValueError("无效的交易指令")
    if type(qty) is not int or not 1 <= qty <= 1_000_000:
        raise ValueError("股数必须为 1 至 100 万之间的整数")
    if type(limit) not in (int, float, str, Decimal) or not re.fullmatch(
        r"(?:[1-9][0-9]{0,6}|0)(?:[.][0-9]{1,2})?", str(limit)
    ):
        raise ValueError("限价最多保留两位小数")
    price = Decimal(str(limit))
    if price <= 0:
        raise ValueError("限价必须为正数")
    return dict(
        session="NORMAL",
        duration="DAY",
        orderType="LIMIT",
        price=f"{price:.2f}",
        orderStrategyType="SINGLE",
        orderLegCollection=[
            dict(instruction=instruction, quantity=qty, instrument=dict(assetType="EQUITY", symbol=symbol))
        ],
    )


class OrderAdapter:
    """Offline contract harness. No HTTP writer, credentials or control routes.

    A supplied test double receives a payload and returns a status code. Before
    invoking it, mark the intent UNKNOWN durably. Even a process crash cannot
    trigger implicit resubmission of the same intent in a shared ledger.
    """

    def __init__(self, ledger, *, sender=None):
        self.ledger = Path(ledger)
        self.sender = sender

    def submit(self, intent_id, symbol, instruction, qty, limit):
        if self.sender is None:
            raise PermissionError("实盘委托未接入")
        if not isinstance(intent_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", intent_id):
            raise ValueError("无效的委托标识")
        payload = build_order(symbol, instruction, qty, limit)
        body = json.dumps(payload, sort_keys=True)
        with closing(sqlite3.connect(self.ledger.resolve(), timeout=3)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """CREATE TABLE IF NOT EXISTS dispatch (
                      intent TEXT PRIMARY KEY, payload TEXT NOT NULL, state TEXT NOT NULL)"""
            )
            old = db.execute("SELECT payload,state FROM dispatch WHERE intent=?", (intent_id,)).fetchone()
            if old:
                if old[0] != body:
                    raise ValueError("同一委托标识的内容不一致")
                return old[1]
            if db.execute("SELECT 1 FROM dispatch WHERE state='unknown' LIMIT 1").fetchone():
                raise SchwabError("存在回报未知的委托，已锁定后续提交")
            db.execute("INSERT INTO dispatch VALUES (?,?,'unknown')", (intent_id, body))
            db.commit()
            try:
                status = self.sender(payload)
            except Exception:
                return "unknown"
            if status != 201:
                return "unknown"
            db.execute("UPDATE dispatch SET state='acknowledged' WHERE intent=?", (intent_id,))
            db.commit()
            return "acknowledged"
