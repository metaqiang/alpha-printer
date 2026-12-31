"""Fixed continuation rules. Run from project root: python3 -m experiments.momentum

The late segment is a chronological check. Other project experiments have seen
these prices. No segment is a substitute for a genuinely new forward sample.
"""
import json
from math import floor
from pathlib import Path
from statistics import median

from engine import Engine, Settings, WARM, metrics
from research import panel, resample

MODELS = {
    'late': '15:15 ET，池内超过半数股票 09:35–10:00 涨幅为正。候选股在该时段和 14:45–15:15 均上涨，按两段涨幅中的较小值降序选第一名。',
    'leader': '10:30 ET，池内过去 20 个已结束交易日首尾收盘收益中位数为正。选择历史第一名，若当天 09:35 至此涨幅不为正或未跑赢当日池内中位数则空仓。',
}


class Momentum(Engine):
    def __init__(self, *args, model, **kwargs):
        super().__init__(*args, **kwargs)
        if model not in MODELS or self.cfg.short:
            raise ValueError('仅支持固定的只做多延续模型')
        self.model = model

    def _late(self):
        # The 15:10 bar just closed. Index 63 is the 14:45 open.
        am = {s: b[5][4] / b[1][1] - 1 for s, b in self.history.items()}
        if sum(r > 0 for r in am.values()) <= len(am)/2:
            return None
        end = {s: b[-1][4] / b[63][1] - 1 for s, b in self.history.items()}
        score, s = max((min(am[k], end[k]), k) for k in self.universe)
        return (s, am[s], end[s]) if score > 0 else None

    def _leader(self):
        pos = self.tape.days.index(self.day)
        prior = self.tape.days[pos-20:pos]
        assert len(prior) == 20 and prior[-1] < self.day
        trend = {s: bars[prior[-1]][-1][4] / bars[prior[0]][-1][4] - 1
                 for s, bars in self.tape.data.items()}
        if median(trend.values()) <= 0:
            return None
        now = {s: b[-1][4] / b[1][1] - 1 for s, b in self.history.items()}
        _, s = max((trend[k], k) for k in self.universe)
        if now[s] <= max(0, median(now.values())):
            return None
        return s, trend[s], now[s]

    def _scan(self, i, refs):
        # Trigger only after the designated bar is complete, once per day.
        if i != (68 if self.model == 'late' else 11):
            return
        if self.daily_halt or self.halted or self.frozen or self.position or self.pending or self.taken:
            return
        signal = self._late() if self.model == 'late' else self._leader()
        if signal is None:
            return
        s, initial, continuation = signal
        self.seen.add(s)
        px = self.history[s][-1][4]
        scale = .5 if self.dd >= .04 else 1.
        unit = px*1.005*(.01 + 2*self.cfg.slip/10000 + .00003) + .000195
        budget = self.nav*self.cfg.risk/100*scale
        qty = floor(min((budget - 2*self.cfg.commission - .02)/unit, self.nav*.2*scale/(px*1.005)))
        if qty > 0:
            self.pending = dict(symbol=s, side=1, qty=qty, reference=px, limit=px*1.005, fraction=.01,
                                stop=px*.99, target=px*1.018, signal=self.clock,
                                due=self.index+1+self.cfg.delay, approved=not self.manual,
                                model=self.model, initial=initial, continuation=continuation)

    def _enter(self, p, quote, stamp):
        super()._enter(p, quote, stamp)
        if self.position:
            self.events[-1]['reason'] = '尾盘延续' if self.model == 'late' else '相对强度延续'


def evaluate(key):
    t = panel(key)
    last = len(t.days)
    cut = WARM + int((last-WARM)*.80)
    ranges = dict(development=(WARM, t.split), validation=(t.split, cut),
                  out_of_sample=(t.split, last), confirmation=(cut, last))
    runs = []
    for label, (a,b) in ranges.items():
        for model in MODELS:
            for slip in (3,6):
                e = Momentum(t, Settings(slip=slip), a, b, model=model).run()
                m = metrics(e)
                assert e.done and not e.position and not e.pending
                assert len(set(x['opened'][:10] for x in e.trades)) == m['trades']
                assert all(x['signal'] == x['opened'] <= x['exited'] and
                           x['opened'][11:] == ('15:15' if model=='late' else '10:30') and
                           x['opened'][:10] == x['exited'][:10] and x['exited'][11:] <= '15:50'
                           for x in e.trades)
                assert abs(m['pnl'] - sum(x['pnl'] for x in e.trades)) < 1e-6
                if label == 'out_of_sample':
                    m['resample'] = resample(e.daily)
                runs.append(dict(period=label, model=model, slip=slip, **m))
                print(key,label,model,slip,m['trades'],round(m['total']*100,3),
                      round(m['mdd']*100,3),round(m['sharpe'] or 0,2), flush=True)
    return dict(fingerprint=t.fingerprint, symbols=t.symbols, excluded=t.excluded, runs=runs)


if __name__ == '__main__':
    result = dict(models=MODELS, policy='每个交易日最多尝试一次。只做多，1% 止损，1.8% 止盈，15:50 清仓。'
                  '使用基准引擎风险和成本规则，单边 3 或 6 bp。时间戳相同表示前一根收盘产生信号，下一根开盘执行。',
                  caveats='预热后按共同交易日 40% / 40% / 20% 切分，各段独立重置为 50,000 美元。'
                  '样本外合并最后两段。末段已用于项目的其他研究，不能视作独立新数据。'
                  'sample 价格拼接嫌疑，仅作流程验证。两组均限完整共同交易日，存在选择偏差。'
                  '前期收益取 20 个历史收盘价之间 19 个涨跌区间，市场广度取池内股票，不代表全美股。')
    for dataset in ('archive', 'sample'):
        result[dataset] = evaluate(dataset)
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
