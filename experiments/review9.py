"""Render the standalone Chinese review from a reconciled, fixed release."""

import csv
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[1]
out = ROOT / 'output/pdf/Alpha-Printer-Strategy-9.pdf'
out.parent.mkdir(exist_ok=True)
report = json.loads((ROOT / 'experiments/release9.json').read_text())
history = ROOT / 'output/Alpha-Printer-Daily-9.csv'
assert sha256(history.read_bytes()).hexdigest() == report['curveSha256']
with history.open(encoding='utf-8-sig') as f:
    daily = list(csv.DictReader(f))
s = report['stats']
t = report['firstTrade']
assert len(daily) == s['days'] and abs(float(daily[-1]['日末净值']) - report['ending']) < .001
assert s['trades'] == 618 and report['signals'] == 753 and len(report['skipped']) == 48
assert t['symbol'] == 'AMD' and round(t['pnl'], 2) == -440.62
for name, suffix in [('CN', 'Light'), ('Bold', 'Medium')]:
    pdfmetrics.registerFont(TTFont(name, f'/System/Library/Fonts/STHeiti {suffix}.ttc', subfontIndex=1))

W, H = A4
left, right = 42, W - 42
width = right - left
ink, body, muted = '#102D36', '#213F49', '#48636C'
green, soft, rule, white = '#006E60', '#EAF5F2', '#CDDEDF', '#FFFFFF'
amber, cream = '#8C421D', '#FCF3E9'
c = Canvas(str(out), pagesize=A4, pageCompression=1, invariant=1)
c.setTitle('开盘振幅与相对放量 | 美股日内策略审阅稿')
c.setAuthor('Alpha Printer')
c.setSubject('十年连续回测、日内选股与执行风险')
def label(x, y, txt, size=11, face='CN', color=body, end=False, space=None):
    w = pdfmetrics.stringWidth(txt, face, size)
    if space is not None and w > space + 0.1:
        raise ValueError((txt, w, space))
    assert (x - w if end else x) >= left - .2 and (x if end else x + w) <= right + .2, (txt,w,x)
    c.setFillColor(HexColor(color))
    c.setFont(face, size)
    (c.drawRightString if end else c.drawString)(x, H-y, txt)
def line(x, y, x2, y2, color=rule, n=.65):
    c.setLineWidth(n)
    c.setStrokeColor(HexColor(color))
    c.line(x, H-y, x2, H-y2)
def box(x, y, w, h, color, radius=5):
    c.setFillColor(HexColor(color))
    c.roundRect(x, H-y-h, w, h, radius, fill=1, stroke=0)
def copy(y, lines, x=left, size=11.1, gap=18, color=body, edge=right):
    for row in lines:
        label(x, y, row, size, 'CN', color, space=edge-x)
        y += gap
def frame(i, title, deck, section):
    box(left, 30, 6, 12, green, 1)
    label(left+13, 40, 'ALPHA  PRINTER', 10, 'Helvetica-Bold', ink)
    label(right, 40, section+'     /     策略审阅稿', 9.4, 'CN', muted, True)
    line(left, 55, right, 55)
    label(left, 98, title, 26.5, 'Bold', ink)
    label(left, 125, deck, 11.2, 'CN', muted)
    line(left, 789, right, 789)
    label(left, 808, '美股日内研究    /    历史模拟，含策略筛选期', 9, 'CN', muted)
    label(right, 808, f'0{i}    /    04', 9, 'Helvetica-Bold', green, True)
def head(y, title, suffix=''):
    label(left, y, title, 15.1, 'Bold', ink)
    if suffix: label(right, y, suffix, 9.5, 'CN', muted, True)
def link(x, y, txt, url):
    label(x,y,txt,9.2,'CN',green)
    span = pdfmetrics.stringWidth(txt, 'CN', 9.2)
    line(x, y+2, x+span, y+2,green,.4)
    c.linkURL(url, (x, H-y-3, x+span, H-y+10), relative=0, thickness=0)

def chart():
    x0, x1, y0, y1 = left+32, right-5, 387, 528
    start, end = [date.fromisoformat(s[k]).toordinal() for k in ('start','end')]
    X = lambda d: x0 + (x1-x0)*(date.fromisoformat(d).toordinal()-start)/(end-start)
    Y = lambda v: y1 - (y1-y0)*(v-40000)/200000
    for n in (5,10,15,20):
        y = Y(n*10000)
        line(x0,y,x1,y)
        label(x0-9,y+3,str(n),9,'Helvetica',muted, True)
    dots = [(X(r['交易日']),Y(float(r['日末净值']))) for r in daily]
    def curve():
        path=c.beginPath()
        path.moveTo(dots[0][0],H-dots[0][1])
        for x,y in dots[1:]: path.lineTo(x,H-y)
        return path
    area=curve()
    area.lineTo(x1,H-y1)
    area.lineTo(x0,H-y1)
    area.close()
    c.setFillColor(HexColor(soft))
    c.drawPath(area,fill=1,stroke=0)
    c.setLineJoin(1)
    c.setLineWidth(1.1)
    c.setStrokeColor(HexColor(green))
    c.drawPath(curve(),stroke=1,fill=0)
    c.setFillColor(HexColor(green))
    c.circle(x1,H-dots[-1][1],2.6,fill=1,stroke=0)
    label(x1-8,dots[-1][1]-6,'22.69',10,'Helvetica-Bold',green,True)
    line(x0,y1,x1,y1)
    for i in (2016,2018,2020,2022,2024,2026):
        x = X(f'{i}-10-03') if i < 2026 else x1
        line(x,y1,x,y1+4)
        label(x-10,545,str(i),9,'Helvetica',muted,end=i==2026)

frame(1, '开盘振幅与相对放量', '美股日内多空策略    /    2016 年 10 月 3 日至 2026 年 9 月 30 日    /    纽约时间', '策略概览')
copy(162,[
    '每天只做一次判断。开盘半小时后，寻找成交突然活跃、价格方向明确，同时其他股票',
    '没有普遍放量的个股。满足条件就选一只顺势交易。没有合适机会，全天持有现金。',
    '策略假设，个股独有的买卖压力有时会在开盘后持续一段时间，推动价格沿原方向变化。',
])
box(left,224,width,94,ink)
for j,(title, value) in enumerate([
    ('复合年化收益',f"{s['cagr']:.2%}"),('最大回撤',f"{s['mdd']:.2%}"),
    ('年化夏普比率',f"{s['sharpe']:.2f}"),('累计净收益',f"{s['total']:.2%}")]):
    x=left+width*j/4
    if j:line(x,244,x,298,'#38555B')
    label(x+15,253,title,10,'CN','#CBE4E3')
    label(x+15,289,value,21,'Helvetica-Bold',white)
head(357,'账户净值走势','日末净值  /  万美元')
chart()
copy(572,[
    f"初始资金 50,000 美元，期末净值 {report['ending']:,.2f} 美元。全程使用同一账户，盈利和亏损",
    '会改变后续交易的股数。曲线包含空仓日，回撤按每五分钟收盘时的账户净值计算。',
],size=10.7,gap=17)
line(left,612,right,612)
head(642, '持有这套策略会遇到什么风险')
copy(669,[
    '最大一次回撤始于 2021 年 8 月 6 日，当天账户净值一度达到 78,212 美元。',
    '2022 年 2 月 17 日，净值跌至 73,147 美元。直到同年 7 月 13 日才收复前高。',
    '即使每天收盘前清仓，账户也可能需要数月才能回本。最差的连续一年净收益为 -4.44%。',
])
box(left,730,width,41,cream)
label(left+13,755,'六只股票和交易参数都经过历史筛选。回测含筛选期，未来亏损可能超出历史记录。',10.5,'Bold',amber)
c.showPage()

frame(2,'每天如何挑出一只股票','股票池固定为 AAPL、AMD、INTC、MSFT、NVDA 和 TSLA。以下时点均按纽约时间。','信号与成交')
def item(y, idx, title, rows):
    label(left,y,idx,11,'Helvetica-Bold',green)
    label(left+37,y,title,14,'Bold',ink)
    copy(y+24,rows,x=left+37,size=10.9,gap=17.5)
item(165,'01','09:30 至 10:00 观察成交量和价格',[
    '先看最初五分钟。最高价与最低价之差，至少要达到开盘价的 0.90%。',
    '再把今天前半小时的成交量除以前 20 个完整交易日同时段的平均成交量，',
    '得到量比。把六根五分钟线的收盘价按各自成交量加权，得到参考均价。'])
line(left,256,right,256)
item(284,'02','10:00 判断买卖方向',[
    '做多要求量比至少 1.15 倍，最新价同时高于开盘价和参考均价。做空要求量比',
    '至少 1.25 倍，最新价同时低于两者，且六个收盘价的总体标准差至少为开盘价',
    '的 0.50%。若最后五分钟逆着计划交易方向走了超过 0.50%，放弃该股。'])
line(left,375,right,375)
item(403,'03','排除普遍放量，再给候选股排序',[
    '逐只查看其余五只股票，要求它们的平均量比低于 1.25 倍，最高量比低于 2 倍。',
    '多个候选同时出现时，优先选前 15 分钟涨跌幅高于其余五股中位数的多头，或',
    '低于中位数的空头。同一优先级选量比最高者，仍相同则按股票代码字母顺序。'])
line(left,494,right,494)
item(522,'04','10:05 只尝试成交一次',[
    '10:00 先锁定股票、方向、股数和限价，留出五分钟传输和确认。以 10:05 开盘价',
    '加上不利滑点模拟成交。买价不得高于信号价的 100.5%，卖空价不得低于信号价',
    '的 99.5%。超出限价时全天放弃，不追价，也不换股。'])
box(left,621,width,145,soft)
label(left+15,648,'第一笔模拟交易为何亏损',13.5,'Bold',ink)
label(right-15,648,'AMD    /    2016.10.14',10.3,'Helvetica-Bold',green,True)
copy(674,[
    '首五分钟振幅为 2.31%，半小时量比为 3.65 倍。10:00 股价为 6.99 美元，',
    '高于开盘价 6.92 美元和参考均价 6.94 美元。其余五股平均量比为 0.93 倍。',
    '10:05 以每股 7.0211 美元买入 4,090 股。随后股价反转，在 10:35 开始的五分钟内',
    '触发止损，以 6.9137 美元退出，扣费后亏损 440.62 美元。示例价格为复权价。',
],x=left+15,size=10.6,gap=18,edge=right-13)
c.showPage()

frame(3,'如何限制损失与处理延迟','下单前先确定能承担的风险，再计算整股股数。所有保护和暂停规则都在模拟账户内运行。','仓位与风控')
head(166,'单笔风险与仓位')
copy(192,[
    '正常时，单笔预定亏损预算是账户净值的 0.90%，初始为 450 美元。按每股止损距离',
    '和预计交易成本估算可买股数，再受名义仓位 65% 的上限约束，取较少的整股数。',
    '若半小时走势越过常见波动范围，却缺少首五分钟的放量突破确认，就按越界程度缩小',
    '预算，最低保留一半。常见范围取过去 14 个完整交易日开盘半小时涨跌幅绝对值的均值。',
],size=10.8,gap=17.5)
box(left,266,width,65,soft)
for j,(k,v) in enumerate([('回撤达 4%','新仓预算和上限减半'),('回撤达 6%','降至正常的四分之一'),('回撤达 11%','暂停常规开仓')]):
    x=left+j*width/3
    if j: line(x,279,x,318,'#BBDBD4')
    label(x+13,290,k,11.4,'Bold',green)
    label(x+13,313,v,10.4,'CN',ink)
copy(352,[
    '回撤从账户历史高点计算。暂停后跳过五次有效扫描，再等待符合条件的小额试单。',
    '若当天亏损达到日初净值的 1.25%，停止开仓，有持仓则安排下一根五分钟线开盘退出。',
],size=10.6,gap=17.5)
line(left,390,right,390)
head(420,'成交后的保护与退出')
copy(446,[
    '以成交价为基准，价格逆向变动 1.5% 时止损，顺向变动 5% 时止盈。假设保护单随成交',
    '生效。跳空越过止损线时，从新开盘价扣除滑点。同一根线内先后顺序不明时先计止损。',
    '尚未退出的持仓在 15:50 按开盘价加不利滑点平仓。收盘后不留仓，当日不再入场。',
],size=10.7,gap=17.5)
head(518,'网络延迟和断线')
copy(544,[
    '使用券商行情做模拟时，已收盘行情迟到超过 120 秒就暂停。如果信号送达时已经错过',
    '预定入场时间，当天放弃交易。断线后不补开仓，持仓状态不清时须先核对。',
    '另用一分钟行情重放 753 个入场计划，模拟委托迟到、入场失败和尾盘平仓延迟。分钟线',
    '无法还原毫秒级延迟或成交队列。若保护依赖本地网络，断线时实际亏损可能更大。',
],size=10.7,gap=17.5)
line(left,617,right,617)
head(644,'回测口径与资料')
copy(667,[
    '行情来自 Alpaca SIP 复权分钟快照，汇成五分钟线。排除提前收市日，2,491 个交易日中有 48 天',
    '因开盘或历史基准缺失而空仓。共成交 618 笔，另有 135 笔超限未成交。单笔净盈利占 54.85%。',
    '每边滑点 0.03%，另计卖出费用。固定佣金为零，做空按年费率 5% 计一天。假设可借到股票，',
    '未计税、现金利息和额外市场冲击。夏普按日净收益计算，含空仓日，按 252 日年化，无风险利率取零。',
    '固定股票池存在幸存者偏差。五分钟收盘盯市可能漏掉盘中低点，持仓分钟数据中也有两处缺失。',
],size=9.55,gap=15.6)
link(left,766,'行情快照与版本清单','https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data/tree/79458172fb5190d72ab539e658e428c6810772f7/r3_data/us_min')
link(173,766,'Alpaca 历史行情说明','https://docs.alpaca.markets/us/reference/stockbars')
link(315,766,'Bailey 等的回测过拟合研究','https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf')
c.showPage()

states = Counter(r['状态'] for r in daily)
months = Counter({r['交易日'][:7]: 0 for r in daily})
months.update(r['交易日'][:7] for r in daily if r['状态'] == '成交')
assert len(months) == 120 and sum(months.values()) == states['成交'] == s['trades']
assert states == {'无信号': 1690, '成交': 618, '限价未成交': 135, '基准缺失': 48}
frame(4,'人工跟单，什么时候行动','纽约时间 10:00 看信号，10:05 计划入场。只有持仓未平时，才需在 15:50 执行尾盘退出。','交易频率与跟单')
head(163,'每天最多一笔，平均约四个交易日成交一笔')
copy(190,[
    f"十年共 {len(daily):,} 个交易日，出现 {report['signals']} 次入场信号。扣除 {report['rejected']} 次超出限价的计划，",
    f"共有 {s['trades']} 天完成了开仓和平仓，占交易日的 {s['trades'] / len(daily):.2%}%。一次开仓和对应的平仓合计一笔。",
    f"平均每月 {sum(months.values()) / len(months):.2f} 笔，单月实际成交 {min(months.values())} 至 {max(months.values())} 笔。交易没有固定间隔，也可能连续多天没有机会。",
],size=10.8,gap=17.5)
box(left,252,width,97,soft)
label(left+15,279,'需要每隔 10 分钟检查吗？',13.5,'Bold',ink)
copy(303,[
    '嘉信行情模拟约每 30 秒查询一次，收到完整的五分钟线后更新。无需手动刷新。',
    '人工确认只有几分钟，每隔 10 分钟看一次可能错过信号。持仓时也不能靠定时看网页止损。',
],x=left+15,size=10.4,gap=17.5,edge=right-12)
head(383,'人工跟单时间表','纽约时间    /    默认设置')
def check(y, time, rows):
    label(left,y,time,11.5,'Bold',green,space=106)
    copy(y,rows,x=left+115,size=10.5,gap=17)
check(411,'开盘前准备',[
    '建议 09:30 前启动嘉信只读行情模拟，选择「手动跟单」，检查连接。',
    '保持电脑唤醒。若 09:55 这根线已开始才启动，当天不再开仓。'])
line(left,441,right,441)
check(462,'10:00 看信号',[
    '等扫描完成，核对股票代码、方向、股数和限价。无信号就结束跟单。',
    '如决定参与，点击「确认模拟委托」，须在 10:04:30 前送达。'])
line(left,492,right,492)
check(513,'10:05 入场',[
    '这是计划执行时点。系统只按原限价尝试一次。若手工复现，按此时点',
    '和同一限价判断能否成交。超价或错过时间就放弃，不追价、不补单。'])
line(left,543,right,543)
check(564,'成交后立即',[
    '核对成交价与股数，并确认止损和止盈保护有效。网页在 10:10 后才',
    '显示这根线的模拟结果，此时只核对，不能等到看到成交记录才跟进。'])
line(left,594,right,594)
check(615,'15:50 平仓',[
    '若止损或止盈已触发并平仓，当天交易结束。若仍有仓位，此时退出。',
    '15:55 后核对模拟持仓与挂单均为零。断线或状态不明时立即核查。'])
box(left,659,width,64,soft)
copy(683,[
    '北京时间  ·  纽约夏令时，22:00 看信号、22:04:30 前确认、22:05 入场，次日 03:50 平仓。',
    '纽约冬令时，23:00 看信号、23:04:30 前确认、23:05 入场，次日 04:50 平仓。',
],x=left+13,size=10.3,gap=18,edge=right-12)
copy(747,[
    '网页只做模拟，不会替真实账户下单或止损。确认截止时间仅适用于本系统。实际成交和保护状态须以',
    '券商回报为准。限价单可能不成交，止损触发后的成交价也可能偏离预设价格。',
],size=9.4,gap=15,color=amber)
link(445,762,'SEC 委托类型说明','https://www.investor.gov/introduction-investing/investing-basics/how-stock-markets-work/types-orders')
c.showPage()
c.save()
print(out)
