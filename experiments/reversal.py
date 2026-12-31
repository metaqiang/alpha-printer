"""Two fixed long-only reversal hypotheses. Run python3 -m experiments.reversal.

No optimization. The latest fifth is reserved as a diagnostic for these hypotheses,
but has been used in other research on this project. This is not a fresh holdout.
"""
import json
from math import floor
from pathlib import Path
from statistics import median

from engine import Engine, Settings, WARM, metrics
from research import panel, resample

MODELS = {
    'morning': '10:05–12:00 ET，前一根创 09:35 后新低，当前收盘高于前根最高价，且相对 09:35 开盘跌幅仍不小于 1%。优先跌幅最大者。',
    'afternoon': '14:00 ET，选取相对 09:35 开盘跌幅最大者，要求下跌至少 1%，且比全池同期涨跌幅中位数至少低 1 个百分点。',
}


class Reversal(Engine):
    def __init__(self, *args, model, **kwargs):
        super().__init__(*args, **kwargs)
        if model not in MODELS or self.cfg.short:
            raise ValueError('仅支持两种固定的只做多反转模型')
        self.model = model

    def _scan(self, i, refs):
        # Row i has just closed. Entries are queued, never filled on this close.
        if self.position or self.pending or self.seen or self.taken:
            return
        if self.daily_halt or self.halted or self.frozen:
            return
        if self.model == 'morning':
            if not 6 <= i <= 29:
                return
        elif i != 53:
            return
        changes = {s: bars[-1][4]/bars[1][1]-1 for s,bars in self.history.items()}
        benchmark = median(changes.values())
        choices = []
        for s in sorted(self.universe):
            r = changes[s]
            if r > -.01:
                continue
            if self.model == 'morning':
                bars = self.history[s]
                if bars[-2][3] >= min(b[3] for b in bars[1:-2]) or bars[-1][4] <= bars[-2][2]:
                    continue
            elif r > benchmark-.01:
                continue
            choices.append((r,s))
        if not choices:
            return
        change,s = min(choices)
        self.seen.add(s)
        px = self.history[s][-1][4]
        scale = .5 if self.dd >= .04 else 1.
        risk_unit = px*1.005*(.01+2*self.cfg.slip/10000+.00003)+.000195
        budget = self.nav*self.cfg.risk/100*scale
        qty = floor(min((budget-2*self.cfg.commission-.02)/risk_unit, self.nav*.2*scale/(px*1.005)))
        if qty > 0:
            self.pending = dict(symbol=s, side=1, qty=qty, reference=px, limit=px*1.005, fraction=.01,
                                stop=px*.99, target=px*1.018, signal=self.clock,
                                due=self.index+1+self.cfg.delay, approved=not self.manual,
                                model=self.model, change=change, benchmark=benchmark)

    def _enter(self, p, quote, stamp):
        super()._enter(p, quote, stamp)
        if self.position:
            self.events[-1]['reason'] = '早盘反转' if self.model == 'morning' else '尾盘反转'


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
                e = Reversal(t, Settings(slip=slip), a, b, model=model).run()
                m = metrics(e)
                assert e.done and not e.position and not e.pending
                assert len(set(x['opened'][:10] for x in e.trades)) == m['trades']
                assert all(x['signal'] == x['opened'] <= x['exited'] and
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
                  'sample 价格拼接嫌疑，仅作流程验证。两组均限完整共同交易日，存在选择偏差。')
    for dataset in ('archive', 'sample'):
        result[dataset] = evaluate(dataset)
    Path(__file__).with_suffix('.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
