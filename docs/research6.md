# 开盘量能趋势的研究与复算

当前交易台使用量比和波动率调整仓位。公开策略实验只在离线研究中运行。参见[研究报告](Alpha-Printer-Research.md)、[年度计算方法](backtests.md)和[暂停恢复规则](forward.md)。[上版记录](research5.md)保留了股票池的选择过程与固定预算基准。

## 行情与撮合

- [行情归档](https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data/tree/79458172fb5190d72ab539e658e428c6810772f7/r3_data/us_min)使用 Alpaca SIP 复权分钟柱聚合成纽约正常交易时段的五分钟柱。预热 20 个完整交易日。研究覆盖 2021-10-01 至 2026-09-30，共 1,244 个交易日，不含提前收市日。AAPL、AMD、INTC、MSFT、NVDA、TSLA 为先前筛出的六股。固定标的和全段数据完整度筛选可能带来幸存者偏差，复权价格影响整数股数。INTC 有两根柱内合计缺四分钟记录。
- 10:00 使用六根已完成的五分钟柱。开盘量至少达到此前 20 个完整交易日同一时段均值的 1.25 倍。末价在开盘价和量加权收盘均价同侧才产生方向。按量比排序，只尝试第一只，延迟五分钟后最早 10:05 按开盘价加滑点模拟成交。比信号价不利超过 0.5% 就拒单。一次最多持有一只股票，日内不重入，最迟 15:50 平仓。
- 量比记为 r。将当天开盘价与六根收盘价相邻配对，计算对数收益平方和的平方根 σ。仓位系数为 `sqrt(clip(r/2, 0.5, 1) × clip(0.015/max(σ, 0.015), 0.5, 1))`。以净值乘单笔风险上限，再乘此系数和回撤系数。按入场价 1.5% 止损、2.5% 止盈，同柱双触发优先止损，跳空穿过止损则按开盘价再扣滑点。实际敞口按整数股和名义上限约束，最大入场占比约 57.52%。
- 初始本金 50,000 美元，固定佣金为零，单边价格摩擦 3 bp 含半价差，另计估算卖方费用。做空假设能借券，按年化 5% 收一天。没有计入现金利息、税费、借券失败、排队、冲击及部分成交。五分钟收盘盯市可能低估柱内回撤。

## 从研究到模拟

1. [输入筛选](../experiments/context6.py)使用前 497 个交易日开发、随后 498 日验证，候选包括 SPY、QQQ 的趋势和成交量、个股相对强弱、跳空、集合内市场广度、波动率和量比。ETF 只作研究输入，不下单。SPY 有一日四分钟缺失，涉及当日及后续 20 次参考量时不采用缺数的量比。20 个变体中只有量比和波动联合缩放仓位满足该轮验证要求。候选名单和结果在 [locked6.json](../experiments/locked6.json)。最新 249 天独立起账复核，历史上已看过这段行情。
2. [初次复算](../experiments/validated6.json)沿用 0.20% 预算。五年年化仅 2.66%。[预算敏感性](../experiments/capacity6.json)和[多股组合](../experiments/basket6.json)记录了继续沿用旧熔断条件的结果。多股实验比较 30/60 分钟、六股/十三股、仅做多/多空、最多一股/三股、有无固定止盈，32 个组合均未过关。
3. 在知晓前述结果后，放宽风险预算，选择 0.90% 上限、8% 降仓、11% 暂停、日亏 1.25%。此项属于事后风险选择。[逐笔独立实现](../experiments/target_audit6.json)与[网页回测接口](../experiments/recovery6.json)在四段、三档成本共十二组逐笔一致。基准、双滑点、延迟加佣金均未触发 11%。另用单边 25 bp 的极端情景验证恢复。初版触发 93 次暂停，最大回撤 13.22%。观察后在超过触发线 0.75 个百分点时将试单再缩到预算的 2%。复测为 88 次暂停、87 次试单、最大回撤 11.99% 左右。该情景已用于规则设计，无法据此保证未来回撤。
4. [公开策略的筛选](../experiments/transfer6.json)把 16 个候选按统一周年法复算。要求两段基础年化至少 10%，四组均未暂停、至少 75 笔交易、回撤低于 12%，双滑点非负。各组夏普不得低于默认方案，验证基础至少提高 0.05。验证两种成本下回撤不增加，14 日盈利率最多降低 1 个百分点，双滑点验证净收益不能下降。按四组最小夏普增量排序。两条组合规则在看过单项结果后设计，存在额外筛选偏差。只把第一名送入[末年复核](../experiments/confirm_transfer6.json)。它未通过最后一年净收益不下降的要求，保留为离线实验。
5. [独立差异诊断](../experiments/fusion_uncertainty6.json)使用配对日净收益，每次按 20 交易日成块循环抽取，共 10,000 次，种子 20261230。不会重做选股、模型筛选或重建仓位。区间不能视为对未来优势的保证。原始历史缺口与不确定成交见[早期压力测试](../experiments/early_fusion6.json)。

## 复算

本机服务使用 Python 标准库。研究需要 NumPy、pandas、pyarrow 及获准使用的相同快照。前缀研究脚本读取项目内 data/market，分钟归档路径需含原始清单、日历和相应股票及 SPY、QQQ 的 Parquet 文件。复算请在副本运行，脚本会重写对应的派生结果。前缀研究不得使用未授权或未来数据填补输入缺口。

```sh
export TZ=UTC0
python3 -B -m experiments.context6 --source /path/to/us_min --output /tmp/locked6.json
cmp /tmp/locked6.json experiments/locked6.json
python3 -B -m experiments.validate6
python3 -B -m experiments.uncertainty6
python3 -B -m experiments.capacity6
python3 -B -m experiments.basket6
python3 -B -m experiments.target_audit6
python3 -B -m experiments.target_uncertainty6
python3 -B -m experiments.recovery6
python3 -B -m experiments.orb6
python3 -B -m experiments.noise6
python3 -B -m experiments.closing6
python3 -B -m experiments.learning6
python3 -B -m experiments.transfer6
python3 -B -m experiments.confirm_transfer6
python3 -B -m experiments.attribution6
python3 -B -m experiments.fusion_uncertainty6
python3 -B -m experiments.early6 /path/to/us_min --output /tmp/ap6early.npz
python3 -B -m experiments.early_audit6 --cache /tmp/ap6early.npz
python3 -B -m experiments.early_capacity6 --cache /tmp/ap6early.npz
python3 -B -m experiments.early_target6 --cache /tmp/ap6early.npz
python3 -B -m experiments.early_fusion6 --cache /tmp/ap6early.npz
```

研究记录保留原始数值精度。个别离线脚本采用 365.25 天近似年长度，展示值使用统一周年法。旧版研究报告的引擎校验对应 [归档源码](../experiments/archive/engine.py)，当前引擎的执行结果由独立逐笔回放核对。
