"""Three fixed, close-confirmed Stocks in Play variants. Run via python -B -m experiments.orb6."""

from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

from engine import BARS, ROOT, WARM, metrics
from opening_flow import DEFAULT, FlowSettings, OpeningFlow, OpeningPanel
from strategies import weekly_stats


SOURCES = [
    'https://concretumgroup.com/a-profitable-day-trading-strategy-for-the-u-s-equity-market/',
    'https://concretumgroup.com/wp-content/uploads/2026/02/A-Profitable-Day-Trading-Strategy-For-The-U.S.-Equity-Market.pdf#page=15',
]
CASES = {
    'control': 'Unmodified OpeningFlow, 10:00 ET scan.',
    'orb5': '5-minute opening range. Its volume must exceed the prior 20-session same-window mean.',
    'orb15': '15-minute opening range with the same relative-volume condition.',
    'orb15_sustained': 'ORB15, plus second-quarter-hour relative volume at least as high as the first.',
}
SPLIT = WARM + 497
END = SPLIT + 498


def load():
    """Read exactly the six symbols' prefixes. Keep later data outside all calculations and hashes."""
    panel, digests = {}, {}
    for symbol in DEFAULT:
        data = panel[symbol] = {}
        h = sha256()
        with (ROOT / 'data' / 'market' / f'{symbol}.csv').open('rb') as stream:
            header = next(stream)
            assert header.strip() == b'timestamp,open,high,low,close,volume'
            h.update(header)
            for i in range(END * BARS):
                line = next(stream)
                h.update(line)
                stamp, *values = line.strip().split(b',')
                ts = datetime.fromisoformat(stamp.decode())
                day = ts.date().isoformat()
                rows = data.setdefault(day, [])
                assert len(rows) == i % BARS and ts.hour * 60 + ts.minute == 570 + 5 * len(rows)
                rows.append((ts, *map(float, values)))
        digests[symbol] = h.hexdigest()
    panel = OpeningPanel(panel)
    assert len(panel.days) == END and not panel.excluded
    assert panel.days[WARM] == '2021-10-01' and panel.days[SPLIT] == '2023-09-28'
    assert panel.days[-1] == '2025-09-30'
    return panel, digests


class Breakout(OpeningFlow):
    """Filter the eligible names only. Let OpeningFlow execute, rank, size and recover."""

    quotes = False

    def permits(self, symbol):
        bars = self.history[symbol]
        assert len(bars) == 6
        n = 1 if self.variant == 'orb5' else 3
        initial = bars[:n]
        direction = initial[-1][4] - initial[0][1]
        close = bars[-1][4]
        if not (
            (direction > 0 and close > max(b[2] for b in initial))
            or (direction < 0 and close < min(b[3] for b in initial))
        ):
            return False
        d = self.start + self.index // BARS
        previous = [self.tape.data[symbol][day][:6] for day in self.tape.days[d - WARM : d]]

        def relative(a, z):
            current = sum(b[5] for b in bars[a:z])
            return current * WARM / sum(b[5] for session in previous for b in session[a:z])

        opening = relative(0, n)
        return opening > 1 and (self.variant != 'orb15_sustained' or relative(3, 6) >= opening)

    def _scan(self, i, refs):
        if i != 5:
            return
        original = self.universe
        try:
            if self.variant != 'control':
                self.universe = {s for s in original if self.permits(s)}
            super()._scan(i, refs)
        finally:
            self.universe = original


def replay(tape, variant, start, end, slip):
    assert variant in CASES and WARM <= start < end <= END
    cfg = FlowSettings(risk=0.90, symbols=DEFAULT, short=True, slip=slip, delay=1, borrow=5)
    e = Breakout(tape, cfg, start, end)
    e.variant = variant
    e.run()
    assert e.done and len(e.daily) == end - start
    assert all(t['opened'].endswith('10:05') and type(t['qty']) is int for t in e.trades)
    report = metrics(e)
    span = date.fromisoformat(report['end']) - date.fromisoformat(report['start']) + timedelta(days=1)
    windows = weekly_stats(e.daily, 14)
    return dict(
        start=report['start'], end=report['end'], days=report['days'],
        nett=report['total'], pnl=report['pnl'], cagr=(e.nav / cfg.capital) ** (365.25 / span.days) - 1,
        mdd=e.maxdd, sharpe=report['sharpe'], trades=len(e.trades),
        shorts=sum(t['side'] < 0 for t in e.trades), pauses=e.pauses, probes=e.probes,
        halted=e.halted, rate14=windows['rate'], positive14=windows['positive'], windows14=windows['count'],
        slippage=e.slippage, fees=e.fees, rejections=len(e.rejections),
    )


def study():
    tape, digests = load()
    results = {}
    for variant in CASES:
        series = results[variant] = {}
        for phase, a, z in (('development', WARM, SPLIT), ('validation', SPLIT, END)):
            series[phase] = {}
            for cost, slip in (('base', 3), ('double', 6)):
                r = series[phase][cost] = replay(tape, variant, a, z, slip)
                print(variant, phase, slip, *(round(r[k], 5) for k in
                      ('nett', 'cagr', 'mdd', 'sharpe', 'trades', 'rate14', 'pauses')), flush=True)
    return dict(
        authors=['Carlo Zarattini', 'Andrea Barbon', 'Andrew Aziz'],
        title='A Profitable Day Trading Strategy For The U.S. Equity Market', sources=SOURCES,
        symbols=DEFAULT, prefixSha256=digests, variants=CASES, liveApproved=False,
        assumptions=[
            'Adaptation only. At 10:00 ET require a close outside the original range in its own direction.',
            'OpeningFlow retains its half-hour VWAP alignment, 1.25x volume gate and relative-volume ranking.',
            'The sustained-volume innovation tests whether participation extends beyond the opening auction.',
            'USD 50000 independently per segment. The prior 20 sessions provide opening volume references.',
            'One long or short per day. Integer shares. One complete bar wait, earliest fill 10:05 ET.',
            '3 or 6 bp per side, modeled sale fees and 5% annualized borrow. No locate availability data.',
            'Risk 0.90%, cap 65%, 1.5% stop and 2.5% target. OpeningFlow recovery and 5-minute marks.',
            'nett is net fractional return. CAGR uses elapsed inclusive days and 365.25. Sharpe uses daily returns.',
            'rate14 includes flat rolling 14-calendar-day windows. Fixed six-stock pool. No final-year review.',
        ],
        results=results,
    )


if __name__ == '__main__':
    Path(__file__).with_suffix('.json').write_text(json.dumps(study(), indent=2, allow_nan=False) + '\n')
