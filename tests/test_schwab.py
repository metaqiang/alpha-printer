"""Isolated contract tests. Deny any unmocked transport."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import schwab


DAY = "2025-07-01"
TOKEN, HASH = "test-token-" * 4, "A" * 64


def candle(at):
    ms = int(datetime.fromisoformat(DAY + "T" + at + "-04:00").timestamp() * 1000)
    return dict(datetime=ms, open=150.5, high=151, low=149, close=150, volume=500)


def tx(aid, stamp, amount, effect="OPENING", symbol="AAPL"):
    stock = dict(
        instrument=dict(assetType="EQUITY", symbol=symbol),
        amount=amount,
        cost=-150 * amount,
        price=150,
        positionEffect=effect,
    )
    return dict(
        type="TRADE",
        status="VALID",
        time=DAY + "T" + stamp + "+0000",
        activityId=aid,
        orderId=49827345,
        accountNumber="private",
        transferItems=[dict(instrument=dict(assetType="CURRENCY")), stock],
    )


class ChartTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, {"SCHWAB_ACCESS_TOKEN": TOKEN, "SCHWAB_ACCOUNT_HASH": HASH})
        )
        self.https = self.enterContext(patch.object(schwab, "HTTPSConnection"))

    def replies(self, *data, status=200):
        response = self.https.return_value.getresponse.return_value.__enter__.return_value
        response.status = status
        response.read.side_effect = [json.dumps(value).encode() for value in data]

    def test_session_sides_redaction_and_request(self):
        prices = dict(
            symbol="AAPL", candles=[candle("09:35"), candle("09:25"), candle("16:00"), candle("09:30")]
        )
        row = dict(tx(1, "13:30:45", 5), activityType="EXECUTION")
        transactions = [
            tx(5, "12:45:00", -2),
            tx(4, "13:39:17", 1, "CLOSING"),
            row,
            row,
            tx(2, "13:34:55", -5, "CLOSING"),
            tx(3, "13:36:00", -1),
            tx(6, "15:50:00", 1, symbol="NVDA"),
            dict(tx(7, "15:50:00", 1), status="INVALID"),
        ]
        self.replies(prices, transactions)
        self.assertTrue(schwab.configured())
        self.https.assert_not_called()
        result = schwab.read_day("AAPL", DAY)
        self.assertEqual([b[0] for b in result["bars"]], [DAY + " 09:30", DAY + " 09:35"])
        self.assertEqual([f["action"] for f in result["fills"]], ["买入", "卖出", "卖空", "回补"])
        self.assertEqual(
            result["fills"][1],
            dict(
                at=DAY + " 09:34",
                action="卖出",
                symbol="AAPL",
                price=150,
                qty=5,
                pnl=None,
                reason="嘉信成交",
            ),
        )
        for value in ("private", HASH, TOKEN, "49827345"):
            self.assertNotIn(value, json.dumps(result))
        calls = self.https.return_value.request.call_args_list
        self.assertEqual(len(calls), 2)
        for request in calls:
            self.assertEqual(request.args[0], "GET")
            self.assertNotIn(TOKEN, request.args[1])
            self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        self.https.assert_called_with("api.schwabapi.com", timeout=4)
        self.assertIn("/marketdata/v1/pricehistory?", calls[0].args[1])
        self.assertIn("/trader/v1/accounts/" + HASH + "/transactions?", calls[1].args[1])
        params = parse_qs(urlsplit(calls[1].args[1]).query)
        self.assertEqual(
            params,
            dict(
                startDate=[DAY + "T13:30:00.000Z"],
                endDate=[DAY + "T20:00:00.000Z"],
                symbol=["AAPL"],
                types=["TRADE"],
            ),
        )

    def test_market_only_never_calls_account(self):
        self.replies(dict(symbol="MU", candles=[candle("09:35"), candle("09:30")]))
        with patch.object(schwab, "_snapshot", side_effect=AssertionError("account read")) as account:
            bars = schwab.read_bars("MU", DAY)
        account.assert_not_called()
        self.assertEqual([r[0] for r in bars], [DAY + " 09:30", DAY + " 09:35"])
        self.https.return_value.request.assert_called_once()
        request = self.https.return_value.request.call_args
        self.assertEqual(request.args[0], "GET")
        self.assertEqual(urlsplit(request.args[1]).path, "/marketdata/v1/pricehistory")
        self.assertNotIn(HASH, str(request))
        self.assertNotIn("transactions", str(request))

    def test_market_only_blocked_on_timeout(self):
        finish = Event()
        with patch.object(schwab, "_TIMEOUT", 0.01), patch.object(
            schwab, "_market_bars", side_effect=lambda *_: finish.wait(1)
        ):
            try:
                with self.assertRaisesRegex(schwab.SchwabError, "超时"):
                    schwab.read_bars("MU", DAY)
                with self.assertRaisesRegex(schwab.SchwabError, "仍在查询"):
                    schwab.read_day("AAPL", DAY)
            finally:
                finish.set()
                self.assertTrue(schwab._BUSY.acquire(timeout=2))
                schwab._BUSY.release()
        self.https.assert_not_called()

    def test_no_open_candles(self):
        now = datetime.fromisoformat(DAY + "T09:39:59-04:00")
        data = dict(symbol="NVDA", candles=[candle("09:30"), candle("09:35")])
        self.assertEqual(len(schwab._bars(data, "NVDA", now.replace(minute=30, second=0), now)), 1)

    def test_input_rejected_before_get(self):
        for symbol, day in [
            ("SOLX", DAY),
            ("../AAPL", DAY),
            ("AAPL", "2025-02-31"),
            ("AAPL", "20250701"),
            ("AAPL", "2999-01-01"),
        ]:
            with self.assertRaises(ValueError):
                schwab.read_day(symbol, day)
            with self.assertRaises(ValueError):
                schwab.read_bars(symbol, day)
        for key, value in (
            ("SCHWAB_ACCESS_TOKEN", ""),
            ("SCHWAB_ACCESS_TOKEN", TOKEN + "\r\n"),
            ("SCHWAB_ACCOUNT_HASH", "../" + HASH),
        ):
            with patch.dict(os.environ, {key: value}):
                self.assertFalse(schwab.configured())
                with self.assertRaises(schwab.SchwabError):
                    schwab.read_day("AAPL", DAY)
        self.https.assert_not_called()

    def test_reject_corrupt_and_duplicate_data(self):
        data = dict(symbol="AAPL", candles=[candle("09:30")])
        for invalid in [
            dict(data, symbol="NVDA"),
            dict(data, candles=data["candles"] * 2),
            dict(data, candles=[dict(candle("09:30"), close=float("nan"))]),
        ]:
            self.replies(invalid)
            with self.assertRaises(schwab.SchwabError):
                schwab.read_day("AAPL", DAY)
        for trades in [[tx(1, "14:00", 2), tx(1, "14:00", 3)], [tx(1, "14:00", 2, "UNRECOGNIZED")]]:
            self.replies(data, trades)
            with self.assertRaises(schwab.SchwabError):
                schwab.read_day("AAPL", DAY)

    def test_no_redirect_or_retry_and_no_error_leak(self):
        for i, status in enumerate((302, 401, 429, 500), 1):
            self.replies(TOKEN, status=status)
            with self.assertRaises(schwab.SchwabError) as result:
                schwab.read_day("AAPL", DAY)
            self.assertNotIn(TOKEN, str(result.exception))
            self.assertEqual(self.https.call_count, i)
        self.https.side_effect = TimeoutError(HASH)
        with self.assertRaises(schwab.SchwabError) as result:
            schwab.read_day("AAPL", DAY)
        self.assertNotIn(HASH, str(result.exception))

    def test_single_inflight_and_hard_timeout(self):
        finish = Event()
        with patch.object(schwab, "_TIMEOUT", 0.01), patch.object(
            schwab, "_snapshot", side_effect=lambda *_: finish.wait(1)
        ):
            try:
                with self.assertRaisesRegex(schwab.SchwabError, "超时"):
                    schwab.read_day("AAPL", DAY)
                with self.assertRaisesRegex(schwab.SchwabError, "仍在查询"):
                    schwab.read_day("AAPL", DAY)
            finally:
                finish.set()
                self.assertTrue(schwab._BUSY.acquire(timeout=2))
                schwab._BUSY.release()


class OrderTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "orders.sqlite3"
        self.plan = ("one", "AAPL", "BUY", 5, "150.00")
        self.enterContext(patch.object(schwab, "HTTPSConnection", side_effect=AssertionError))

    def test_disabled(self):
        with self.assertRaises(PermissionError):
            schwab.OrderAdapter(self.path).submit(*self.plan)
        self.assertFalse(self.path.exists())

    def test_payload_and_input(self):
        for side in ["BUY", "SELL", "SELL_SHORT", "BUY_TO_COVER"]:
            p = schwab.build_order("MU", side, 5, 123)
            self.assertEqual(p["price"], "123.00")
            self.assertEqual(p["orderLegCollection"][0]["instruction"], side)
            self.assertEqual(p["orderLegCollection"][0]["instrument"]["assetType"], "EQUITY")
            self.assertEqual((p["orderType"], p["duration"], p["session"]), ("LIMIT", "DAY", "NORMAL"))
        for param, value in [
            ("symbol", "TSLL"),
            ("instruction", "SHORT"),
            ("qty", False),
            ("qty", -1),
            ("qty", 1.5),
            ("limit", "1.999"),
            ("limit", 0),
            ("limit", float("inf")),
            ("limit", "1e100"),
        ]:
            with self.assertRaises(ValueError):
                schwab.build_order(
                    **dict(dict(symbol="MU", instruction="BUY", qty=3, limit=5), **{param: value})
                )

    def test_ambiguous_result_blocks_retry_and_different_intent_across_restart(self):
        send = Mock(side_effect=TimeoutError)
        for _ in range(2):
            adapter = schwab.OrderAdapter(self.path, sender=send)
            self.assertEqual(adapter.submit(*self.plan), "unknown")
            with self.assertRaises(schwab.SchwabError):
                adapter.submit("two", *self.plan[1:])
        send.assert_called_once()

    def test_concurrent_replay_and_key_conflict(self):
        send = Mock(return_value=201)

        def request(_):
            return schwab.OrderAdapter(self.path, sender=send).submit(*self.plan)

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertLessEqual(set(pool.map(request, range(10))), {"acknowledged", "unknown"})
        self.assertEqual(request(1), "acknowledged")
        with self.assertRaises(ValueError):
            schwab.OrderAdapter(self.path, sender=send).submit(*self.plan[:-1], 222)
        send.assert_called_once()
