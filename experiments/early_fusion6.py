"""Independent backward stress test for transfer6's locked unconfirmed sizing.

TZ=UTC0 python3 -B -m experiments.early_fusion6 --cache /tmp/ap6early.npz
"""

import argparse
from datetime import date
from hashlib import sha256
import json
from math import floor, isclose, isfinite, prod
from pathlib import Path

from backtests import annual_performance
from engine import BARS, ROOT, WARM, Engine, metrics
from experiments.early_audit6 import EarlierRun, SCENARIOS, grid
from experiments.early_target6 import TARGET, decide
from experiments.risk6 import BudgetExperiment, SYMBOLS, STOP, read_prefix, scale_for
from experiments.transfer6 import Fusion
from opening_flow import FlowSettings
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent
MODE = 'unconfirmed'


def discount(tape, d, symbol, bars, side):
    """Independently calculate the locked opening extension and confirmation."""
    old = [tape.data[symbol][day] for day in tape.days[d - WARM : d]]
    assert len(old) == WARM and len(bars) == 6
    opening, first_close, last = bars[0][1], bars[0][4], bars[5][4]
    previous = old[-1][-1][4]
    width = sum(abs(r[5][4] / r[0][1] - 1) for r in old[-14:]) / 14
    anchor = max(previous, opening) if side > 0 else min(previous, opening)
    distance = side * (anchor * (1 + side * width) - opening)
    assert isfinite(distance) and distance > 0
    progress = side * (last - opening) / distance
    bound = bars[0][2] if side > 0 else bars[0][3]
    confirms = (
        side * (first_close - opening) > 0
        and side * (last - bound) > 0
        and bars[0][5] * WARM > sum(r[0][5] for r in old)
    )
    return 1.0 if progress <= 1 or confirms else max(0.5, 1.0 / progress)


class Audit(EarlierRun):
    """Keep prior study's missing-quote handling and permanent 11% stop."""

    def __init__(self, tape, slip, case, end=None):
        super().__init__(tape, MODE, slip, case)
        if end is not None:
            self.end = end
            self.n = (end - self.start) * BARS
        self.no_close = []
        self.halt_at = None
        self.brakes = set()

    def step(self):
        # Prefix CSVs contain complete 5-minute bars, without 1-minute masks.
        return super().step() if hasattr(self.tape, 'counts') else Engine.step(self)

    def _enter(self, p, quote, stamp):
        if hasattr(self.tape, 'counts'):
            super()._enter(p, quote, stamp)
        else:
            BudgetExperiment._enter(self, p, quote, stamp)

    def _guard(self):
        self.daily_halt |= self.nav <= self.open_nav * (1 - TARGET.day_limit)
        if self.daily_halt:
            self.brakes.add(self.day)
        if not self.halted and self.dd + 1e-12 >= TARGET.halt_at:
            self.halted = True
            self.halt_at = self.clock

    def _scan(self, i, refs):
        if i != 5:
            return
        d = self.start + self.index // BARS
        assert self.day == self.tape.days[d] and self.clock.endswith('10:00')
        previous = self.tape.days[d - 1]
        if any(not isfinite(self.tape.data[s][previous][-1][4]) for s in SYMBOLS):
            self.no_close.append(self.day)
            self.skipped.append(self.day)
            return
        # decide excludes any missing current or prior 20 opening windows,
        # and commits to one name and direction before the multiplier is known.
        p = decide(self, d, TARGET)
        if not p or self.daily_halt:
            return
        symbol, side = p['symbol'], p['side']
        bars = self.history[symbol]
        factor = discount(self.tape, d, symbol, bars, side)
        budget = p['riskBudget'] * factor
        unit = bars[-1][4] * 1.005 * (
            STOP + 2 * self.cfg.slip / 10000 + 0.00003 + (self.cfg.borrow / 36000 if side < 0 else 0)
        ) + 0.000195
        # An extra haircut cannot raise the original nominal cap.
        qty = min(p['qty'], floor((budget - 2 * self.cfg.commission - 0.02) / unit))
        if qty:
            self.pending = dict(p, approved=True, due=self.index + 1 + self.cfg.delay,
                                riskBudget=budget, qty=qty, discount=factor)


def verify():
    """Before touching the older archive compare every fill and 5-minute mark."""
    tape = read_prefix(ROOT / 'data' / 'market')
    end = WARM + 90
    checks = []
    for slip in (3, 6):
        cfg = FlowSettings(symbols=SYMBOLS, risk=TARGET.risk_pct, short=True, delay=1, slip=slip)
        reference = Fusion(tape, cfg, WARM, end, MODE).run()
        replay = Audit(tape, slip, 'stop', end).run()
        assert not reference.pauses and not replay.halted and not replay.skipped
        assert replay.curve == reference.curve and replay.daily == reference.daily
        assert replay.rejections == reference.rejections
        for a, b in zip(replay.trades, reference.trades, strict=True):
            for key in ('opened', 'exited', 'entry', 'exit', 'symbol', 'side', 'qty', 'reason', 'pnl'):
                assert a[key] == b[key], (key, a, b)
            assert isclose(a['riskBudget'], b['riskBudget'], abs_tol=1e-9)
        smaller = sum(t['discount'] < 1 for t in replay.trades)
        assert 0 < smaller < len(replay.trades)
        checks.append(dict(first=tape.days[WARM], last=tape.days[end - 1], slip=slip,
                           fills=len(replay.trades), discounted=smaller, matchingMarks=len(replay.curve)))
    return checks


class WithRecovery(Fusion):
    """Check the executable recovery path against the independent no-recovery control."""

    def __init__(self, tape, slip, case):
        cfg = FlowSettings(symbols=SYMBOLS, risk=TARGET.risk_pct, short=True, delay=1, slip=slip)
        super().__init__(tape, cfg, WARM, len(tape.days), MODE)
        self.case = case
        self.halt_at = None
        self.skipped = []
        self.gaps = []

    def _scan(self, i, refs):
        if i == 5:
            d = self.start + self.index // BARS
            previous = self.tape.days[d - 1]
            if any(not isfinite(refs[s]) or not isfinite(self.tape.data[s][previous][-1][4])
                   or not all(isfinite(b[5]) and b[5] > 0 for b in self.history[s]) for s in SYMBOLS):
                self.skipped.append(self.day)
                return
        super()._scan(i, refs)

    def sizing(self, bars, rv):
        factor, sigma = super().sizing(bars, rv)
        side = 1 if bars[-1][4] > bars[0][1] else -1
        d = self.start + self.index // BARS
        ratio = discount(self.tape, d, next(iter(self.seen)), bars, side)
        assert isclose(factor, scale_for(bars, rv, 'volume_realized') * ratio, abs_tol=1e-12)
        return factor, sigma

    def step(self):
        if self.done:
            return False
        day, i = divmod(self.index, BARS)
        d = self.start + day
        if self.pending and self.index >= self.pending['due']:
            assert self.tape.starts[d, SYMBOLS.index(self.pending['symbol']), i]
        if self.position and not self.tape.counts[d, SYMBOLS.index(self.position['symbol']), i]:
            self.gaps.append(self.day)
            self._exit(self.position[self.case], self.day + ' unknown', 'Missing OHLCV')
        advanced = super().step()
        if self.halted and not self.halt_at:
            self.halt_at = self.clock
        return advanced


def recovery_check(e, span, slip, case):
    path = WithRecovery(e.tape, slip, case).run()
    assert path.skipped == e.skipped and path.halt_at == e.halt_at
    assert path.gaps == [x['day'] for x in e.missing]
    through = next((i + 1 for i, row in enumerate(e.curve) if row[0] == e.halt_at), len(e.curve))
    assert path.curve[:through] == e.curve[:through]
    m = metrics(path)
    assert isclose(m['pnl'], sum(t['pnl'] for t in path.trades), abs_tol=1e-6)
    return dict(
        net=m['total'], cagr=(1 + m['total']) ** (365.25 / span) - 1, mdd=m['mdd'], sharpe=m['sharpe'],
        rate14=weekly_stats(path.daily)['rate'], trades=m['trades'], fees=path.fees, slippage=path.slippage,
        pnl=m['pnl'], skipped=len(path.skipped), rejections=len(path.rejections),
        shorts=sum(t['side'] < 0 for t in path.trades), pauses=path.pauses, probes=path.probes,
        firstHalt=path.halt_at, haltedAtEnd=path.halted, matchingMarks=through, years=annual_performance(path),
    )


def evaluate(tape, coverage, slip, case):
    e = Audit(tape, slip, case).run()
    assert e.done and not e.position and not e.pending
    assert set(e.skipped) == set(coverage['skippedDates']) | set(e.no_close)
    assert all(r['ret'] == 0 for r in e.daily if r['day'] in e.skipped
               or e.halt_at and r['day'] > e.halt_at[:10])
    assert all(t['opened'].endswith('10:05') and t['signal'].endswith('10:00')
               and t['qty'] * t['entry'] <= t['preTradeNAV'] * TARGET.nominal_pct / 100
               and 0.5 <= t['discount'] <= 1 for t in e.trades)
    m = metrics(e)
    years = annual_performance(e)
    assert sum(y['trades'] for y in years) == m['trades']
    assert isclose(m['pnl'], sum(t['pnl'] for t in e.trades), abs_tol=1e-6)
    assert isclose(prod(1 + y['total'] for y in years), 1 + m['total'], abs_tol=1e-10)
    span = (date.fromisoformat(m['end']) - date.fromisoformat(m['start'])).days + 1
    result = dict(
        net=m['total'], cagr=(1 + m['total']) ** (365.25 / span) - 1,
        mdd=e.maxdd, sharpe=m['sharpe'], rate14=weekly_stats(e.daily)['rate'],
        trades=m['trades'], shorts=sum(t['side'] < 0 for t in e.trades),
        discounted=sum(t['discount'] < 1 for t in e.trades), downsizedTrades=sum(t['reduced'] for t in e.trades),
        pnl=m['pnl'], fees=e.fees, slippage=e.slippage, rejections=len(e.rejections),
        haltedAt=e.halt_at, haltedSessions=sum(d['day'] > e.halt_at[:10] for d in e.daily) if e.halt_at else 0,
        dailyBrakes=len(e.brakes), skipped=len(e.skipped), noPreviousClose=e.no_close,
        unknownWhileHeld=e.missing, sparseDuringHold=e.sparse, years=years,
        withRecovery=recovery_check(e, span, slip, case),
    )
    print(slip, case, *(round(result[k], 6) for k in ('net', 'cagr', 'mdd', 'sharpe', 'rate14', 'trades')),
          e.halt_at, flush=True)
    return result


def study(path):
    selection = (HERE / 'transfer6.json').read_bytes()
    assert json.loads(selection)['selected'] == MODE
    checks = verify()
    tape, coverage = grid(path)
    assert coverage == json.loads((HERE / 'early6.json').read_text())['coverage']
    results = {
        label: {case: evaluate(tape, coverage, slip, case) for case in SCENARIOS}
        for label, slip in (('base', 3), ('double', 6))
    }
    resumed = {
        label: {case: row.pop('withRecovery') for case, row in scenarios.items()}
        for label, scenarios in results.items()
    }
    return dict(
        name='不恢复对照', selected=MODE, selectionSha256=sha256(selection).hexdigest(),
        recovery=False, liveApproved=False, symbols=SYMBOLS, limits=vars(TARGET),
        first=coverage['first'], last=coverage['last'], days=coverage['days'],
        gridDigest=coverage['gridDigest'], verification=checks,
        assumptions=[
            'Backward sensitivity only. Six stocks and unconfirmed were selected using later dates.',
            'Only completed 5-minute observations. At 10 ET skip missing current or past 20 openings or previous full-session close.',
            'No interpolation. Nonempty sparse candles use observed prices. Missing positions settle hypothetically at stop or target.',
            'Discount only beyond the 14-session opening band without ORB5 confirmation. Never increase exposure.',
            '3 or 6 bp each side. Delay 5 minutes. Both directions. Modeled sale fees and 5% annual borrow.',
            'Permanent 11% halt, 8% brake and 1.25% daily stop. No recovery in this independent control.',
            'resumed separately reports the locked Fusion replay with OpeningFlow recovery enabled.',
            'CAGR uses inclusive days and 365.25. Calendar years reset annual peaks. Flat days stay in all windows.',
        ], results=results, resumed=resumed,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', type=Path, default=Path('/tmp/ap6early.npz'))
    args = parser.parse_args()
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(study(args.cache), ensure_ascii=False, indent=2, allow_nan=False) + '\n')
