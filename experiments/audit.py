"""Reproducible stress and causality checks. Run python3 -m experiments.audit.

No fitted parameters, no changes to the replay engine. All dates are US/Eastern.
"""
from datetime import datetime, timedelta
import json
from math import isclose
from pathlib import Path
from random import Random

from engine import BARS, Engine, Settings, Tape, charge, hit, metrics
from research import panel, resample


class Committed(Engine):
    """Commit size when the signal is generated, without seeing the execution bar.

    Intentionally allow the realized notional to drift above the signal-time cap.
    The limit is a sizing target, not an execution guarantee in a gapping market.
    """
    def __init__(self, *args):
        super().__init__(*args)
        self.max_exposure = self.price_skips_avoided = 0

    def _enter(self, p, quote, stamp):
        assert p['side'] == 1
        self.price_skips_avoided += abs(quote/p['reference'] - 1) > .005
        px = quote * (1 + self.cfg.slip/10000)
        qty = p['qty']
        self.max_exposure = max(self.max_exposure, px*qty / self.nav)
        cost = charge(px*qty, qty, False, self.cfg)
        self.cash -= px*qty + cost
        self.fees += cost
        self.slippage += abs(px - quote) * qty
        self.position = dict(p, entry=px, opened=stamp, entry_fee=cost,
                             stop=px*(1-p['fraction']), target=px*(1+1.8*p['fraction']))
        self.events.append(dict(at=stamp, symbol=p['symbol'], action='买入', qty=qty, price=px,
                                cost=cost, pnl=None, reason='事前固定股数', bar=self.index))
        self.taken += 1


def intraday_bootstrap(eng, count=2000):
    # Each trading day is a path translated to its opening equity. Peak, trough,
    # end, and ordered peak-to-trough drawdown suffice to combine any two days.
    days, opening = [], eng.cfg.capital
    for i, point in enumerate(eng.daily):
        close = [x[1] / opening for x in eng.curve[i*BARS:(i+1)*BARS]]
        peak, worst = 1., 0.
        for sample in close:
            peak = max(sample, peak)
            worst = max(worst, 1-sample/peak)
        days.append((peak, min(close), worst, point['nav']/opening))
        opening = point['nav']
    rng = Random(307)
    path_dd = []
    for _ in range(count):
        peak, wealth, dd = 1., 1., 0.
        remaining = len(days)
        while remaining > 0:
            start = rng.randrange(len(days)-4)
            for day_high, day_low, within_day, ratio in days[start:start+min(5,remaining)]:
                dd = max(dd, within_day, 1-wealth*day_low/peak)
                peak = max(peak, wealth*day_high)
                wealth *= ratio
            remaining -= 5
        path_dd.append(dd)
    path_dd.sort()
    daily = resample(eng.daily, count)
    assert path_dd[int(.95*count)] + 1e-7 >= daily['dd95']
    return dict(paths=count, block_days=5, seed=307,
                total_p05=daily['lo'], total_p95=daily['hi'],
                close_dd95=daily['dd95'], close_dd_gt10=daily['exceed'],
                five_min_dd95=path_dd[int(.95*count)],
                five_min_dd_gt10=sum(v>.10 for v in path_dd)/count,
                negative_share=daily['loss'])


def stress_gap(side, gap):
    cfg = Settings()
    entry = 100.
    qty = int(cfg.capital*.2 / entry)
    adverse = entry * (1-side*gap)
    result = hit(side, entry*(1-side*.01), entry*(1+side*.018),
                 (None, adverse, adverse, adverse, adverse, 10000))
    assert result == (adverse, '跳空止损')
    fill = adverse*(1-side*cfg.slip/10000)
    costs = charge(entry*qty, qty, side < 0, cfg) + charge(fill*qty, qty, side > 0, cfg)
    if side == -1:
        costs += qty*entry*cfg.borrow/36000
    # Gap measured from actual entry fill, not an earlier quote.
    loss = (side*(entry-fill)*qty+costs)/cfg.capital
    return dict(side=side, gap=gap, stop_fraction=.01, exposure=.20,
                loss=loss, over_target=loss>.10,
                combined_dd_from_3pct_prior=1-.97*(1-loss))


def validate(eng):
    assert not eng.position and eng.done and not eng.pending
    assert isclose(sum(row['pnl'] for row in eng.trades), eng.nav-eng.cfg.capital, abs_tol=1e-7)
    assert len(eng.events)==2*len(eng.trades)
    assert len(eng.curve)==BARS*len(eng.daily)
    for trade in eng.trades:
        signal = datetime.fromisoformat(trade['signal'])
        assert datetime.fromisoformat(trade['opened']) == signal + timedelta(minutes=5*eng.cfg.delay)
        assert trade['opened'] <= trade['exited'] <= trade['opened'][:10]+' 15:50'
    return metrics(eng)


def test_prefix(eng):
    # Re-run the first ~10 evenly spaced entry decisions after removing all later
    # bars even from the signal day. Trading dates and evaluation split are fixed.
    tape = eng.tape
    count = 0
    for trade in eng.trades[::max(1,len(eng.trades)//10)]:
        stamp = datetime.fromisoformat(trade['signal'])
        day = trade['signal'][:10]
        idx = tape.days.index(day)
        size = (stamp.hour*60 + stamp.minute - 570)//5
        sample = {}
        for sym, series in tape.data.items():
            sample[sym] = {d:series[d] for d in tape.days[idx-20:idx]}
            sample[sym][day] = series[day][:size]
            # A tape needs at least 25 dates. Use empty future sentinels that fail
            # on any attempt to access data before the signal is generated.
            sample[sym].update({f'future{i}':[] for i in range(4)})
        # Compare a full session to its truncated equivalent, both reset to $50k.
        full = Engine(tape, eng.cfg, idx, idx+1)
        short = Engine(Tape(sample), eng.cfg, 20, 21)
        for _ in range(size):
            assert full.step() and short.step()
        assert full.pending == short.pending and full.events == short.events
        assert full.curve == short.curve and full.last == short.last
        count += 1
    return count


def evaluate(key):
    t = panel(key)
    dates = set.union(*(set(days) for days in t.data.values()))
    missing = {s:sorted(dates-set(days)) for s,days in t.data.items() if dates-set(days)}
    complete = {s:days for s,days in t.data.items() if not missing.get(s)}
    # Remove gapped instruments by a predeclared data-quality rule, never by PnL.
    # Compare the reduced universe with and without the lost dates on fixed endpoints.
    common = Tape({s:{d:series[d] for d in t.days} for s,series in complete.items()})
    augmented = Tape(complete)
    a = augmented.days.index(t.days[t.split])
    b = augmented.days.index(t.days[-1])+1
    base = Engine(t).run()
    results = dict(key=key, fingerprint=t.fingerprint, missing=missing,
                   full_mkt=validate(base), prefix_checks=test_prefix(base),
                   bootstrap=intraday_bootstrap(base), reduced_universe=sorted(complete),
                   reduced_common=validate(Engine(common, Settings(), t.split, len(t.days)).run()),
                   reduced_restored=validate(Engine(augmented, Settings(), a, b).run()),
                   restored_oos_dates=sorted(set(augmented.days[a:b])-set(t.days[t.split:])),
                   commitment=[])
    for delay in [0,1]:
        fixed = Committed(t, Settings(delay=delay)).run()
        results['commitment'].append(dict(extra_bars=delay, **validate(fixed),
                                          over_point_five_percent=fixed.price_skips_avoided,
                                          max_entry_notional_ratio=fixed.max_exposure))
    return results


if __name__ == '__main__':
    result = dict(method=[
        '只检验固定参数，不从结果选择标的。reduced_common 剔除有缺漏的股票，仍沿用全池共同日。',
        'reduced_restored 使用相同的缩小股票池和相同样本外起止日期，但恢复可用交易日，并更新此前 20 日量比。两个缩小面板均含事后筛选，不代表真实可执行表现。',
        'commitment 在信号时确定股数，不使用成交时刻开盘价筛除订单或缩量。名义仓位可漂移。零额外延迟仍是假设下根开盘可成交。',
        '回撤使用收盘或 5 分钟收盘级别。区块重采样按 5 日连续历史收益路径拼接，不重新模拟组合风控和资金约束。两端分位数是条件敏感度，不是未来收益置信区间。',
        'gap 用 20% 暴露，1% 止损，跳空幅度相对实际成交价，按首个可成交价再扣单边 3 bp 与行业费，做空另计一天 5% 年借券费。合成路径与实际数据分开。',
        '原始样本有事后选股、缺口日和复权的局限。同源 2026 样本仅可测试操作流程。'
    ], gap=[stress_gap(side, g) for side in [1,-1] for g in [.05,.10,.20,.30,.40,.50,.60]])
    for key in ['archive','sample']:
        result[key] = evaluate(key)
        print(json.dumps(result[key], ensure_ascii=False, indent=2), flush=True)
    Path(__file__).with_suffix('.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
