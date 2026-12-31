"""One streaming 5-minute engine for replay, discretionary entries and research.

Bars are labelled by *start* in New York time. Only completed bars reach scan().
All times in JSON are exchange-local, and fills on protective orders are labelled
by the five-minute bucket, not by a made-up tick timestamp.
"""
from dataclasses import dataclass, replace
from datetime import timedelta
from math import ceil, floor, isfinite, sqrt
from pathlib import Path
from statistics import mean, median, stdev

ROOT = Path(__file__).resolve().parent
# Explicit list of ordinary US equities. Unknown and leveraged products fail closed.
NAMES = dict(NVDA="NVIDIA", MU="Micron", AMD="AMD", MSFT="Microsoft", AAPL="Apple",
             AVGO="Broadcom", AMZN="Amazon", GOOGL="Alphabet", META="Meta", TSLA="Tesla",
             JPM="JPMorgan", XOM="Exxon Mobil", WMT="Walmart", NFLX="Netflix",
             INTC="Intel", GOOG="Alphabet", IBM="IBM", ORCL="Oracle", PLTR="Palantir",
             BAC="Bank of America", DIS="Disney", COST="Costco", CRM="Salesforce",
             ABBV="AbbVie", V="Visa", MA="Mastercard", QCOM="Qualcomm", AMAT="Applied Materials")
WARM = 20
BARS = 78

@dataclass(frozen=True)
class Settings:
    MAX_RISK = 0.25
    capital: float = 50000
    slip: float = 3  # bp per side, includes half spread
    commission: float = 0  # USD per order
    risk: float = 0.20  # percent of NAV
    short: bool = False
    borrow: float = 5  # annual %, charge a conservative one day
    delay: int = 0  # additional full bars of latency
    symbols: tuple = ()  # empty = entire approved research universe
    def __post_init__(self):
        for k, lo, hi in [('capital',1000,10000000), ('slip',0,100), ('risk',0.01,self.MAX_RISK),
                          ('commission',0,50), ('borrow',0,300)]:
            v = getattr(self, k)
            if type(v) not in (float,int) or not isfinite(v) or not lo <= v <= hi:
                raise ValueError(f'{k} 请填写 {lo} 至 {hi} 之间的数字')
        if type(self.short) is not bool or type(self.delay) is not int or self.delay not in (0,1,2):
            raise ValueError('不支持的方向或延迟')
        if not isinstance(self.symbols, tuple) or not all(type(s) is str and s in NAMES for s in self.symbols):
            raise ValueError('仅支持白名单内的美股普通股')

class Tape:
    """A fixed panel for a run. The loader reports incomplete dates separately."""
    def __init__(self, data):
        self.data = {s: d for s,d in sorted(data.items()) if s in NAMES and d}
        if not self.data:
            raise ValueError('当前没有可用美股数据，请先导入 5 分钟 CSV')
        self.symbols = tuple(self.data)
        sets = [set(days) for days in self.data.values()]
        self.days = sorted(set.intersection(*sets))
        self.excluded = sorted(set.union(*sets) - set(self.days))
        if len(self.days) < WARM + 5:
            raise ValueError('至少需要 25 个共同完整交易日，请检查导入日期')
        self.split = WARM + int((len(self.days)-WARM) * .40)
        self._refs = {}
    def refs(self, d):
        """Typical volume, using only the previous 20 sessions."""
        if d not in self._refs:
            prior = self.days[d-WARM:d]
            assert len(prior) == WARM
            values = {}
            for s in self.symbols:
                histories = [self.data[s][day] for day in prior]
                values[s] = [median(b[i][5]+b[i-1][5] for b in histories)
                             if i >= 6 else 0 for i in range(BARS)]
            self._refs[d] = values
        return self._refs[d]
    @classmethod
    def load(cls, directory=ROOT/'data'):
        from marketdata import load_csv
        return cls({p.stem:load_csv(p) for p in directory.glob('*.csv') if p.stem in NAMES})

def charge(value, qty, sale, config):
    # Proxy for an industry fee. Fee constants are assumptions, not a broker statement.
    if not sale:
        return config.commission
    return config.commission + (ceil(value * .0000206 * 100)
                                + ceil(min(qty * .000195,9.79)*100))/100

def hit(side, stop, target, bar):
    """Protective orders. Gaps at open count first. Intrabar tie goes against us."""
    _, op, hi, lo, _, _ = bar
    if side * (op-stop) <= 0:
        return op,'跳空止损'
    if side * (op-target) >= 0:
        return target,'止盈'
    if (lo <= stop if side==1 else hi >= stop):
        return stop,'止损'
    if (hi >= target if side==1 else lo <= target):
        return target,'止盈'
    return None

def feature(prices, typical_volume, i):
    # No first-bar gap assumptions. A 25-minute range from 09:35 through 10:00.
    b = prices[-1]
    px = b[4]
    if i < 6:
        return dict(price=px, msg='构建区间', rv=None, direction=0, score=0)
    top = max(x[2] for x in prices[1:6])
    base = min(x[3] for x in prices[1:6])
    rv = (b[5]+prices[-2][5])/typical_volume if typical_volume else 0.
    mid = sum(x[4] for x in prices[-6:])/6
    direction = 1 if px > top and px > mid else -1 if px < base and px < mid else 0
    risk = min(.02, max(.006, (top-base)/px*.65))
    score = min(3.,rv) * abs(px-mid) / (px*risk)
    return dict(price=px, rv=rv, direction=direction, score=score,
                fraction=risk, top=top, base=base, mid=mid, msg='区间内')

class Engine:
    def __init__(self, tape, config=Settings(), start=None, end=None):
        self.tape, self.cfg = tape, config
        self.start = tape.split if start is None else start
        self.end = len(tape.days) if end is None else end
        if not WARM <= self.start < self.end <= len(tape.days):
            raise ValueError('回放区间无效')
        if set(config.symbols)-set(tape.symbols):
            raise ValueError('所选股票缺少数据')
        self.universe = set(config.symbols or tape.symbols)
        self.cash = self.nav = self.peak = self.open_nav = config.capital
        self.dd = self.maxdd = self.fees = self.slippage = 0.
        self.index = 0
        self.n = (self.end-self.start)*BARS
        self.position = self.pending = self.exit_next = None
        self.manual = self.frozen = self.halted = self.daily_halt = False
        self.seen = set()
        self.last = {}
        self.taken = 0
        self.history = {s:[] for s in tape.symbols}
        self.events, self.trades, self.daily, self.curve, self.decisions = [],[],[],[],[]
        self.rejections = []
        self.day = tape.days[self.start]
        self.clock = self.day+' 09:30'
        self.note = '等待开盘'
    @property
    def waiting(self):
        return bool(self.pending and not self.pending['approved'])
    @property
    def done(self):
        return self.index >= self.n
    def decide(self, yes):
        if not self.waiting:
            raise ValueError('当前没有待确认的信号')
        self.decisions.append((self.index, 'accept' if yes else 'skip'))
        if yes:
            self.pending['approved'] = True
            self.note = '已确认，等待下一根开盘'
        else:
            self.note = '已跳过 '+self.pending['symbol']
            self.pending = None
    def pause_entries(self):
        self.frozen = True
        self.pending = None
        self.note = '已停止新开仓，保护性退出继续有效'
    def _scan(self,i,refs):
        state = {s:feature(rows,refs[s][i],i) for s,rows in self.history.items()}
        self.last = state
        if i < 6:
            self.note = '观察 09:35–10:00 区间'
            return
        up = sum(x['price']>x['mid'] for x in state.values())/len(state)
        down = sum(x["price"]<x["mid"] for x in state.values())/len(state)
        candidates = []
        for s, x in state.items():
            side = x['direction']
            if s not in self.universe:
                x['msg'] = '仅观察'
            elif i >= 60:
                x['msg'] = '停止入场'
            elif s in self.seen:
                x['msg'] = '已触发'
            elif side == -1 and not self.cfg.short:
                x['msg'] = '空头关闭'
            elif not side:
                continue
            elif x['rv'] < 1.2:
                x['msg'] = '量能不足'
            elif (up if side>0 else down) < .55:
                x['msg'] = '广度不足'
            else:
                x['msg'] = '向上突破' if side==1 else '向下突破'
                candidates.append((x['score'],s))
        if self.position:
            state[self.position['symbol']]['msg'] = '持仓中'
            self.note = '持仓监控 · 止盈止损有效'
        elif self.halted or self.daily_halt or self.frozen:
            self.note = '组合熔断' if self.halted else '日内熔断' if self.daily_halt else '禁止新开仓'
        elif self.pending:
            self.note = '等待模拟成交'
        elif self.taken>=3:
            self.note = '今日笔数达到上限'
        elif candidates:
            _, s = max(candidates)
            x = state[s]
            self.seen.add(s)
            frac, sign, px = x['fraction'], x['direction'], x['price']
            scale = .5 if self.dd>=.04 else 1.
            unit = px * 1.005 * (frac + 2*self.cfg.slip/10000 + .00003 +
                         (self.cfg.borrow/36000 if sign==-1 else 0)) + .000195
            budget = self.nav * self.cfg.risk/100 * scale
            qty = floor(min((budget-2*self.cfg.commission-.02) / unit, self.nav*.20*scale / (px*1.005)))
            if qty < 1:
                self.note = '风险预算不足一股'
                return
            self.pending = dict(symbol=s, side=sign, qty=qty, reference=px, limit=px*(1+sign*.005), fraction=frac,
                                stop=px*(1-sign*frac), target=px*(1+sign*frac*1.8),
                                rv=x['rv'], breadth=round(up if sign==1 else down,3),
                                signal=self.clock, due=self.index+1+self.cfg.delay,
                                approved=not self.manual)
            self.note = f'{s} · '+('等待跟单确认' if self.manual else '下一根开盘模拟成交')
        else:
            self.note = '等待放量突破' if i < 60 else '不再新开仓'
    def _enter(self, p, quote, stamp):
        side = p['side']
        price = quote*(1 + side*self.cfg.slip/10000)
        # One-shot limit committed on the signal. No gap-dependent resizing or
        # rejection of favorable fills, including in delayed scenarios.
        if side*(price-p['limit'])>0:
            self.rejections.append(dict(symbol=p['symbol'],at=stamp,limit=p['limit'],price=price,reason='超出预设限价'))
            return
        qty = p['qty']
        if qty<1:
            return
        cost = charge(price*qty,qty,side<0,self.cfg)
        if side<0:
            cost += price*qty*self.cfg.borrow/36000
        self.cash -= side*price*qty + cost
        self.fees += cost
        self.slippage += abs(price-quote)*qty
        self.position = dict(p, entry=price, opened=stamp, entry_fee=cost, qty=qty,
                             stop=price*(1-side*p['fraction']), target=price*(1+side*1.8*p['fraction']))
        self.events.append(dict(at=stamp, symbol=p['symbol'], action='买入' if side>0 else '卖空',
                                qty=qty, price=price, cost=cost, pnl=None, reason='区间突破', bar=self.index))
        self.taken += 1
    def _exit(self, quote, stamp, reason):
        p = self.position
        side,qty = p['side'],p['qty']
        px = quote*(1-side*self.cfg.slip/10000)
        cost = charge(px*qty,qty,side>0,self.cfg)
        self.cash += side*px*qty - cost
        self.fees += cost
        self.slippage += abs(px-quote)*qty
        net = side*(px-p['entry'])*qty-cost-p['entry_fee']
        self.trades.append(dict(**p, exited=stamp, exit=px, pnl=net, reason=reason, exit_fee=cost))
        self.events.append(dict(at=stamp, symbol=p['symbol'], action='卖出' if side>0 else '回补',
                                qty=qty, price=px, cost=cost, pnl=net, reason=reason, bar=self.index))
        self.position = self.exit_next = None
    def _guard(self):
        """Original limits for replaying archived models."""
        self.daily_halt |= self.nav <= self.open_nav*.9925
        self.halted |= self.dd >= .06

    def step(self):
        if self.done or self.waiting:
            return False
        day_index, i = divmod(self.index, BARS)
        d = self.start+day_index
        self.day = self.tape.days[d]
        if i==0:
            assert not self.position and not self.pending
            self.taken, self.daily_halt, self.open_nav = 0,False,self.nav
            self.history = {s:[] for s in self.tape.symbols}
            self.seen.clear()
        rows = {s:self.tape.data[s][self.day][i] for s in self.history}
        ts = next(iter(rows.values()))[0]
        # A missing quote in an unrelated stock must not censor a holding.
        # Never fabricate the path of a stock with an executable order.
        active = self.position or (self.pending if self.pending and self.index >= self.pending['due'] else None)
        if active and rows[active['symbol']][1] is None:
            raise ValueError(f"{self.day} {active['symbol']} 持仓或成交时行情缺失，无法可靠回测")
        stamp = ts.strftime('%Y-%m-%d %H:%M')
        self.clock = (ts+timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M')
        if self.position and (self.exit_next or i>=76):
            self._exit(rows[self.position['symbol']][1], stamp, self.exit_next or '尾盘清仓')
        if self.pending and self.index>=self.pending['due']:
            p, self.pending = self.pending,None
            if not (self.halted or self.daily_halt or self.frozen):
                self._enter(p, rows[p['symbol']][1], stamp)
        if self.position:
            p = self.position
            outcome = hit(p['side'],p['stop'],p['target'],rows[p['symbol']])
            if outcome:
                self._exit(outcome[0],stamp,outcome[1])
        for s,b in rows.items():
            self.history[s].append(b)
        self.nav = self.cash
        if self.position:
            p = self.position
            p['mark'] = rows[p['symbol']][4]
            p['floating'] = p['side']*p['qty']*(p['mark']-p['entry'])-p['entry_fee']
            self.nav += p['side']*p['qty']*p['mark']
        self.peak = max(self.peak, self.nav)
        self.dd = 1-self.nav/self.peak
        self.maxdd = max(self.maxdd,self.dd)
        self._guard()
        if self.halted or self.daily_halt:
            self.pending = None
            if self.position:
                self.exit_next = '风险熔断'
        self._scan(i,self.tape.refs(d))
        if i==77:
            assert self.position is None
            self.daily.append(dict(day=self.day,nav=self.nav,ret=self.nav/self.open_nav-1))
        self.curve.append([self.clock,round(self.nav,4),round(self.dd,7)])
        self.index += 1
        if self.done:
            self.note = '回放完成'
        return True
    def run(self):
        while self.step():
            pass
        return self

def metrics(eng):
    pnls = [t['pnl'] for t in eng.trades]
    wins = [v for v in pnls if v>0]
    losses = [-v for v in pnls if v<0]
    returns = [d['ret'] for d in eng.daily]
    sd = stdev(returns) if len(returns)>1 else 0
    return dict(pnl=eng.nav-eng.cfg.capital, total=eng.nav/eng.cfg.capital-1, mdd=eng.maxdd,
                sharpe=mean(returns)/sd*sqrt(252) if sd else None, trades=len(pnls),
                win=len(wins)/len(pnls) if pnls else None,
                payoff=mean(wins)/mean(losses) if losses and wins else None,
                pf=sum(wins)/sum(losses) if losses else None, expectancy=mean(pnls) if pnls else None,
                fees=eng.fees, impact=eng.slippage, days=len(returns), active=sum(v!=0 for v in returns),
                start=eng.tape.days[eng.start],end=eng.tape.days[eng.end-1],halted=eng.halted)
