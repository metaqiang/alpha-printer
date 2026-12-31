"""Emit immutable API fixtures for check_desk.js. No sockets or persistent account."""

from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desk
from engine import NAMES, Settings
from marketdata import ET
from runtime import PaperRuntime


def generate():
    states, studies = {}, {}
    setup = dict(
        token='temporary-desk-test-only',
        broker=False,
        stocks=NAMES,
        datasets=desk.datasets(),
        defaults=asdict(Settings()),
        today=datetime.now(ET).date().isoformat(),
    )
    report = desk.report('archive')
    with TemporaryDirectory() as tmp, closing(PaperRuntime(tmp)) as rt, rt.lock:
        # Hold the reentrant lock across each scenario: simulated time is moved by
        # _step() alone, so the worker cannot race assertions during slow CI runs.
        def act(action, **params):
            rt.command(dict(session=rt.session, action=action, **params))

        def advance(n):
            for _ in range(n):
                assert rt.running and rt._step()

        def collect(tag, all_symbols=False):
            base = desk.snapshot(rt)
            states[tag] = {'': base}
            if all_symbols:
                for symbol in rt.engine.tape.symbols:
                    states[tag][symbol] = desk.snapshot(rt, symbol)
            return base

        collect('idle')
        act('play')
        collect('playing')
        advance(12)
        active = collect('active', True)
        assert active['running'] and active['events'] and active['account'] != active['config']['capital']
        for symbol in rt.engine.tape.symbols:
            studies[symbol] = desk.study(rt, symbol, '')
        advance(9)
        collect('continued', True)
        act('pause')
        collect('paused')

        act('reset', key='archive')
        collect('fresh')
        act('manual', manual=True)
        collect('manual')
        act('play')
        for _ in range(78):
            if rt.engine.waiting:
                break
            advance(1)
        wait = collect('waiting')
        assert wait['waiting'] and not wait['running']
        act('accept', signal=wait['pending']['signal'])
        advance(1)
        filled = collect('filled')
        assert filled['running'] and filled['events'] and not filled['waiting']
        act('pause')
        collect('manualPaused')
        act('fault')
        collect('blocked')
        act('reconcile', outcome='canceled')
        collect('reconciled')
    return dict(setup=setup, report=report, states=states, studies=studies)


if __name__ == '__main__':
    json.dump(generate(), sys.stdout, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
