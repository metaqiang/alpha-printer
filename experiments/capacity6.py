"""Offline V6 risk capacity sensitivity. No strategy selection or account writes.

TZ=UTC0 python3 -B -m experiments.capacity6

All sizes are measured as a percentage of equity. The application settings and
limits remain untouched. The original engine decides signals, executions,
stops, fees, mark-to-market, daily brakes and permanent drawdown halts.
"""

from hashlib import sha256
import json
from math import floor, isclose, prod
from pathlib import Path

from backtests import annual_performance
from engine import Settings, WARM, metrics
import opening_flow as flow
from strategies import weekly_stats

HERE = Path(__file__).resolve().parent
PRESETS = ((0.20, 20), (0.60, 50), (0.80, 65), (1.00, 80))


class CapacityFlow(flow.OpeningFlow):
    quotes = False

    def __init__(self, tape, cfg, start, end, risk_pct=0.20, notional_pct=20):
        super().__init__(tape, cfg, start, end)
        if (risk_pct, notional_pct) not in PRESETS or cfg.risk != 0.20:
            raise ValueError('Only fixed study presets are supported')
        self.risk_pct = risk_pct
        self.notional_pct = notional_pct

    def _scan(self, i, refs):
        # Keep the historical permanent-stop rule intact for this control.
        if self.halted:
            return
        super()._scan(i, refs)
        if i != 5 or not self.pending:
            return
        p = self.pending
        px = p['reference']
        brake = 0.5 if self.dd >= 0.04 else 1.0
        budget = self.nav * self.risk_pct / 100 * brake * p['riskFactor']
        nominal = self.nav * self.notional_pct / 100 * brake
        borrow = self.cfg.borrow / 36000 if p['side'] < 0 else 0
        unit = px * 1.005 * (flow.STOP + 2 * self.cfg.slip / 10000 + 0.00003 + borrow) + 0.000195
        qty = floor(min((budget - 2 * self.cfg.commission - 0.02) / unit, nominal / (px * 1.005)))
        if self.risk_pct == 0.20:
            assert qty == p['qty'] and isclose(budget, p['riskBudget'])
        assert qty >= p['qty'] > 0
        p.update(qty=qty, riskBudget=budget, reduced=brake < 1, preTradeNAV=self.nav)


def simulate(tape, start, end, stage, risk, nominal, slip):
    from datetime import date

    cfg = Settings(symbols=flow.DEFAULT, short=True, delay=1, slip=slip)
    e = CapacityFlow(tape, cfg, start, end, risk, nominal)
    halt_at = None
    daily_brakes = set()
    marked = 0
    while e.step():
        if e.position:
            marked = max(marked, e.position['qty'] * e.position['mark'] / e.nav)
        if e.halted and halt_at is None:
            halt_at = e.clock
        if e.daily_halt:
            daily_brakes.add(e.day)
    assert e.done and not e.position and not e.pending
    stats = metrics(e)
    assert isclose(stats['pnl'], sum(t['pnl'] for t in e.trades), abs_tol=1e-7)
    exposure = max(t['qty'] * t['entry'] / t['preTradeNAV'] for t in e.trades)
    assert max(exposure, marked) <= 1.0
    span = (date.fromisoformat(stats['end']) - date.fromisoformat(stats['start'])).days + 1
    years = {'full': 5.0, 'confirmation': 1.0}.get(stage, span / 365.25)
    annual = annual_performance(e)
    assert isclose(prod(1 + y['total'] for y in annual), 1 + stats['total'])
    full_years = [y for y in annual if y['start'][5:7] == '01' and y['end'][5:7] == '12']
    return dict(
        start=stats['start'],
        end=stats['end'],
        days=stats['days'],
        net=stats['total'],
        cagr=(1 + stats['total']) ** (1 / years) - 1,
        sharpe=stats['sharpe'],
        mdd=stats['mdd'],
        rate14=weekly_stats(e.daily)['rate'],
        trades=len(e.trades),
        peakEntryWeight=exposure,
        peakCloseWeight=marked,
        maxRiskBudget=max(t['riskBudget'] / t['preTradeNAV'] for t in e.trades),
        worstDailyReturn=min(row['ret'] for row in e.daily),
        downsizedTrades=sum(t['reduced'] for t in e.trades),
        dailyBrakes=len(daily_brakes),
        riskExits=sum(t['reason'] == '风险熔断' for t in e.trades),
        haltedAt=halt_at,
        lastExit=e.trades[-1]['exited'],
        haltedSessions=sum(d['day'] > halt_at[:10] for d in e.daily) if halt_at else 0,
        fullCalendarYears=len(full_years),
        yearsWithNetAtLeast10Pct=sum(y['total'] >= 0.10 for y in full_years),
        annualTargetMet=(
            (all(y['total'] >= 0.10 for y in full_years) and stats['mdd'] < 0.10) if full_years else None
        ),
        years=annual,
    )


def study():
    frozen = json.loads((HERE / 'validated6.json').read_text())
    assert frozen['locked'] == sha256((HERE / 'locked6.json').read_bytes()).hexdigest()
    assert tuple(frozen['full']['base']['settings']['symbols']) == flow.DEFAULT
    panel = flow.panel()
    if panel.fingerprint != frozen['data']:
        raise ValueError('Original V6 history is required')
    tape = flow.OpeningPanel({s: panel.data[s] for s in flow.DEFAULT})
    assert tape.symbols == flow.DEFAULT and tape.days == panel.days
    cut = tape.days.index(frozen['testStart'])
    periods = (
        ('full', WARM, len(tape.days)),
        ('confirmation', cut, len(tape.days)),
        ('development', WARM, tape.split),
        ('validation', tape.split, cut),
    )
    results = []
    for risk, nominal in PRESETS:
        scenario = dict(riskPct=risk, notionalPct=nominal)
        results.append(scenario)
        for stage, a, b in periods:
            part = scenario[stage] = {}
            for name, slip in (('base', 3), ('double', 6)):
                r = part[name] = simulate(tape, a, b, stage, risk, nominal, slip)
                if risk == 0.20:
                    ref = frozen[stage][name]
                    for key, source in [
                        ('net', 'total'),
                        ('mdd', 'mdd'),
                        ('sharpe', 'sharpe'),
                        ('trades', 'trades'),
                    ]:
                        assert isclose(r[key], ref[source], abs_tol=1e-9)
                print(
                    risk,
                    stage,
                    slip,
                    *[round(r[key], 4) for key in ('net', 'cagr', 'sharpe', 'mdd', 'peakEntryWeight')],
                    r['haltedAt'],
                    [round(y['total'] * 100, 2) for y in r['years']],
                    flush=True
                )
    return dict(
        locked=frozen['locked'],
        data=frozen['data'],
        symbols=flow.DEFAULT,
        model=flow.ADAPTIVE,
        slipBpPerSide=dict(base=3, double=6),
        liveApproved=False,
        strategySelection=False,
        settings='风险与名义仓位上限按百分数输入，收益率、回撤和实际仓位按小数输出。只调整股数，保留 4% 减半、6% 全停和日内亏损 0.75% 熔断。熔断后未交易的日期计入收益。',
        periods='区段各从 5 万美元起账，跨年持续运行。年内回撤从年初重新计算峰值，完整自然年单独核验净收益至少 10%，全区间回撤严格低于 10%。五年及末年分别按 5 和 1 年计算复合年增长率，开发与验证首尾日计入，按 365.25 天折年。',
        exposure='peakEntryWeight 按实际开仓成交价乘股数除以开仓前净值，peakCloseWeight 为五分钟收盘时仍持仓的最高市值占比。均按绝对市值计，不能捕捉柱内极值。无杠杆敞口假设不代表满足卖空券源和保证金要求。',
        scenarios=results,
    )


if __name__ == '__main__':
    result = study()
    (HERE / 'capacity6.json').write_text(
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    )
