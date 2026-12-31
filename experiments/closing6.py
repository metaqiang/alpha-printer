"""Closing-interval stock adaptations, not a replication of ETF returns.

Run offline with TZ=UTC0 python3 -B -m experiments.closing6
Only the first 20 + 995 complete sessions are parsed by risk6.read_prefix.
"""

import json
from math import floor, isclose
from pathlib import Path
from statistics import mean

from backtests import _cagr, _coverage
from engine import BARS, ROOT, metrics
from experiments.risk6 import PERIODS, SYMBOLS, read_prefix
from opening_flow import FlowSettings, OpeningFlow, STOP, TARGET, THRESHOLD
from strategies import weekly_stats

PAPER = {
    'title': 'Market intraday momentum',
    'authors': ['Lei Gao', 'Yufeng Han', 'Sophia Zhengzi Li', 'Guofu Zhou'],
    'journal': 'Journal of Financial Economics 129(2), 2018, 394–414',
    'url': 'https://www.sciencedirect.com/science/article/pii/S0304405X18301351',
    'doi': 'https://doi.org/10.1016/j.jfineco.2018.05.009',
    'signal': 'ETF previous-close to 10:00 return as a predictor of closing-half-hour direction.',
}
RULES = {
    'stock': 'Follow each stock’s return from the previous full session close through 10:00.',
    'relative': 'Also require alignment with, and a larger move than, the equal-weight six-stock return.',
    'pullback': 'Require the 10:00–15:25 move to oppose the initial move without fully erasing it.',
}


class ClosingFlow(OpeningFlow):
    """Consume completed bars only. Keep inherited guards, fills, fees and 5m mark-to-market."""

    def _scan(self, i, refs):
        if i == 74 and self.position and not self.exit_next:
            self.exit_next = '15:45 定时退出'
        if i != 70 or self.frozen or self.daily_halt or self.position or self.pending or self.taken:
            return
        assert self.clock.endswith('15:25')
        if self.halted and self.cooldown:
            self.cooldown -= 1
            return
        previous = self.tape.days[self.start + self.index // BARS - 1]
        assert previous < self.day
        lag = {s: self.tape.data[s][previous][-1][4] for s in self.history}
        moves = {s: rows[5][4] / lag[s] - 1 for s, rows in self.history.items()}
        market = mean(moves.values())
        candidates = []
        for s, rows in self.history.items():
            assert len(rows) == 71
            move = moves[s]
            if not move:
                continue
            side = 1 if move > 0 else -1
            if self.model == 'relative' and not (side * market > 0 and side * (move - market) > 0):
                continue
            px = rows[-1][4]
            if self.model == 'pullback' and not (0 < side * (px / lag[s] - 1) < abs(move)):
                continue
            opening = rows[:6]
            rv = sum(row[5] for row in opening) / refs[s]
            if rv < THRESHOLD:
                continue
            factor, sigma = self.sizing(opening, rv)
            if self.halted and (rv < 1.50 or sigma > 0.025):
                continue
            candidates.append((-rv, s, side, px, factor))
        if not candidates:
            return
        neg_rv, s, side, px, factor = min(candidates)
        scale = 0.5 if self.reached(self.brake) else 1.0
        if self.halted:
            scale = 0.25
            if self.reached(self.trigger + 0.005):
                scale = 0.10
            if self.reached(self.trigger + 0.0075):
                scale = 0.02
        cfg = self.cfg
        budget = self.nav * cfg.risk / 100 * scale * factor
        cost = 2 * cfg.slip / 10000 + 0.00003 + (cfg.borrow / 36000 if side < 0 else 0)
        unit = px * 1.005 * (STOP + cost) + 0.000195
        qty = floor(
            min((budget - 2 * cfg.commission - 0.02) / unit, self.nav * self.cap * scale / (px * 1.005))
        )
        if qty < 1:
            return
        if self.halted:
            self.probing = True
            self.halted = False
        self.pending = dict(
            probeScale=scale if self.probing else None,
            symbol=s,
            side=side,
            qty=qty,
            reference=px,
            limit=px * (1 + side * 0.005),
            fraction=STOP,
            rv=-neg_rv,
            signal=self.clock,
            due=self.index + 1 + cfg.delay,
            approved=True,
            model=self.model,
            riskBudget=budget,
            riskFactor=factor,
        )


def evaluate(tape, model, slip, start, end):
    cfg = FlowSettings(symbols=SYMBOLS, short=True, delay=1, risk=0.90, slip=slip, borrow=5)
    e = ClosingFlow(tape, cfg, start, end)
    e.model = model
    e.run()
    m = metrics(e)
    assert e.cap == 0.65 and e.done and not e.position and not e.pending
    assert m['days'] == end - start and len(e.curve) == BARS * m['days']
    assert isclose(sum(t['pnl'] for t in e.trades), m['pnl'], abs_tol=1e-5)
    for t in e.trades:
        assert t['signal'].endswith('15:25') and t['opened'].endswith('15:30')
        assert t['opened'][:10] == t['exited'][:10] and t['exited'][-5:] <= '15:45'
    windows = weekly_stats(e.daily, 14)
    coverage = _coverage(tape, m['start'], m['end'])
    assert not coverage['excluded'] and not coverage['unverified']
    return dict(
        start=m['start'],
        end=m['end'],
        days=m['days'],
        net=m['total'],
        pnl=m['pnl'],
        cagr=_cagr(m['total'], m['start'], m['end'], coverage),
        mdd=m['mdd'],
        sharpe=m['sharpe'],
        trades=m['trades'],
        shorts=sum(t['side'] < 0 for t in e.trades),
        rejected=len(e.rejections),
        rate14=windows['rate'],
        windows14=windows['count'],
        positive14=windows['positive'],
        pauses=e.pauses,
        fees=m['fees'],
        slippage=m['impact'],
    )


def study():
    tape = read_prefix(ROOT / 'data/market')
    results = {k: {} for k in RULES}
    for standard, stress, start, end in PERIODS:
        for section, slip in ((standard, 3), (stress, 6)):
            for model in RULES:
                results[model][section] = evaluate(tape, model, slip, start, end)
    return dict(
        paper=PAPER,
        rules=RULES,
        symbols=SYMBOLS,
        warmup=20,
        sessions=995,
        selection='Highest opening volume vs preceding 20-session average, at least 1.25x; ticker breaks ties.',
        timing='New York time. Decide 15:25, enter 15:30, flat by 15:45. Five-minute marks. Full sessions only.',
        assumptions=dict(
            capital=50000,
            risk=0.009,
            cap=0.65,
            stop=STOP,
            target=TARGET,
            slipBps=3,
            stressBps=6,
            delayMinutes=5,
            annualBorrow=0.05,
            commission=0,
            sellerFee='engine.charge',
        ),
        metricNotes='Independent accounts. Geometric CAGR, net fractions, daily annualized Sharpe, overlapping 14 calendar days including flats.',
        limitations='Fixed stock basket. Previous close is the last available full session, skipping abbreviated sessions. The stock universe and exit cutoff differ from the ETF study.',
        results=results,
        liveApproved=False,
    )


if __name__ == '__main__':
    report = study()
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    )
    for name, segments in report['results'].items():
        for section, m in segments.items():
            print(
                name,
                section,
                *(round(m[k], 5) for k in ('net', 'cagr', 'mdd', 'sharpe', 'trades', 'rate14', 'pauses'))
            )
