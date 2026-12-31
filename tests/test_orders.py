"""Order lifecycle and failure recovery without network calls or credentials."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from orders import Store


PLAN = dict(signal_id="mu:2026-04-15_1030", symbol="MU", side="BUY",
            qty=8, price=140.125, at="2026-04-15 10:30")


class ReplayOrderTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test" / "replay.sqlite3"
        self.store = Store(self.path)
        self.run_cmd = self.store.command

    def test_manual_default_and_pause(self):
        start = self.store.snapshot()
        self.assertEqual(start, dict(mode="manual", paused=False, blocked=False,
                                     orders=[], events=[]))
        pending = self.run_cmd("submit", PLAN)["orders"][0]
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["fill_price"])
        ref = {"id": pending["id"]}
        with self.assertRaises(ValueError):
            self.run_cmd("mode", {"mode": "auto"})
        self.run_cmd("pause")
        with self.assertRaises(ValueError):
            self.run_cmd("confirm", ref)
        with self.assertRaises(ValueError):
            self.run_cmd("submit", dict(PLAN, symbol="NVDA", signal_id="nv"))
        self.assertEqual(self.run_cmd("cancel", ref)["orders"][0]["status"], "cancelled")
        self.assertTrue(self.run_cmd("mode", {"mode": "auto"})["paused"])
        result = self.run_cmd("resume")
        self.assertFalse(result["paused"])
        self.assertEqual(len(result["orders"]), 1)
        self.assertEqual(sum(e["action"] == "rejected" for e in result["events"]), 3)

    def test_approved_once_only_and_durable(self):
        row = self.run_cmd("submit", PLAN)["orders"][0]
        state = self.run_cmd("confirm", {"id": row["id"]})
        self.assertEqual(state["orders"][0]["fill_price"], PLAN["price"])
        self.assertEqual(state["orders"][0]["status"], "filled")
        self.assertEqual(json.loads(json.dumps(state)), Store(self.path).snapshot())
        for action in ("confirm", "cancel", "reconcile"):
            with self.assertRaises(ValueError):
                self.run_cmd(action, {"id": row["id"], "result": "not_filled"})

    def test_fault_requires_resolution_then_separate_resume(self):
        self.run_cmd("mode", {"mode": "auto"})
        timed_out = self.run_cmd("submit", dict(PLAN, fault=True))
        self.assertTrue(timed_out["paused"] and timed_out["blocked"])
        self.assertEqual(timed_out["orders"][0]["status"], "unknown")
        self.assertIsNone(timed_out["orders"][0]["fill_price"])
        # A retry with a healthy adapter must not turn the unknown order into a fill.
        after_restart = Store(self.path)
        self.assertEqual(after_restart.command("submit", PLAN)["orders"], timed_out["orders"])
        ref = {"id": timed_out["orders"][0]["id"]}
        for action, payload in [
            ("confirm", ref), ("cancel", ref), ("resume", {}),
            ("submit", dict(PLAN, signal_id="other", symbol="JPM")),
            ("reconcile", dict(ref, result="unconfirmed")),
            ("reconcile", dict(ref, result="partial")),
        ]:
            with self.assertRaises(ValueError):
                after_restart.command(action, payload)
        after_restart.command("mode", {"mode": "manual"})
        self.assertTrue(after_restart.snapshot()["blocked"])
        state = after_restart.command("reconcile", dict(ref, result="filled"))
        self.assertTrue(state["paused"])
        self.assertFalse(state["blocked"])
        self.assertEqual(state["orders"][0]["fill_price"], PLAN["price"])
        self.assertFalse(after_restart.command("resume")["paused"])
        self.assertEqual(len(after_restart.snapshot()["orders"]), 1)

    def test_reconcile_terminal_without_fill_never_resubmits(self):
        self.run_cmd("mode", {"mode": "auto"})
        unknown = self.run_cmd("submit", dict(PLAN, fault=True))["orders"][0]
        state = self.run_cmd("reconcile", {"id": unknown["id"], "result": "not_filled"})
        self.assertEqual(state["orders"][0]["status"], "cancelled")
        self.assertIsNone(state["orders"][0]["fill_price"])
        self.run_cmd("resume")
        self.assertEqual(self.run_cmd("submit", PLAN)["orders"], state["orders"])
        with self.assertRaises(ValueError):
            self.run_cmd("submit", dict(PLAN, signal_id="new_signal"))

    def test_same_intent_under_different_ids_or_timestamps(self):
        self.run_cmd("mode", {"mode": "auto"})
        initial = self.run_cmd("submit", PLAN)["orders"]
        alternate = dict(PLAN, symbol="mu", at="2026-04-15T14:30:00Z")
        self.assertEqual(self.run_cmd("submit", alternate)["orders"], initial)
        for change in (dict(qty=9), dict(price=142), dict(symbol="AAPL"), dict(signal_id="new")):
            with self.assertRaises(ValueError):
                self.run_cmd("submit", dict(alternate, **change))
        self.assertEqual(self.store.snapshot()["orders"], initial)
        self.assertEqual(initial[0]["status"], "filled")

    def test_concurrent_double_click(self):
        self.run_cmd("mode", {"mode": "auto"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.run_cmd("submit", PLAN), range(16)))
        self.assertTrue(all(r["orders"] == results[0]["orders"] for r in results))
        state = self.store.snapshot()
        self.assertEqual(len(state["orders"]), 1)
        self.assertEqual(sum(e["action"] == "duplicate" for e in state["events"]), 15)

    def test_bad_input_fails_closed(self):
        for change in (dict(qty=-1), dict(qty=0), dict(qty=True), dict(qty=2.2),
                       dict(price=float("nan")), dict(price=float("inf")), dict(price=0),
                       dict(at="09:40"), dict(at=None), dict(fault="yes"), dict(fault=True),
                       dict(signal_id=""), dict(symbol="MU / NVDA"), dict(side="SHORT")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_cmd("submit", dict(PLAN, **change))
        self.assertEqual(self.store.snapshot()["orders"], [])

    def test_rollback_on_audit_failure(self):
        self.run_cmd("mode", {"mode": "auto"})
        db = sqlite3.connect(self.path)
        try:
            db.execute("""CREATE TRIGGER fail_audit BEFORE INSERT ON audit
                          BEGIN SELECT RAISE(ABORT, 'fault'); END""")
            db.commit()
        finally:
            db.close()
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_cmd("submit", dict(PLAN, fault=True))
        state = self.store.snapshot()
        self.assertEqual(state["orders"], [])
        self.assertFalse(state["paused"] or state["blocked"])


if __name__ == "__main__":
    unittest.main()
