"""Reproduce the frozen baseline and the stress panel. No parameter search."""
from dataclasses import asdict,replace
from functools import lru_cache
from pathlib import Path
from random import Random
import csv
import json
import hashlib
from engine import Engine, Tape, Settings, ROOT, WARM, metrics
from marketdata import check

DATASETS = {
    "archive": ("历史研究", ROOT/'data/archive', '复权研究样本，按完整共同交易日筛选，存在样本选择偏差。'),
    "sample": ("近期演练", ROOT/'data', 'GetData 价格疑似拼接，成交量单位不明。仅验证流程，不可据此交易。'),
}
for key, label, description in [
    ('recent', '五年研究', 'Alpaca SIP 分钟聚合 · 美股复权 · 按四股完整交易日交集，部分日期缺失。'),
    ('fiveyear', '本地历史库', '用户授权导入，请检查数据覆盖、复权和缺口。')
]:
    directory = ROOT/'data'/key
    if (directory/'manifest.json').exists():
        DATASETS[key] = (label, directory, description)
if (ROOT/'data/custom/manifest.json').exists():
    DATASETS['custom'] = ('自有数据',ROOT/'data/custom','导入数据，需独立核对美股身份、复权、缺口和行情授权。')

@lru_cache(maxsize=3)
def panel(key):
    if key not in DATASETS:
        raise ValueError('未知数据集')
    folder=DATASETS[key][1]
    entries=check(folder)
    t=Tape.load(folder)
    if set(t.symbols)!=set(entries):
        raise ValueError('包含未批准的美股代码或无有效交易日')
    t.fingerprint = hashlib.sha256(b''.join((ROOT/name).read_bytes() for name in
        ('engine.py','research.py','marketdata.py')) + (folder/'manifest.json').read_bytes()).hexdigest()
    return t

def resample(daily, n=2000):
    """5-session moving blocks. This is conditional on the historical exposure path."""
    rng=Random(307)
    returns = [row['ret'] for row in daily]
    m=len(returns)
    block=min(5,m)
    totals,drawdowns=[],[]
    for _ in range(n):
        path=[]
        while len(path)<m:
            start=rng.randrange(m-block+1)
            path.extend(returns[start:start+block])
        nav=peak=1.
        worst=0.
        for r in path[:m]:
            nav *= (1+r)
            peak=max(peak,nav)
            worst=max(worst,1-nav/peak)
        totals.append(nav-1)
        drawdowns.append(worst)
    totals.sort()
    drawdowns.sort()
    return dict(n=n, block=block, lo=totals[int(.05*n)], hi=totals[int(.95*n)],
                dd95=drawdowns[int(.95*n)], exceed=sum(x>.10 for x in drawdowns)/n,
                loss=sum(x<0 for x in totals)/n)

def analyze(key, cfg=Settings()):
    t=panel(key)
    base=Engine(t,cfg).run()
    variants=[
        ('基准',cfg),
        ('零价差滑点对照',replace(cfg,slip=0)),
        ('双倍摩擦',replace(cfg,slip=min(100,cfg.slip*2),commission=min(50,cfg.commission*2))),
        ('四倍摩擦',replace(cfg,slip=min(100,cfg.slip*4),commission=min(50,cfg.commission*4))),
        ('入场延迟 5 分钟',replace(cfg,delay=1)),
        ('双倍摩擦 + 延迟',replace(cfg,delay=1,slip=min(100,cfg.slip*2),commission=min(50,cfg.commission*2))),
        ('仅做多' if cfg.short else '允许做空',replace(cfg,short=not cfg.short)),
    ]
    scenarios=[dict(label=name, **metrics(base if config==cfg else Engine(t,config).run()))
               for name,config in variants]
    dev=Engine(t,cfg,WARM,t.split).run()
    blocks=[]
    for start in range(t.split,len(t.days),20):
        blocks.append(metrics(Engine(t,cfg,start,min(start+20,len(t.days))).run()))
    per_symbol=[]
    for s in (cfg.symbols or t.symbols):
        m=metrics(Engine(t,replace(cfg,symbols=(s,))).run())
        per_symbol.append(dict(symbol=s, **m))
    boot=resample(base.daily)
    m=scenarios[0]
    checks=[
        ('样本外 ≥ 252 日且 ≥ 200 笔',m['days']>=252 and m['trades']>=200),
        ('净期望 > 0 且年化夏普 ≥ 1',m['pnl']>0 and (m['sharpe'] or 0)>=1),
        ('基准最大回撤 < 6% 且未触发组合熔断',m['mdd']<.06 and not base.halted),
        ('双倍摩擦叠加延迟后仍盈利',scenarios[5]['pnl']>0),
        ('重采样收益第 5 百分位 > 0，回撤第 95 百分位 < 10%',boot['lo']>0 and boot['dd95']<.1),
        ('独立实时模拟、审核数据与券商实测通过',False),
    ]
    return dict(key=key, config=asdict(cfg), fingerprint=t.fingerprint, development=metrics(dev),
                scenarios=scenarios, blocks=blocks, symbols=per_symbol, bootstrap=boot,
                checks=checks, approved=[], excluded=t.excluded,
                daily=base.daily,trades=base.trades)

def write_report(key):
    dest=ROOT/'reports'
    dest.mkdir(exist_ok=True)
    result=analyze(key)
    (dest/f'{key}.json').write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2))
    for field in ('trades','daily','scenarios','blocks','symbols'):
        with (dest/f'{key}-{field}.csv').open('w',newline='',encoding='utf-8-sig') as f:
            rows=result[field]
            if rows:
                w=csv.DictWriter(f,fieldnames=rows[0].keys())
                w.writeheader()
                w.writerows(rows)
    print(key, result['scenarios'][0],result['bootstrap'],flush=True)

if __name__=='__main__':
    import sys
    for dataset in sys.argv[1:] or DATASETS:
        if DATASETS[dataset][1].joinpath('manifest.json').exists():
            write_report(dataset)
