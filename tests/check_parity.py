"""Offline cross-runtime regression. Run python3 tests/check_parity.py with Deno 2."""
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import Engine, Settings, metrics
from research import panel


CASES = {
    "archive": {"baseline": Settings()},
    "sample": {
        "baseline": Settings(),
        "long-short": Settings(short=True),
        "costs-delay": Settings(short=True, delay=1, commission=2.5, slip=7,
                                risk=.15, borrow=12.4),
        "manual": Settings(symbols=("NVDA",), short=True, delay=2),
        "freeze-exit": Settings(short=True),
        "no-budget": Settings(capital=1000, commission=45),
    },
}

# Inline the validated local tape in stdin, rather than starting a web server or
# giving the JS runner permission to fetch data. No generated HTML is needed.
JS = """
import './web/engine.js';
for (const [name, config] of Object.entries(cases)) {
  const e = new Engine(tape, config);
  const orders = [], holdings = [], ledger = [];
  e.manual = name === 'manual';
  while (e.step()) {
    if (e.pending) orders.push([e.index, {...e.pending}]);
    const p = e.position;
    if (p) holdings.push([e.index, p.symbol, p.side, p.qty, p.entry, p.entry_fee,
                          p.stop, p.target, p.mark, p.floating]);
    ledger.push([e.cash, e.nav, e.fees, e.slippage, e.dd, e.daily_halt, e.halted]);
    if (e.waiting) {
      if (e.step()) throw Error('Advanced during manual confirmation');
      e.decide(e.decisions.length % 2 === 0);
    }
    if (name === 'freeze-exit' && p && !e.frozen) {
      e.pause_entries();
      e.exit_next = '手动平仓';
    }
  }
  if (!e.done) throw Error('Early stop: ' + name);
  const {events, trades, rejections, daily, curve, decisions, last, frozen} = e;
  console.log(JSON.stringify({name, orders, holdings, ledger, events, trades, rejections, daily,
                              curve, decisions, last, frozen, metrics:metrics(e)}));
}
"""


def javascript(deno, tape, cases):
    data = {s: [[b[1:] for b in tape.data[s][d]] for d in tape.days] for s in tape.symbols}
    t = dict(symbols=tape.symbols, days=tape.days, split=tape.split, data=data)
    params = {k: asdict(v) for k, v in cases.items()}
    source = ("const tape=" + json.dumps(t, allow_nan=False, separators=(",", ":")) +
              ";const cases=" + json.dumps(params, allow_nan=False) + ";\n" + JS)
    out = subprocess.check_output(
        [deno, "run", "--no-config", "--no-lock", "--no-remote", "--cached-only",
         "--no-prompt", "--deny-net", "--ext=js", "-"],
        cwd=ROOT, input=source.encode(), timeout=120,
        env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"},
    )
    return out.splitlines()


def python(tape, name, config):
    e = Engine(tape, config)
    e.manual = name == "manual"
    orders, holdings, ledger = [], [], []
    while e.step():
        # Copy before decide() mutates this intent. Capture cancelled/unfilled signals too.
        if e.pending:
            orders.append([e.index, e.pending.copy()])
        p = e.position
        if p:
            holdings.append([e.index, p["symbol"], p["side"], p["qty"], p["entry"],
                             p["entry_fee"], p["stop"], p["target"], p["mark"], p["floating"]])
        ledger.append([e.cash, e.nav, e.fees, e.slippage, e.dd, e.daily_halt, e.halted])
        if e.waiting:
            if e.step():
                raise AssertionError("Advanced during manual confirmation")
            e.decide(len(e.decisions) % 2 == 0)
        if name == "freeze-exit" and p and not e.frozen:
            e.pause_entries()
            e.exit_next = "手动平仓"
    if not e.done or len(ledger) != e.n:
        raise AssertionError(f"Incomplete replay for {name}")
    if name == "manual" and {action for _, action in e.decisions} != {"accept", "skip"}:
        raise AssertionError("Manual case did not exercise both decisions")
    if name == "freeze-exit" and not any(t["reason"] == "手动平仓" for t in e.trades):
        raise AssertionError("Manual liquidation was not exercised")
    if name == "long-short" and {t["side"] for t in e.trades} != {1, -1}:
        raise AssertionError("Expected long and short fills")
    if (name == "no-budget") != (not e.trades):
        raise AssertionError(f"Unexpected fill coverage for {name}")
    if name == "costs-delay" and not e.rejections:
        raise AssertionError("Delayed replay did not exercise limit rejection")
    plans = {(p["signal"], p["symbol"]): p for _, p in orders}
    for trade in e.trades:
        plan = plans[trade["signal"], trade["symbol"]]
        if trade["qty"] != plan["qty"] or plan["side"] * (trade["entry"] - plan["limit"]) > 0:
            raise AssertionError(f"Fill violated the original order: {trade}")
    return dict(name=name, orders=orders, holdings=holdings, ledger=ledger,
                events=e.events, trades=e.trades, rejections=e.rejections, daily=e.daily, curve=e.curve,
                decisions=[list(x) for x in e.decisions], last=e.last, frozen=e.frozen,
                metrics=metrics(e))


def compare(a, b, path):
    """Report the first different value, without dumping the entire equity curve."""
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            raise AssertionError(f"{path}: keys differ {a.keys() ^ b.keys()}")
        for k in a:
            compare(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            raise AssertionError(f"{path}: Python length {len(a)}, JS length {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            compare(x, y, f"{path}[{i}]")
    elif type(a) in (int, float) and type(b) in (int, float):
        # Summary statistics may round at different intermediate steps. Require
        # identical fills, costs, holdings, balances, drawdowns and order intents.
        if a == b or (".metrics." in path and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)):
            return
        raise AssertionError(f"{path}: Python {a!r}, JS {b!r}")
    elif type(a) is not type(b) or a != b:
        raise AssertionError(f"{path}: Python {a!r}, JS {b!r}")


def main():
    deno = shutil.which("deno")
    if not deno:
        raise SystemExit("Deno 2 is required for the offline JS comparison.")
    for dataset, cases in CASES.items():
        t = panel(dataset)
        lines = javascript(deno, t, cases)
        for (name, config), raw in zip(cases.items(), lines, strict=True):
            result = python(t, name, config)
            compare(result, json.loads(raw), f"{dataset}/{name}")
            print(f"PASS {dataset}/{name}: {len(result['curve'])} bars, "
                  f"{len(result['trades'])} trades, {len(result['rejections'])} rejections, "
                  f"{len(result['decisions'])} decisions",
                  flush=True)


if __name__ == "__main__":
    main()
