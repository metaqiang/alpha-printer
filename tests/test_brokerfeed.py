from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import brokerfeed


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.clock = datetime(2026, 12, 30, 10, 0, 0, tzinfo=brokerfeed.ET)
        self.enterContext(patch.object(brokerfeed, "_now", side_effect=lambda: self.clock))
        self.auth = self.enterContext(patch.object(brokerfeed.schwab, "configured", return_value=True))
        self.get = self.enterContext(
            patch.object(brokerfeed.schwab, "read_day", return_value={"bars": [], "fills": []})
        )
        self.m = brokerfeed.Monitor()
        self.addCleanup(self.m.close)

    def cmd(self, action="status", **kwargs):
        return self.m.command(dict(action=action, **kwargs))

    def wait(self, check):
        limit = monotonic() + 2
        while monotonic() < limit:
            state = self.cmd()
            if check(state):
                return state
            sleep(0.002)
        self.fail("watcher did not reach expected state")

    def test_explicit_start_and_guards(self):
        self.assertEqual(
            self.cmd(), dict(active=False, day="", updated="", symbols=[], results={}, error="")
        )
        for payload in [None, {}, {"action": "submit"}]:
            with self.assertRaises(ValueError):
                self.m.command(payload)
        for syms in (None, [], ["SOLX"], "MU", [{}], ["MU", "MU"], ["NVDA", "MU", "AAPL", "GOOG", "TSLA"]):
            with self.assertRaises(ValueError):
                self.cmd("start", symbols=syms)
        self.auth.return_value = False
        with self.assertRaisesRegex(ValueError, "凭据"):
            self.cmd("start", symbols=["AAPL"])
        self.auth.return_value = True
        for stamp in (
            "2026-12-30 09:29",
            "2026-12-30 16:00",
            "2026-12-24 10:00",
            "2026-12-25 10:00",
            "2026-12-26 10:00",
            "2030-12-30 10:00",
        ):
            self.clock = datetime.fromisoformat(stamp).replace(tzinfo=brokerfeed.ET)
            with self.assertRaisesRegex(ValueError, "交易日"):
                self.cmd("start", symbols=["AAPL"])
        self.get.assert_not_called()

    def test_updates_without_requests_and_snapshots_are_copies(self):
        self.assertEqual(brokerfeed._SECONDS, 60)
        twice = Event()
        calls = []

        def read(symbol, day):
            calls.append((symbol, day))
            if len(calls) == 4:
                twice.set()
            return {"bars": [], "fills": []}

        self.get.side_effect = read
        with patch.object(brokerfeed, "_SECONDS", 0.015):
            self.assertTrue(self.cmd("start", symbols=["NVDA", "MU"])["active"])
            self.assertTrue(twice.wait(2))
            self.assertEqual(calls[:4], [("NVDA", "2026-12-30"), ("MU", "2026-12-30")] * 2)
            data = self.cmd()
            data["results"]["MU"]["bars"].append(999)
            self.assertEqual(self.cmd()["results"]["MU"]["bars"], [])
            self.assertEqual(data["updated"], "2026-12-30 10:00:00")
            self.assertEqual(self.cmd("stop")["results"], {})

    def test_concurrent_starts_only_one_worker(self):
        def attempt(_):
            try:
                return self.cmd("start", symbols=["MU"])["active"]
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=5) as pool:
            self.assertEqual(sum(pool.map(attempt, range(10))), 1)
        self.wait(lambda s: s["updated"])
        self.get.assert_called_once_with("MU", "2026-12-30")

    def test_stop_and_restart_while_reading_ignores_old_error(self):
        started, release = Event(), Event()

        def read(symbol, day):
            if symbol == "MU":
                started.set()
                release.wait(2)
                raise RuntimeError("private data")
            return {"bars": [], "fills": []}

        self.get.side_effect = read
        self.cmd("start", symbols=["MU", "NVDA"])
        try:
            self.assertTrue(started.wait(2))
            self.assertFalse(self.cmd("stop")["active"])
            self.cmd("start", symbols=["GOOG"])
        finally:
            release.set()
        state = self.wait(lambda s: s["updated"])
        self.assertTrue(state["active"])
        self.assertEqual(state["error"], "")
        self.assertEqual(list(state["results"]), ["GOOG"])
        self.assertEqual(self.get.call_count, 2)

    def test_error_stops_no_partial_publish_or_exception_details(self):
        self.get.side_effect = [{"bars": [], "fills": []}, RuntimeError("sensitive")]
        self.cmd("start", symbols=["NVDA", "MU"])
        state = self.wait(lambda s: not s["active"])
        self.assertTrue(state["error"])
        self.assertNotIn("sensitive", state["error"])
        self.assertEqual(state["results"], {})
        self.get.side_effect = None
        self.cmd("start", symbols=["MU"])
        self.assertFalse(self.wait(lambda s: s["updated"])["error"])
        self.assertEqual(self.cmd("stop")["day"], "")

    def test_round_started_before_close_finishes_then_refreshes_once_after_close(self):
        self.clock = self.clock.replace(hour=15, minute=59, second=59)

        def read(symbol, day):
            if self.clock.hour < 16:
                self.clock += timedelta(seconds=1)
            return {"bars": [], "fills": []}

        self.get.side_effect = read
        self.cmd("start", symbols=["MU", "NVDA"])
        state = self.wait(lambda s: not s["active"])
        self.assertEqual(state["updated"], "2026-12-30 16:00:00")
        self.assertEqual(list(state["results"]), ["MU", "NVDA"])
        self.assertEqual(self.get.call_count, 4)
        self.clock += timedelta(days=1)
        self.assertEqual(self.cmd()["results"], {})
        self.assertEqual(self.cmd()["day"], "")

    def test_close_wakes_sleep_and_clears(self):
        self.cmd("start", symbols=["MU"])
        self.wait(lambda s: s["updated"])
        self.m.close()
        self.assertFalse(self.m._worker.is_alive())
        self.assertEqual(self.m._results, {})
        with self.assertRaises(ValueError):
            self.cmd("start", symbols=["NVDA"])
