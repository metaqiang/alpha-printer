"""Pre-specified causal risk budgets for the locked V5 opportunity set.

TZ=UTC0 python3 -B -m experiments.risk6 --output /tmp/ap6risk.json

Keep the stock, side, limit and stop/target rules fixed. At 10:00 ET use only
the chosen stock's first 6 bars and its 20 previous opening volumes. Vary risk
between 0.10% and 0.20% of NAV before applying the existing drawdown brake.
Only the 497 development and 498 validation sessions are evaluated.
"""

import argparse
import csv
from datetime import datetime
from itertools import islice, pairwise
import json
from math import floor, isclose, log, sqrt
from pathlib import Path
from statistics import mean

from engine import BARS, WARM, Engine, ROOT, Settings, Tape, metrics
from strategies import weekly_stats

SYMBOLS = ('AAPL', 'AMD', 'INTC', 'MSFT', 'NVDA', 'TSLA')
STOP = 0.015
MODES = ('baseline', 'range', 'realized', 'volume', 'volume_realized')
PERIODS = (('development', 'devStress', WARM, WARM + 497), ('validation', 'stress', WARM + 497, WARM + 995))


def scale_for(bars, relative_volume, mode):
    """Lower size for excess movement or weaker participation, never increase it."""
    if len(bars) != 6:
        raise ValueError('Risk sizing requires six completed bars')
    opening = bars[0][1]
    spread = (max(b[2] for b in bars) - min(b[3] for b in bars)) / opening
    path = [opening, *(b[4] for b in bars)]
    sigma = sqrt(sum(log(y / x) ** 2 for x, y in pairwise(path)))
    realized = max(0.5, STOP / max(STOP, sigma))
    volume = min(1.0, max(0.5, relative_volume / 2))
    return {
        'baseline': 1.0,
        'range': max(0.5, STOP / max(STOP, spread)),
        'realized': realized,
        'volume': volume,
        'volume_realized': sqrt(realized * volume),
    }[mode]


class PrefixTape(Tape):
    def refs(self, d):
        if d not in self._refs:
            dates = self.days[d - WARM : d]
            assert len(dates) == 20 and all(date < self.days[d] for date in dates)
            self._refs[d] = {
                s: sum(sum(b[5] for b in series[day][:6]) for day in dates) / WARM
                for s, series in self.data.items()
            }
        return self._refs[d]


def read_prefix(folder):
    data = {}
    for s in SYMBOLS:
        series = data[s] = {}
        with (folder / (s + '.csv')).open(newline='') as f:
            rows = csv.reader(f)
            assert next(rows) == 'timestamp,open,high,low,close,volume'.split(',')
            for stamp, *values in islice(rows, 1015 * BARS):
                ts = datetime.fromisoformat(stamp)
                bars = series.setdefault(stamp[:10], [])
                assert stamp[:10] <= '2025-09-30' and ts.hour * 60 + ts.minute == 570 + len(bars) * 5
                bars.append((ts, *map(float, values)))
        assert len(series) == 1015 and all(len(rows) == BARS for rows in series.values())
    tape = PrefixTape(data)
    assert not tape.excluded and len(tape.days) == 1015
    assert tape.days[WARM] == '2021-10-01' and tape.days[WARM + 497] == '2023-09-28'
    assert tape.days[-1] == '2025-09-30'
    return tape


class BudgetExperiment(Engine):
    """Keep the V5 rule fixed even when the desk is updated to another model."""

    def _scan(self, i, refs):
        if i != 5 or self.halted or self.daily_halt:
            return
        eligible = []
        for symbol, rows in self.history.items():
            close = rows[-1][4]
            volume = sum(b[5] for b in rows)
            rv = volume / refs[symbol]
            weighted = sum(b[4] * b[5] for b in rows) / volume
            side = 1 if close > rows[0][1] else -1 if close < rows[0][1] else 0
            if rv >= 1.25 and side * (close - weighted) > 0:
                eligible.append((-rv, symbol, side, close))
        if not eligible:
            return
        negative_rv, symbol, side, px = min(eligible)
        factor = scale_for(self.history[symbol], -negative_rv, self.mode)
        brake = 0.5 if self.dd >= 0.04 else 1.0
        unit = (
            px
            * 1.005
            * (STOP + 2 * self.cfg.slip / 10000 + 0.00003 + (self.cfg.borrow / 36000 if side < 0 else 0))
            + 0.000195
        )
        risk = self.nav * self.cfg.risk / 100 * brake * factor
        qty = floor(
            min((risk - 2 * self.cfg.commission - 0.02) / unit, self.nav * 0.20 * brake / (px * 1.005))
        )
        if qty > 0:
            self.pending = dict(
                symbol=symbol,
                side=side,
                qty=qty,
                fraction=STOP,
                approved=True,
                limit=px * (1 + side * 0.005),
                due=self.index + 1 + self.cfg.delay,
                signal=self.clock,
                factor=factor,
            )

    def _enter(self, order, quote, stamp):
        super()._enter(order, quote, stamp)
        if self.position:
            self.position['target'] = self.position['entry'] * (1 + self.position['side'] * 0.025)


def evaluate(tape, mode, slip, a, b):
    cfg = Settings(symbols=SYMBOLS, short=True, delay=1, slip=slip)
    engine = BudgetExperiment(tape, cfg, a, b)
    engine.mode = mode
    engine.run()
    m = metrics(engine)
    middle = engine.daily[(b - a) // 2 - 1]['nav']
    path = [(t['symbol'], t['side'], t['opened'], t['exited'], t['exit']) for t in engine.trades]
    assert not engine.halted and not engine.position and engine.done
    assert all(0.5 <= t['factor'] <= 1 for t in engine.trades)
    result = dict(
        net=m['total'],
        count=m['trades'],
        shorts=sum(t['side'] < 0 for t in engine.trades),
        rate=weekly_stats(engine.daily)['rate'],
        month=weekly_stats(engine.daily, 30)['rate'],
        mdd=m['mdd'],
        sharpe=m['sharpe'],
        first=middle / cfg.capital - 1,
        second=engine.nav / middle - 1,
        meanFactor=mean(t['factor'] for t in engine.trades),
    )
    return result, path


def study():
    lock = json.loads((ROOT / 'experiments/locked5.json').read_text())
    assert tuple(lock['selected']['symbols']) == SYMBOLS
    tape = read_prefix(ROOT / 'data/market')
    out = {mode: {} for mode in MODES}
    for standard, stress, a, b in PERIODS:
        for slip, label in ((3, standard), (6, stress)):
            for mode in MODES:
                result, path = evaluate(tape, mode, slip, a, b)
                if mode == 'baseline':
                    reference = path
                    for field, expected in lock['selected'][label].items():
                        assert isclose(result[field], expected, abs_tol=1e-9), (
                            field,
                            result[field],
                            expected,
                        )
                else:
                    assert path == reference, 'Stock, fill or exit changed'
                out[mode][label] = result
    return dict(
        start=tape.days[WARM],
        split=tape.days[WARM + 497],
        end=tape.days[-1],
        symbols=SYMBOLS,
        results=out,
        liveApproved=False,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('/tmp/ap6risk.json'))
    args = parser.parse_args()
    report = study()
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    print('model  period  net  14d  mdd  sharpe  first  second  meanFactor')
    for name, stages in report['results'].items():
        for stage, row in stages.items():
            print(
                name,
                stage,
                *[
                    round(row[k], 5)
                    for k in ('net', 'rate', 'mdd', 'sharpe', 'first', 'second', 'meanFactor')
                ]
            )
