"""Real-time manual copy-trading optimal position advisor.

Computes exact optimal position sizes using live US equity market data (no synthetic
or simulated bars) and the published RangeFlow (openingRangeFlow) strategy rules.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
import json
from math import floor, isfinite
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
from threading import Condition, Lock, RLock, Thread
from time import monotonic
from zoneinfo import ZoneInfo

from engine import BARS, NAMES, WARM, Settings, charge, hit
import livefeed
from marketdata import BAR, ET
import opening_flow as flow
import opening_reference
from runtime import _exclusive
import schwab

SHANGHAI = ZoneInfo('Asia/Shanghai')
_AUTO_REFRESH_OPEN = 20.0
_AUTO_REFRESH_IDLE = 90.0
_ACTIVE_WINDOW = 120.0  # Keep background polling active for 2 minutes after last UI read.
_MAX_LOGS = 100


def _now() -> datetime:
    return datetime.now(ET)


def _fmt_et(dt: datetime, seconds: bool = True) -> str:
    return dt.strftime('%Y-%m-%d %H:%M:%S' if seconds else '%Y-%m-%d %H:%M')


def _beijing_for(day: str, hhmm: str) -> str:
    d = date.fromisoformat(day)
    h, m = map(int, hhmm.split(':'))
    dt_et = datetime(d.year, d.month, d.day, h, m, tzinfo=ET)
    dt_bj = dt_et.astimezone(SHANGHAI)
    prefix = '次日 ' if dt_bj.date() > d else ''
    return f"{prefix}{dt_bj.strftime('%H:%M')}"


def _unit_risk(px: float, side: int, cfg: flow.FlowSettings) -> float:
    return (
        px
        * 1.005
        * (
            flow.STOP
            + 2 * cfg.slip / 10000.0
            + 0.00003
            + (cfg.borrow / 36000.0 if side < 0 else 0.0)
        )
        + 0.000195
    )


def _risk_limits(risk_pct: float) -> dict:
    expanded = risk_pct > Settings.MAX_RISK
    return dict(
        expanded=expanded,
        brake=0.04,
        quarter=0.06 if expanded else None,
        trigger=0.11 if expanded else 0.06,
        daily=0.0125 if expanded else 0.0075,
        cap=0.65 if expanded else 0.20,
    )


def _drawdown_tier(dd: float, limits: dict) -> tuple[float, str, bool]:
    """Return (scale, label, halted) matching RangeFlow.size_scale and _guard."""
    if dd + 1e-12 >= limits['trigger']:
        return 0.0, f"已触及 {limits['trigger']:.0%} 暂停线 · 暂停常规开仓", True
    if limits['quarter'] and dd + 1e-12 >= limits['quarter']:
        return 0.25, f"回撤 ≥ {limits['quarter']:.0%} · 降至四分之一档 (25%)", False
    if dd + 1e-12 >= limits['brake']:
        return 0.50, f"回撤 ≥ {limits['brake']:.0%} · 减半档 (50%)", False
    return 1.0, '正常满档 (100%)', False


def compute_position_sizing(
    *,
    px: float,
    side: int,
    nav: float,
    peak: float,
    cfg: flow.FlowSettings,
    extension_factor: float = 1.0,
    scale_override: float | None = None,
) -> dict:
    """Exact RangeFlow position-sizing calculation with full constraint breakdown."""
    limits = _risk_limits(cfg.risk)
    peak = max(peak, nav)
    dd = max(0.0, 1.0 - nav / peak) if peak > 0 else 0.0
    scale, tier_label, halted = _drawdown_tier(dd, limits)
    if scale_override is not None:
        scale = scale_override
        halted = False
    base_budget = nav * (cfg.risk / 100.0)
    effective_budget = base_budget * scale * extension_factor
    unit = _unit_risk(px, side, cfg)
    raw_risk_qty = (effective_budget - 2.0 * cfg.commission - 0.02) / unit if unit > 0 else 0.0
    raw_cap_qty = (nav * limits['cap'] * scale) / (px * 1.005) if px > 0 else 0.0
    qty_by_risk = max(0, floor(raw_risk_qty)) if scale > 0 else 0
    qty_by_cap = max(0, floor(raw_cap_qty)) if scale > 0 else 0
    qty = min(qty_by_risk, qty_by_cap)
    if scale <= 0:
        binding = 'halted'
    elif qty < 1:
        binding = 'insufficient'
    elif qty_by_risk < qty_by_cap:
        binding = 'risk'
    elif qty_by_cap < qty_by_risk:
        binding = 'cap'
    else:
        binding = 'both'

    limit_price = px * (1.0 + side * 0.005)
    stop_price = px * (1.0 - side * flow.STOP)
    target_price = px * (1.0 + side * flow.RangeFlow.target_rate)
    notional = qty * px
    max_notional = qty * limit_price
    weight = notional / nav if nav > 0 else 0.0
    # Estimated worst-case loss at planned 1.5% stop (including slip, fees, borrow).
    entry_est = px * (1.0 + side * cfg.slip / 10000.0)
    stop_est = entry_est * (1.0 - side * flow.STOP) * (1.0 - side * cfg.slip / 10000.0)
    target_est = entry_est * (1.0 + side * flow.RangeFlow.target_rate) * (1.0 - side * cfg.slip / 10000.0)
    entry_fee = charge(entry_est * qty, qty, side < 0, cfg) + (
        entry_est * qty * cfg.borrow / 36000.0 if side < 0 else 0.0
    ) if qty > 0 else 0.0
    stop_exit_fee = charge(stop_est * qty, qty, side > 0, cfg) if qty > 0 else 0.0
    target_exit_fee = charge(target_est * qty, qty, side > 0, cfg) if qty > 0 else 0.0
    est_stop_loss = abs(side * (stop_est - entry_est) * qty - entry_fee - stop_exit_fee) if qty > 0 else 0.0
    est_target_profit = (side * (target_est - entry_est) * qty - entry_fee - target_exit_fee) if qty > 0 else 0.0

    return dict(
        qty=qty,
        qtyByRisk=qty_by_risk,
        qtyByCap=qty_by_cap,
        bindingConstraint=binding,
        nav=nav,
        peak=peak,
        dd=dd,
        riskPct=cfg.risk,
        capPct=limits['cap'] * 100.0,
        baseBudget=base_budget,
        drawdownScale=scale,
        drawdownTierLabel=tier_label,
        halted=halted,
        extensionFactor=extension_factor,
        effectiveBudget=effective_budget,
        unitRisk=unit,
        signalPrice=px,
        limitPrice=limit_price,
        stopPrice=stop_price,
        targetPrice=target_price,
        notional=notional,
        maxNotional=max_notional,
        weight=weight,
        cashRemaining=max(0.0, nav - notional),
        estStopLoss=est_stop_loss,
        estTargetProfit=est_target_profit,
    )


def _sizing_tiers(px: float, side: int, nav: float, peak: float, cfg: flow.FlowSettings, ext: float) -> list[dict]:
    """Compare optimal position sizing across conservative, balanced, and strategy-default tiers."""
    presets = [
        ('保守档 (0.25% 风险 · 20% 上限)', 0.25),
        ('均衡档 (0.50% 风险 · 65% 上限)', 0.50),
        ('策略默认档 (0.90% 风险 · 65% 上限)', 0.90),
    ]
    rows = []
    matched = False
    for label, risk_val in presets:
        sub_cfg = flow.FlowSettings(
            capital=cfg.capital,
            slip=cfg.slip,
            commission=cfg.commission,
            risk=risk_val,
            short=cfg.short,
            borrow=cfg.borrow,
            delay=cfg.delay,
            symbols=cfg.symbols,
        )
        s = compute_position_sizing(px=px, side=side, nav=nav, peak=peak, cfg=sub_cfg, extension_factor=ext)
        is_current = abs(cfg.risk - risk_val) < 1e-6
        matched |= is_current
        rows.append(
            dict(
                label=label,
                riskPct=risk_val,
                capPct=s['capPct'],
                qty=s['qty'],
                notional=s['notional'],
                weight=s['weight'],
                estStopLoss=s['estStopLoss'],
                bindingConstraint=s['bindingConstraint'],
                current=is_current,
            )
        )
    if not matched:
        s = compute_position_sizing(px=px, side=side, nav=nav, peak=peak, cfg=cfg, extension_factor=ext)
        rows.append(
            dict(
                label=f'当前自定档 ({cfg.risk:.2f}% 风险 · {s["capPct"]:.0f}% 上限)',
                riskPct=cfg.risk,
                capPct=s['capPct'],
                qty=s['qty'],
                notional=s['notional'],
                weight=s['weight'],
                estStopLoss=s['estStopLoss'],
                bindingConstraint=s['bindingConstraint'],
                current=True,
            )
        )
    return rows


class _SingleDayTape:
    def __init__(self, symbols, day, bars_by_symbol, refs):
        self.symbols = tuple(symbols)
        self.split = WARM
        self.days = [None] * WARM + [day]
        self.data = {s: {day: list(bars_by_symbol[s])} for s in symbols}
        self._refs = dict(refs)

    def refs(self, d):
        assert d == WARM
        return self._refs


def _build_fusion_refs(symbols, history_by_symbol, prior_days) -> dict[str, flow.FusionReference]:
    if len(prior_days) < WARM:
        raise ValueError(f'需要至少 {WARM} 个完整历史交易日以计算开盘基准')
    window20 = prior_days[-WARM:]
    refs = {}
    for s in symbols:
        past = [history_by_symbol[s][d] for d in window20]
        refs[s] = flow.fusion_reference(
            [[b[5] for b in day[:6]] for day in past],
            [day[0][1] for day in past[-14:]],
            [day[5][4] for day in past[-14:]],
            past[-1][-1][4],
        )
    return refs


def _evaluate_scheduled_execution(pending: dict, bars: list[tuple], cfg: flow.FlowSettings) -> dict | None:
    """Evaluate what happened at the real scheduled entry bar (10:05 or 10:10 ET) through latest bar."""
    due = pending['due']  # bar index: 7 = 10:05 ET (delay=1), 8 = 10:10 ET (delay=2)
    if len(bars) <= due:
        return None
    entry_bar = bars[due]
    side = pending['side']
    qty = pending['qty']
    raw_open = entry_bar[1]
    entry_price = raw_open * (1.0 + side * cfg.slip / 10000.0)
    limit_price = pending['limit']
    entry_stamp = entry_bar[0].strftime('%Y-%m-%d %H:%M')
    if side * (entry_price - limit_price) > 0:
        return dict(
            scheduledAt=entry_stamp,
            scheduledOpen=raw_open,
            slippedEntry=entry_price,
            fillable=False,
            status='超限放弃',
            reason=f'开盘加滑点 ${entry_price:.2f} 超出限价 ${limit_price:.2f}，按规则放弃不追价',
            stopPrice=pending['stop'],
            targetPrice=pending['target'],
            exitAt=None,
            exitPrice=None,
            exitReason=None,
            pnl=0.0,
            ret=0.0,
        )
    stop_price = entry_price * (1.0 - side * flow.STOP)
    target_price = entry_price * (1.0 + side * flow.RangeFlow.target_rate)
    entry_fee = charge(entry_price * qty, qty, side < 0, cfg) + (
        entry_price * qty * cfg.borrow / 36000.0 if side < 0 else 0.0
    )
    exit_at = exit_price = exit_reason = None
    for idx in range(due, len(bars)):
        b = bars[idx]
        stamp = b[0].strftime('%Y-%m-%d %H:%M')
        if idx >= 76:
            exit_price = b[1] * (1.0 - side * cfg.slip / 10000.0)
            exit_at = stamp
            exit_reason = '尾盘清仓'
            break
        outcome = hit(side, stop_price, target_price, b)
        if outcome:
            exit_price = outcome[0] * (1.0 - side * cfg.slip / 10000.0)
            exit_at = stamp
            exit_reason = outcome[1]
            break
    if exit_reason:
        exit_fee = charge(exit_price * qty, qty, side > 0, cfg)
        pnl = side * (exit_price - entry_price) * qty - entry_fee - exit_fee
        status = f'已触发{exit_reason}'
    else:
        mark = bars[-1][4]
        pnl = side * (mark - entry_price) * qty - entry_fee
        status = '盘中持仓跟踪中'
    notional = entry_price * qty
    return dict(
        scheduledAt=entry_stamp,
        scheduledOpen=raw_open,
        slippedEntry=entry_price,
        fillable=True,
        status=status,
        reason=exit_reason or '按 10:05 限价可成交，止损/止盈与 15:50 退出监控中',
        stopPrice=stop_price,
        targetPrice=target_price,
        exitAt=exit_at,
        exitPrice=exit_price,
        exitReason=exit_reason,
        pnl=pnl,
        ret=pnl / notional if notional > 0 else 0.0,
    )


def evaluate_completed_opening(
    *,
    day: str,
    symbols: tuple[str, ...],
    session_bars: dict[str, list[tuple]],
    refs: dict[str, flow.FusionReference],
    nav: float,
    peak: float,
    daily_open_nav: float,
    frozen: bool,
    cfg: flow.FlowSettings,
) -> dict:
    """Run exact RangeFlow 10:00 ET evaluation on >=6 completed 5-minute bars."""
    min_bars = min(len(session_bars[s]) for s in symbols)
    if min_bars < 6:
        raise ValueError('开盘前 6 根 5 分钟线尚未全部收盘')
    # Feed only the first 6 bars to evaluate the exact 10:00 ET decision.
    six_bars = {s: session_bars[s][:6] for s in symbols}
    tape = _SingleDayTape(symbols, day, six_bars, refs)
    eng = flow.make(flow.MODEL, tape, cfg, WARM, WARM + 1)
    eng.nav = eng.cash = nav
    eng.peak = max(peak, nav)
    eng.open_nav = daily_open_nav
    eng.dd = max(0.0, 1.0 - eng.nav / eng.peak) if eng.peak > 0 else 0.0
    eng.frozen = frozen
    eng.daily_halt = eng.nav <= eng.open_nav * (1.0 - eng.day_limit)
    if eng.reached(eng.trigger):
        eng.halted = True
        eng.cooldown = 0  # Check whether recovery probe conditions hold if user already cooled down.
    # Step 6 bars (09:30..09:55 -> closes at 10:00 ET). Keep eng.nav/dd/open_nav exact.
    for i in range(6):
        rows = {s: six_bars[s][i] for s in symbols}
        ts = next(iter(rows.values()))[0]
        eng.clock = (ts + BAR).strftime('%Y-%m-%d %H:%M')
        for s, b in rows.items():
            eng.history[s].append(b)
        eng._scan(i, refs)
        eng.index += 1

    # Restore exact account drawdown/halted inspection (in case _scan cleared halted for a probe).
    limits = _risk_limits(cfg.risk)
    dd = max(0.0, 1.0 - nav / max(peak, nav)) if max(peak, nav) > 0 else 0.0
    dd_scale, dd_label, dd_halted = _drawdown_tier(dd, limits)

    # Also compute a "clean strategy signal" (ignoring frozen/daily_halt/halted) so user can see
    # if a stock qualified technically even while account-level risk guard paused new entries.
    raw_state = eng.last
    per_symbol = {}
    for s in symbols:
        item = dict(raw_state.get(s, {}))
        bars6 = six_bars[s]
        ref = refs[s]
        conf = flow.confirmation(bars6, ref)
        vol_sum = sum(b[5] for b in bars6)
        first_vol = bars6[0][5]
        open0 = bars6[0][1]
        close5 = bars6[5][4]
        first_rng = (bars6[0][2] - bars6[0][3]) / open0
        signed_side = 1 if close5 >= open0 else -1
        last_move = signed_side * (bars6[5][4] / bars6[4][4] - 1.0)
        ref_sizing = compute_position_sizing(
            px=close5,
            side=signed_side if (signed_side > 0 or cfg.short) else 1,
            nav=nav,
            peak=peak,
            cfg=cfg,
            extension_factor=conf['extensionFactor'],
        )
        per_symbol[s] = dict(
            symbol=s,
            name=NAMES[s],
            open0930=open0,
            close1000=close5,
            vwap=item.get('mid'),
            volume30m=vol_sum,
            refVolume30m=ref.volume,
            firstVolume=first_vol,
            refFirstVolume=ref.first_volume,
            width14=ref.width,
            previousClose=ref.previous_close,
            rv=item.get('rv'),
            firstRange=item.get('firstRange', first_rng),
            signedLastMove=item.get('signedLastMove', last_move),
            priceDispersion=item.get('priceDispersion'),
            earlyReturn=item.get('earlyReturn'),
            peerMedianReturn=item.get('peerMedianReturn'),
            peerMeanVolume=item.get('peerMeanVolume'),
            peerMaxVolume=item.get('peerMaxVolume'),
            relativePriority=item.get('relativePriority'),
            openingBand=conf['openingBand'],
            openingConfirmed=conf['openingConfirmed'],
            extensionFactor=conf['extensionFactor'],
            direction=item.get('direction', 0),
            msg=item.get('msg', ''),
            rules=item.get('rules', []),
            referenceSizing=ref_sizing,
        )

    pending = eng.pending
    scheduled_hhmm = '10:05' if cfg.delay == 1 else '10:10'
    exit_bj = _beijing_for(day, '15:50')
    entry_bj = _beijing_for(day, scheduled_hhmm)

    if pending:
        sym = pending['symbol']
        side = pending['side']
        ext = pending.get('extensionFactor', 1.0)
        scale_override = pending.get('probeScale')
        sizing = compute_position_sizing(
            px=pending['reference'],
            side=side,
            nav=nav,
            peak=peak,
            cfg=cfg,
            extension_factor=ext,
            scale_override=scale_override,
        )
        # Assert exact mathematical parity with RangeFlow engine!
        assert sizing['qty'] == pending['qty'], (sizing['qty'], pending['qty'])
        sched = _evaluate_scheduled_execution(pending, session_bars[sym], cfg)
        optimal = dict(
            action='BUY' if side > 0 else 'SELL_SHORT',
            actionLabel='做多买入' if side > 0 else '做空卖出',
            provisional=False,
            isProbe=bool(pending.get('probeScale')),
            probeScale=pending.get('probeScale'),
            day=day,
            signalAt=pending['signal'],
            scheduledEntryET=f'{day} {scheduled_hhmm}',
            scheduledEntryBeijing=entry_bj,
            exitTimeET='15:50',
            exitTimeBeijing=exit_bj,
            symbol=sym,
            name=NAMES[sym],
            side=side,
            rv=pending['rv'],
            openingBand=pending.get('openingBand'),
            openingConfirmed=pending.get('openingConfirmed'),
            extensionFactor=ext,
            firstRange=pending.get('firstRange'),
            signedLastMove=pending.get('signedLastMove'),
            earlyReturn=pending.get('earlyReturn'),
            peerMedianReturn=pending.get('peerMedianReturn'),
            peerMeanVolume=pending.get('peerMeanVolume'),
            peerMaxVolume=pending.get('peerMaxVolume'),
            relativePriority=pending.get('relativePriority'),
            priceDispersion=pending.get('priceDispersion'),
            sizing=sizing,
            tiers=_sizing_tiers(pending['reference'], side, nav, peak, cfg, ext),
            scheduledCheck=sched,
            reason=f"{sym} 通过全部 10:00 ET 开盘规则，按当前真实净值计算最优仓位 {sizing['qty']} 股",
        )
        per_symbol[sym]['selected'] = True
        per_symbol[sym]['msg'] = '★ 最优入选'
    else:
        reason = eng.note or '无符合条件的标的'
        if frozen:
            detail = '已手动停止新开仓，当前最优仓位为空仓（持有 100% 现金）。'
        elif eng.daily_halt:
            detail = f"当日亏损达到 {limits['daily']:.2%} 日内熔断线，今日停止开仓，保持空仓。"
        elif dd_halted:
            detail = (
                f"当前账户回撤 {dd:.2%} 已触及 {limits['trigger']:.0%} 组合暂停线，"
                f"暂停常规开仓（仅冷静期满后且量比 ≥ 1.50×、波动 ≤ 2.50% 时允许试单）。"
            )
        else:
            max_rv = max((per_symbol[s]['rv'] or 0.0) for s in symbols)
            detail = (
                f"{day} 10:00 ET 扫描完成：股票池 {len(symbols)} 只标的均未同时满足全部开盘条件"
                f"（最高量比 {max_rv:.2f}×），按策略规则全天保持空仓，不强行交易。"
            )
        optimal = dict(
            action='CASH',
            actionLabel='空仓观望',
            provisional=False,
            isProbe=False,
            probeScale=None,
            day=day,
            signalAt=f'{day} 10:00',
            scheduledEntryET=f'{day} {scheduled_hhmm}',
            scheduledEntryBeijing=entry_bj,
            exitTimeET='15:50',
            exitTimeBeijing=exit_bj,
            symbol=None,
            name=None,
            side=0,
            sizing=dict(
                qty=0,
                nav=nav,
                peak=max(peak, nav),
                dd=dd,
                riskPct=cfg.risk,
                capPct=limits['cap'] * 100.0,
                drawdownScale=dd_scale,
                drawdownTierLabel=dd_label,
                halted=dd_halted,
                notional=0.0,
                weight=0.0,
                cashRemaining=nav,
                estStopLoss=0.0,
                estTargetProfit=0.0,
            ),
            tiers=[],
            scheduledCheck=None,
            reason=reason,
            detail=detail,
        )

    return dict(
        day=day,
        completed=True,
        optimal=optimal,
        symbols=per_symbol,
        recovery=eng.recovery(),
        limits=limits,
    )


def evaluate_opening_in_progress(
    *,
    day: str,
    symbols: tuple[str, ...],
    session_bars: dict[str, list[tuple]],
    forming_bars: dict[str, tuple | None],
    quotes: dict[str, dict],
    refs: dict[str, flow.FusionReference],
    nav: float,
    peak: float,
    cfg: flow.FlowSettings,
) -> dict:
    """Live 09:30–10:00 ET opening half-hour real-time progress and provisional sizing preview."""
    completed_count = min(len(session_bars[s]) for s in symbols)
    limits = _risk_limits(cfg.risk)
    dd = max(0.0, 1.0 - nav / max(peak, nav)) if max(peak, nav) > 0 else 0.0
    dd_scale, dd_label, dd_halted = _drawdown_tier(dd, limits)

    per_symbol = {}
    candidates = []
    for s in symbols:
        bars = list(session_bars[s])
        fbar = forming_bars.get(s)
        all_bars = bars + ([fbar] if fbar else [])
        ref = refs[s]
        q = quotes.get(s, {})
        live_px = q.get('price') or (all_bars[-1][4] if all_bars else ref.previous_close)
        open0 = all_bars[0][1] if all_bars else (q.get('open') or live_px)
        first_rng = (all_bars[0][2] - all_bars[0][3]) / open0 if all_bars else None
        vol_so_far = sum(b[5] for b in bars) + (fbar[5] if fbar else 0.0)
        elapsed_slots = max(0.5, len(bars) + (0.5 if fbar else 0.0))
        projected_rv = (vol_so_far * (6.0 / min(6.0, elapsed_slots))) / ref.volume if ref.volume else 0.0
        actual_rv = vol_so_far / ref.volume if ref.volume else 0.0
        weighted = (
            sum(b[4] * b[5] for b in all_bars) / sum(b[5] for b in all_bars)
            if all_bars and sum(b[5] for b in all_bars) > 0
            else live_px
        )
        side = 1 if live_px > open0 else (-1 if live_px < open0 and cfg.short else 0)
        aligned = bool(side and side * (live_px - weighted) > 0)
        rng_ok = first_rng is not None and first_rng + 1e-12 >= flow.RangeFlow.first_range
        thresh = flow.RelativeFlow.short_volume if side < 0 else flow.RelativeFlow.long_volume
        rv_ok = projected_rv >= thresh
        rules = [
            {'label': f'预计开盘量比 {projected_rv:.2f}×（已达 {actual_rv:.2f}×）', 'pass': rv_ok},
            {'label': '均价同向', 'pass': aligned},
        ]
        if first_rng is not None:
            rules.append(
                {'label': f'首五分钟振幅 {first_rng:.2%}（门槛 0.90%）', 'pass': rng_ok}
            )
        sizing = compute_position_sizing(
            px=live_px,
            side=side or 1,
            nav=nav,
            peak=peak,
            cfg=cfg,
            extension_factor=1.0,
        )
        msg = '盘中预估候选' if (side and aligned and rng_ok and rv_ok) else '开盘观察中'
        if msg == '盘中预估候选':
            candidates.append((projected_rv, s, side))
        per_symbol[s] = dict(
            symbol=s,
            name=NAMES[s],
            open0930=open0,
            close1000=live_px,
            vwap=weighted,
            volume30m=vol_so_far,
            refVolume30m=ref.volume,
            firstVolume=all_bars[0][5] if all_bars else 0.0,
            refFirstVolume=ref.first_volume,
            width14=ref.width,
            previousClose=ref.previous_close,
            rv=projected_rv,
            actualRv=actual_rv,
            firstRange=first_rng,
            signedLastMove=None,
            openingBand=None,
            openingConfirmed=None,
            extensionFactor=1.0,
            direction=side if msg == '盘中预估候选' else 0,
            msg=msg,
            rules=rules,
            referenceSizing=sizing,
        )

    scheduled_hhmm = '10:05' if cfg.delay == 1 else '10:10'
    exit_bj = _beijing_for(day, '15:50')
    entry_bj = _beijing_for(day, scheduled_hhmm)

    if candidates and not dd_halted:
        projected_rv, sym, side = max(candidates, key=lambda x: (x[0], -ord(x[1][0])))
        sizing = per_symbol[sym]['referenceSizing']
        optimal = dict(
            action='BUY' if side > 0 else 'SELL_SHORT',
            actionLabel=('预估做多 ' if side > 0 else '预估做空 ') + sym,
            provisional=True,
            isProbe=False,
            probeScale=None,
            day=day,
            signalAt=f'{day} 10:00（待收盘锁定）',
            scheduledEntryET=f'{day} {scheduled_hhmm}',
            scheduledEntryBeijing=entry_bj,
            exitTimeET='15:50',
            exitTimeBeijing=exit_bj,
            symbol=sym,
            name=NAMES[sym],
            side=side,
            rv=projected_rv,
            extensionFactor=1.0,
            sizing=sizing,
            tiers=_sizing_tiers(sizing['signalPrice'], side, nav, peak, cfg, 1.0),
            scheduledCheck=None,
            reason=f'开盘 30 分钟观察中（已完成 {completed_count}/6 根）：{sym} 暂居候选首位，10:00 ET 锁定最终仓位',
        )
    else:
        optimal = dict(
            action='CASH',
            actionLabel='开盘观察中 · 暂持现金',
            provisional=True,
            isProbe=False,
            probeScale=None,
            day=day,
            signalAt=f'{day} 10:00（待收盘锁定）',
            scheduledEntryET=f'{day} {scheduled_hhmm}',
            scheduledEntryBeijing=entry_bj,
            exitTimeET='15:50',
            exitTimeBeijing=exit_bj,
            symbol=None,
            name=None,
            side=0,
            sizing=dict(
                qty=0,
                nav=nav,
                peak=max(peak, nav),
                dd=dd,
                riskPct=cfg.risk,
                capPct=limits['cap'] * 100.0,
                drawdownScale=dd_scale,
                drawdownTierLabel=dd_label,
                halted=dd_halted,
                notional=0.0,
                weight=0.0,
                cashRemaining=nav,
                estStopLoss=0.0,
                estTargetProfit=0.0,
            ),
            tiers=[],
            scheduledCheck=None,
            reason=f'开盘 30 分钟观察中（已完成 {completed_count}/6 根 5 分钟线），等待 10:00 ET 最终判定',
            detail='10:00 ET 六根 5 分钟线全部收盘后将自动锁定当日最优仓位、限价、止损与止盈。',
        )
    return dict(
        day=day,
        completed=False,
        completedOpeningBars=completed_count,
        optimal=optimal,
        symbols=per_symbol,
        limits=limits,
    )


def _evaluate_recent_days(
    *,
    symbols: tuple[str, ...],
    history: dict[str, dict[str, list[tuple]]],
    common_days: list[str],
    nav: float,
    peak: float,
    cfg: flow.FlowSettings,
    limit: int = 12,
) -> list[dict]:
    """Evaluate recent completed real trading days using user's current NAV & parameters."""
    if len(common_days) <= WARM:
        return []
    out = []
    start_idx = max(WARM, len(common_days) - limit)
    for idx in range(len(common_days) - 1, start_idx - 1, -1):
        day = common_days[idx]
        prior = common_days[idx - WARM : idx]
        refs = _build_fusion_refs(symbols, history, prior)
        day_bars = {s: history[s][day] for s in symbols}
        ev = evaluate_completed_opening(
            day=day,
            symbols=symbols,
            session_bars=day_bars,
            refs=refs,
            nav=nav,
            peak=peak,
            daily_open_nav=nav,
            frozen=False,
            cfg=cfg,
        )
        opt = ev['optimal']
        sched = opt.get('scheduledCheck')
        out.append(
            dict(
                day=day,
                action=opt['action'],
                actionLabel=opt['actionLabel'],
                symbol=opt['symbol'],
                side=opt['side'],
                qty=opt['sizing']['qty'],
                weight=opt['sizing']['weight'],
                notional=opt['sizing']['notional'],
                signalPrice=opt['sizing'].get('signalPrice'),
                limitPrice=opt['sizing'].get('limitPrice'),
                rv=opt.get('rv'),
                extensionFactor=opt.get('extensionFactor'),
                scheduledOpen=sched['scheduledOpen'] if sched else None,
                fillable=sched['fillable'] if sched else None,
                exitReason=sched['exitReason'] if sched else None,
                exitPrice=sched['exitPrice'] if sched else None,
                pnl=sched['pnl'] if sched else 0.0,
                ret=sched['ret'] if sched else 0.0,
                status=sched['status'] if sched else opt['reason'],
            )
        )
    return out


class DeskAdvisor:
    """Real-time manual copy-trading desk backend backed exclusively by live market data."""

    def __init__(self, directory: Path | str, *, broker_lock: Lock | None = None, auto_start: bool = True):
        self._dir = Path(directory)
        self._path = self._dir / 'desk.json'
        self._owner = _exclusive(self._dir)
        self._broker_lock = broker_lock or Lock()
        self.lock = RLock()
        self._cv = Condition(self.lock)
        self._closed = False
        self._refreshing = False
        self._last_access = monotonic()
        self._last_fetch = 0.0
        self.session = secrets.token_urlsafe(18)
        self.revision = 0
        self.bundle: dict | None = None
        self.error = ''
        self.logs: list[dict] = []
        self.manual_fill: dict | None = None
        try:
            if self._path.exists():
                self._restore(json.loads(self._path.read_bytes()))
            else:
                self._init_defaults()
                self._save()
            self._thread = Thread(target=self._loop, name='live-desk', daemon=True)
            if auto_start:
                self._thread.start()
        except BaseException:
            self._owner.close()
            raise

    @property
    def waiting(self) -> bool:
        return False

    @property
    def running(self) -> bool:
        return False

    def close(self):
        with self._cv:
            if self._closed:
                return
            self._closed = True
            self._cv.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        self._owner.close()

    def _init_defaults(self):
        self.source = 'live'
        self.cfg = flow.FlowSettings(short=True, delay=1, symbols=flow.DEFAULT)
        self.nav = float(self.cfg.capital)
        self.peak = float(self.cfg.capital)
        self.daily_open_nav = float(self.cfg.capital)
        self.frozen = False
        self.auto_refresh = True
        self.manual_fill = None
        self.logs = []
        self._log('实时跟单仓位引擎已就绪 · 真实美股行情')

    def _log(self, reason: str):
        self.logs.append(dict(at=_fmt_et(_now()), reason=reason))
        del self.logs[:-_MAX_LOGS]

    def _save(self):
        payload = dict(
            version=1,
            source=self.source,
            config=asdict(self.cfg),
            account=dict(
                nav=self.nav,
                peak=self.peak,
                dailyOpenNav=self.daily_open_nav,
                frozen=self.frozen,
                autoRefresh=self.auto_refresh,
            ),
            manualFill=self.manual_fill,
            logs=self.logs,
        )
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        with NamedTemporaryFile('w', dir=self._dir, encoding='utf-8', delete=False) as f:
            try:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
                f.close()
                os.replace(f.name, self._path)
            finally:
                f.close()
                Path(f.name).unlink(missing_ok=True)
        self.revision += 1

    def _restore(self, saved: dict):
        if not isinstance(saved, dict) or saved.get('version') != 1:
            self._init_defaults()
            return
        source = saved.get('source', 'live')
        if source not in ('live', 'schwab'):
            source = 'live'
        if source == 'schwab' and not schwab.configured():
            source = 'live'
        raw_cfg = saved.get('config') or {}
        syms = tuple(raw_cfg.get('symbols') or flow.DEFAULT)
        try:
            cfg = flow.FlowSettings(**{**raw_cfg, 'symbols': syms})
        except (TypeError, ValueError, OverflowError):
            cfg = flow.FlowSettings(short=True, delay=1, symbols=flow.DEFAULT)
        if not 1 <= len(cfg.symbols) <= len(flow.AVAILABLE) or len(set(cfg.symbols)) != len(cfg.symbols):
            cfg = flow.FlowSettings(**{**asdict(cfg), 'symbols': flow.DEFAULT})
        acc = saved.get('account') or {}
        nav = float(acc.get('nav', cfg.capital))
        if not isfinite(nav) or not 1000 <= nav <= 100_000_000:
            nav = float(cfg.capital)
        peak = float(acc.get('peak', nav))
        if not isfinite(peak) or peak < nav or peak > 100_000_000:
            peak = nav
        daily_open = float(acc.get('dailyOpenNav', nav))
        if not isfinite(daily_open) or not 1000 <= daily_open <= 100_000_000:
            daily_open = nav
        self.source = source
        self.cfg = cfg
        self.nav = nav
        self.peak = peak
        self.daily_open_nav = daily_open
        self.frozen = bool(acc.get('frozen', False))
        self.auto_refresh = bool(acc.get('autoRefresh', True))
        self.manual_fill = saved.get('manualFill') if isinstance(saved.get('manualFill'), dict) else None
        self.logs = list(saved.get('logs') or [])[-_MAX_LOGS:]

    def update_config(self, payload: dict) -> dict:
        with self.lock:
            if not isinstance(payload, dict):
                raise ValueError('请发送配置对象')
            source = payload.get('source', self.source)
            if source not in ('live', 'schwab'):
                raise ValueError('仅支持真实美股实时行情或嘉信只读行情')
            if source == 'schwab' and not schwab.configured():
                raise ValueError('嘉信只读凭据未配置')

            raw_cfg = payload.get('config') if isinstance(payload.get('config'), dict) else payload
            prev_symbols = self.cfg.symbols
            symbols = raw_cfg.get('symbols', list(prev_symbols))
            if not isinstance(symbols, list) or not 1 <= len(symbols) <= len(flow.AVAILABLE):
                raise ValueError(f'请选择 1 至 {len(flow.AVAILABLE)} 只美股')
            if len(set(symbols)) != len(symbols):
                raise ValueError('股票列表中存在重复代码')

            nav = payload.get('nav', raw_cfg.get('capital', self.nav))
            if type(nav) not in (int, float) or not isfinite(nav) or not 1000 <= nav <= 10_000_000:
                raise ValueError('当前账户真实净值须在 1,000 至 10,000,000 USD 之间')
            peak = payload.get('peak', self.peak)
            if 'nav' in payload and 'peak' not in payload:
                peak = max(self.peak, nav)
            if type(peak) not in (int, float) or not isfinite(peak) or not nav <= peak <= 100_000_000:
                raise ValueError('账户历史峰值净值不能低于当前真实净值')
            daily_open = payload.get('dailyOpenNav', nav if 'nav' in payload and 'dailyOpenNav' not in payload else self.daily_open_nav)
            if type(daily_open) not in (int, float) or not isfinite(daily_open) or not 1000 <= daily_open <= 100_000_000:
                raise ValueError('当日开盘净值无效')

            try:
                cfg = flow.FlowSettings(
                    capital=float(nav),
                    slip=float(raw_cfg.get('slip', self.cfg.slip)),
                    commission=float(raw_cfg.get('commission', self.cfg.commission)),
                    risk=float(raw_cfg.get('risk', self.cfg.risk)),
                    short=bool(raw_cfg.get('short', self.cfg.short)),
                    borrow=float(raw_cfg.get('borrow', self.cfg.borrow)),
                    delay=int(raw_cfg.get('delay', self.cfg.delay)),
                    symbols=tuple(symbols),
                )
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(str(exc)) from exc

            symbols_changed = set(cfg.symbols) != set(prev_symbols) or source != self.source
            self.source = source
            self.cfg = cfg
            self.nav = float(nav)
            self.peak = float(peak)
            self.daily_open_nav = float(daily_open)
            if 'frozen' in payload:
                self.frozen = bool(payload['frozen'])
            if 'autoRefresh' in payload:
                self.auto_refresh = bool(payload['autoRefresh'])
            if symbols_changed:
                self.bundle = None
                self._last_fetch = 0.0
            dd = 1.0 - self.nav / self.peak if self.peak > 0 else 0.0
            self._log(
                f'更新实盘参数 · 净值 ${self.nav:,.2f} · 回撤 {dd:.2%} · 风险 {cfg.risk:.2f}% · '
                f'{"多空" if cfg.short else "只做多"} · {len(cfg.symbols)} 股'
            )
            self._save()
            self._cv.notify_all()
        if symbols_changed:
            self.refresh(force_history=False)
        return self.snapshot()

    def record_fill(self, payload: dict) -> dict:
        with self.lock:
            if not isinstance(payload, dict):
                raise ValueError('请发送成交记录对象')
            action = payload.get('action', 'record')
            if action == 'clear':
                self.manual_fill = None
                self._log('已清除手动成交跟踪记录')
                self._save()
                return self.snapshot()
            if action != 'record':
                raise ValueError('不支持的成交记录操作')
            sym = payload.get('symbol')
            side = payload.get('side')
            qty = payload.get('qty')
            price = payload.get('price')
            if sym not in NAMES:
                raise ValueError('不支持的股票代码')
            if side not in (1, -1):
                raise ValueError('方向必须为做多 (1) 或做空 (-1)')
            if type(qty) is not int or not 1 <= qty <= 1_000_000:
                raise ValueError('成交股数须为正整数')
            if type(price) not in (int, float) or not isfinite(price) or not 0 < price < 1e7:
                raise ValueError('成交价格须为正数')
            day = self.bundle['today'] if self.bundle else _now().date().isoformat()
            self.manual_fill = dict(
                day=day,
                symbol=sym,
                side=side,
                qty=qty,
                entryPrice=float(price),
                stopPrice=float(price) * (1.0 - side * flow.STOP),
                targetPrice=float(price) * (1.0 + side * flow.RangeFlow.target_rate),
                recordedAt=_fmt_et(_now()),
            )
            self._log(
                f"记录实盘手动成交 · {'买入' if side > 0 else '卖空'} {sym} × {qty} @ ${price:.2f}"
            )
            self._save()
        return self.snapshot()

    def _fetch_schwab_bundle(self, symbols: tuple[str, ...], now: datetime) -> dict:
        today = now.date()
        today_iso = today.isoformat()
        full_today = livefeed.is_full_trading_day(today)
        prior_days = livefeed.recent_full_days(today, WARM)
        target_ref_day = today_iso if full_today else prior_days[-1].isoformat()
        refs = {}
        today_bars = {}
        quotes = {}
        with self._broker_lock:
            for s in symbols:
                refs[s] = opening_reference.fusion(s, target_ref_day)
                raw_bars = schwab.read_bars(s, target_ref_day) if now.time() >= time(9, 30) or not full_today else []
                parsed = [
                    (datetime.fromisoformat(r[0]).replace(tzinfo=ET), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                    for r in raw_bars
                ]
                today_bars[s] = parsed
                last_px = parsed[-1][4] if parsed else refs[s].previous_close
                quotes[s] = dict(
                    symbol=s,
                    price=last_px,
                    open=parsed[0][1] if parsed else None,
                    previousClose=refs[s].previous_close,
                    change=last_px - refs[s].previous_close,
                    changePct=last_px / refs[s].previous_close - 1.0,
                    volume=sum(b[5] for b in parsed) if parsed else None,
                    marketState='REG_MKT' if full_today and time(9, 30) <= now.time() < time(16, 0) else 'CLOSED',
                    quoteTime=parsed[-1][0].strftime('%Y-%m-%d %H:%M:%S') if parsed else '',
                    exchange='US',
                    source='嘉信只读行情',
                )
        return dict(
            fetchedAt=_fmt_et(now),
            today=today_iso,
            todayIsFullDay=full_today,
            todayComplete=len(today_bars[symbols[0]]) == BARS if symbols else False,
            symbols=symbols,
            quotes=quotes,
            history={},
            commonPriorDays=[],
            schwabRefDay=target_ref_day,
            schwabRefs=refs,
            todayBars=today_bars,
            formingBars={s: None for s in symbols},
            source='嘉信只读美股行情',
        )

    def refresh(self, *, force_history: bool = False) -> bool:
        with self.lock:
            if self._refreshing:
                return False
            self._refreshing = True
            source = self.source
            symbols = self.cfg.symbols
        try:
            now = _now()
            if source == 'schwab':
                bundle = self._fetch_schwab_bundle(symbols, now)
            else:
                bundle = livefeed.fetch_market_bundle(symbols, force_history=force_history, now=now)
            with self.lock:
                # Discard stale result if user changed symbols/source mid-fetch.
                if self.cfg.symbols == symbols and self.source == source:
                    self.bundle = bundle
                    self.error = ''
                    self._last_fetch = monotonic()
                    self.revision += 1
            return True
        except Exception as exc:
            with self.lock:
                self.error = str(exc) or f'实时行情拉取失败 ({type(exc).__name__})'
                self._log('行情拉取异常 · ' + self.error)
                self._last_fetch = monotonic()
                self.revision += 1
            return False
        finally:
            with self._cv:
                self._refreshing = False
                self._cv.notify_all()

    def _loop(self):
        # Perform an initial fetch asynchronously so server startup is instant.
        self.refresh()
        while True:
            with self._cv:
                if self._closed:
                    return
                now = _now()
                in_market = livefeed.is_full_trading_day(now.date()) and time(9, 25) <= now.time() < time(16, 5)
                interval = _AUTO_REFRESH_OPEN if in_market else _AUTO_REFRESH_IDLE
                active_client = (monotonic() - self._last_access) < _ACTIVE_WINDOW
                if not self.auto_refresh or not active_client:
                    self._cv.wait(5.0)
                    continue
                wait = (self._last_fetch + interval) - monotonic()
                if wait > 0:
                    self._cv.wait(min(wait, 5.0))
                    continue
            self.refresh()

    def _market_phase(self, now: datetime, bundle: dict) -> tuple[str, str, str, str]:
        """Return (phase, phaseLabel, activeDay, countdownText)."""
        today = bundle['today']
        today_date = date.fromisoformat(today)
        full_today = bundle['todayIsFullDay']
        today_bars = bundle['todayBars']
        forming = bundle['formingBars']
        syms = bundle['symbols']
        has_today_activity = any(today_bars.get(s) or forming.get(s) for s in syms)
        min_today = min((len(today_bars.get(s, ())) for s in syms), default=0)
        scheduled_min = 5 if self.cfg.delay == 1 else 10
        scheduled_t = time(10, scheduled_min)

        if full_today and time(9, 30) <= now.time() < time(16, 0) and (has_today_activity or now.time() >= time(9, 31)):
            if min_today < 6:
                target = datetime.combine(today_date, time(10, 0), ET)
                rem = max(0, int((target - now).total_seconds()))
                return (
                    'opening_scan',
                    f'开盘 30 分钟实时扫描（已完成 {min_today}/6 根）',
                    today,
                    f'距 10:00 ET 锁定最终仓位 {rem // 60:02d}:{rem % 60:02d}',
                )
            if now.time() < scheduled_t:
                target = datetime.combine(today_date, scheduled_t, ET)
                rem = max(0, int((target - now).total_seconds()))
                return (
                    'entry_window',
                    f'手动跟单窗口（10:00 已锁定 · 计划 10:{scheduled_min:02d} ET 入场）',
                    today,
                    f'距计划入场 10:{scheduled_min:02d} ET 还有 {rem // 60:02d}:{rem % 60:02d}',
                )
            exit_dt = datetime.combine(today_date, time(15, 50), ET)
            if now < exit_dt:
                rem = int((exit_dt - now).total_seconds())
                return (
                    'intraday',
                    '常规交易时段 · 实时盘中监控',
                    today,
                    f'距 15:50 ET 尾盘清仓 {rem // 3600} 小时 {(rem % 3600) // 60:02d} 分',
                )
            return ('intraday', '尾盘清仓窗口（15:50–16:00 ET）', today, '已过 15:50 ET 尾盘退出时点，收盘不隔夜')

        if full_today and now.time() >= time(16, 0) and min_today >= 6:
            nxt = livefeed.next_full_trading_day(today_date)
            return (
                'after_close',
                f'当日已收盘 · 展示 {today} 真实盘中复盘',
                today,
                f'下一完整交易日 {nxt.isoformat()} 10:00 ET（北京 {_beijing_for(nxt.isoformat(), "10:00")}）',
            )

        last_full = (
            bundle['commonPriorDays'][-1]
            if bundle.get('commonPriorDays')
            else bundle.get('schwabRefDay', today)
        )
        if full_today and now.time() < time(9, 30):
            open_dt = datetime.combine(today_date, time(9, 30), ET)
            rem = int((open_dt - now).total_seconds())
            return (
                'pre_open',
                f'盘前待开盘 · 参考最近完整交易日 {last_full}',
                last_full,
                f'距今日 09:30 ET 开盘 {rem // 3600} 小时 {(rem % 3600) // 60:02d} 分（10:00 ET 出信号）',
            )
        nxt = livefeed.next_full_trading_day(today_date)
        return (
            'non_trading',
            f'休市 / 非完整交易日 · 参考最近完整交易日 {last_full}',
            last_full,
            f'下一完整交易日 {nxt.isoformat()} 10:00 ET（北京 {_beijing_for(nxt.isoformat(), "10:00")}）',
        )

    def _pack_bars(self, rows: list[tuple]) -> list[list]:
        return [[r[0].strftime('%Y-%m-%d %H:%M'), r[1], r[2], r[3], r[4], r[5]] for r in rows]

    def _live_manual_fill(self, quotes: dict[str, dict], active_day: str, now: datetime) -> dict | None:
        mf = self.manual_fill
        if not mf:
            return None
        sym = mf['symbol']
        q = quotes.get(sym)
        mark = q['price'] if q else mf['entryPrice']
        side, qty, entry = mf['side'], mf['qty'], mf['entryPrice']
        stop_p, target_p = mf['stopPrice'], mf['targetPrice']
        floating = side * qty * (mark - entry)
        ret = side * (mark / entry - 1.0)
        alert = ''
        if side * (mark - stop_p) <= 0:
            alert = '实时价已触及 1.5% 止损线，请立即核对并平仓'
        elif side * (mark - target_p) >= 0:
            alert = '实时价已触及 5.0% 止盈目标，可按计划止盈'
        elif mf['day'] == now.date().isoformat() and now.time() >= time(15, 50):
            alert = '已到 15:50 ET 尾盘退出时点，策略不隔夜，请及时平仓'
        return dict(
            **mf,
            mark=mark,
            floating=floating,
            ret=ret,
            notional=entry * qty,
            weight=(entry * qty) / self.nav if self.nav > 0 else 0.0,
            alert=alert,
            staleDay=mf['day'] != active_day,
        )

    def snapshot(self, symbol: str = '', *, force_refresh: bool = False) -> dict:
        if force_refresh:
            self.refresh(force_history=False)
        with self.lock:
            self._last_access = monotonic()
            now = _now()
            clock_et = _fmt_et(now)
            clock_bj = now.astimezone(SHANGHAI).strftime('%m-%d %H:%M:%S')
            syms = self.cfg.symbols
            limits = _risk_limits(self.cfg.risk)
            dd = max(0.0, 1.0 - self.nav / self.peak) if self.peak > 0 else 0.0
            dd_scale, dd_label, dd_halted = _drawdown_tier(dd, limits)

            base = dict(
                session=self.session,
                version=f'{self.session}.{self.revision}.{clock_et}',
                source=self.source,
                sourceLabel='嘉信只读美股行情' if self.source == 'schwab' else 'CNBC 实时美股行情',
                model=flow.MODEL,
                modelName=flow.NAME,
                clock=clock_et,
                beijing=clock_bj,
                day=now.date().isoformat(),
                loading=self._refreshing and self.bundle is None,
                refreshing=self._refreshing,
                error=self.error,
                autoRefresh=self.auto_refresh,
                account=dict(
                    nav=self.nav,
                    peak=self.peak,
                    dailyOpenNav=self.daily_open_nav,
                    dd=dd,
                    dailyReturn=self.nav / self.daily_open_nav - 1.0 if self.daily_open_nav > 0 else 0.0,
                    drawdownScale=dd_scale,
                    drawdownTierLabel=dd_label,
                    halted=dd_halted,
                    dailyHalt=self.nav <= self.daily_open_nav * (1.0 - limits['daily']),
                    frozen=self.frozen,
                    limits=limits,
                ),
                config={**asdict(self.cfg), 'symbols': list(syms)},
                logs=list(self.logs[-40:]),
            )

            bundle = self.bundle
            if not bundle:
                chosen = symbol if symbol in syms else syms[0]
                return deepcopy(
                    dict(
                        **base,
                        ready=False,
                        phase='loading' if self._refreshing else 'error',
                        phaseLabel='正在拉取实时美股行情与 20 日开盘基准…' if self._refreshing else '实时行情未就绪',
                        activeDay=now.date().isoformat(),
                        countdown='',
                        fetchedAt='',
                        symbol=chosen,
                        optimal=None,
                        books=[
                            dict(symbol=s, name=NAMES[s], price=None, change=None, rv=None, msg='等待行情', spark=[], rules=[])
                            for s in syms
                        ],
                        bars=[],
                        recentDays=[],
                        manualFill=None,
                    )
                )

            phase, phase_label, active_day, countdown = self._market_phase(now, bundle)
            quotes = bundle['quotes']
            history = bundle['history']
            common_prior = bundle['commonPriorDays']

            if 'schwabRefs' in bundle:
                session_bars = bundle['todayBars']
                forming = bundle['formingBars']
                refs = bundle['schwabRefs']
            elif active_day == bundle['today']:
                session_bars = bundle['todayBars']
                forming = bundle['formingBars']
                refs = _build_fusion_refs(syms, history, common_prior)
            else:
                # Reference the most recent completed full trading day using the 20 full days strictly before it.
                idx = common_prior.index(active_day)
                if idx < WARM:
                    raise ValueError(f'历史交易日不足 {WARM + 1} 天，无法回溯最近收盘日基准')
                prior20 = common_prior[idx - WARM : idx]
                refs = _build_fusion_refs(syms, history, prior20)
                session_bars = {s: history[s][active_day] for s in syms}
                forming = {s: None for s in syms}

            min_bars = min((len(session_bars[s]) for s in syms), default=0)
            if phase == 'opening_scan' or min_bars < 6:
                eval_res = evaluate_opening_in_progress(
                    day=active_day,
                    symbols=syms,
                    session_bars=session_bars,
                    forming_bars=forming,
                    quotes=quotes,
                    refs=refs,
                    nav=self.nav,
                    peak=self.peak,
                    cfg=self.cfg,
                )
            else:
                eval_res = evaluate_completed_opening(
                    day=active_day,
                    symbols=syms,
                    session_bars=session_bars,
                    refs=refs,
                    nav=self.nav,
                    peak=self.peak,
                    daily_open_nav=self.daily_open_nav,
                    frozen=self.frozen,
                    cfg=self.cfg,
                )

            optimal = eval_res['optimal']
            # Enrich optimal position with real-time live quote vs limit check!
            if optimal and optimal.get('symbol'):
                opt_sym = optimal['symbol']
                q = quotes.get(opt_sym)
                if q and q.get('price'):
                    live_px = q['price']
                    side = optimal['side']
                    lim = optimal['sizing']['limitPrice']
                    within_limit = side * (live_px - lim) <= 0
                    dist_pct = side * (lim - live_px) / lim  # positive = still inside limit
                    live_sizing = compute_position_sizing(
                        px=live_px,
                        side=side,
                        nav=self.nav,
                        peak=self.peak,
                        cfg=self.cfg,
                        extension_factor=optimal.get('extensionFactor', 1.0),
                        scale_override=optimal.get('probeScale'),
                    )
                    optimal['liveCheck'] = dict(
                        livePrice=live_px,
                        quoteTime=q.get('quoteTime', ''),
                        marketState=q.get('marketState', ''),
                        withinLimit=within_limit,
                        distanceToLimitPct=dist_pct,
                        liveQty=live_sizing['qty'],
                        liveNotional=live_sizing['notional'],
                        liveWeight=live_sizing['weight'],
                        liveStop=live_px * (1.0 - side * flow.STOP),
                        liveTarget=live_px * (1.0 + side * flow.RangeFlow.target_rate),
                    )

            # Build stock cards & sparklines from real bars + live quotes.
            chosen = symbol if symbol in syms else (
                (self.manual_fill['symbol'] if self.manual_fill and self.manual_fill['symbol'] in syms else None)
                or (optimal['symbol'] if optimal and optimal.get('symbol') in syms else None)
                or syms[0]
            )
            books = []
            for s in syms:
                q = quotes.get(s, {})
                diag = eval_res['symbols'][s]
                prev_day = next((d for d in reversed(common_prior) if d < active_day), None)
                prev_bars = history.get(s, {}).get(prev_day, []) if prev_day else []
                cur_bars = list(session_bars.get(s, []))
                if forming.get(s):
                    cur_bars.append(forming[s])
                spark_rows = (prev_bars[-20:] + cur_bars)[-36:]
                books.append(
                    dict(
                        **diag,
                        price=q.get('price') or (cur_bars[-1][4] if cur_bars else None),
                        quoteTime=q.get('quoteTime', ''),
                        marketState=q.get('marketState', ''),
                        change=q.get('changePct'),
                        dayOpen=q.get('open'),
                        dayVolume=q.get('volume'),
                        spark=[r[4] for r in spark_rows],
                    )
                )

            # Chart bars for chosen symbol: prior session tail + active session real 5m bars.
            prev_day = next((d for d in reversed(common_prior) if d < active_day), None)
            prev_rows = history.get(chosen, {}).get(prev_day, []) if prev_day else []
            cur_rows = list(session_bars.get(chosen, []))
            if forming.get(chosen):
                cur_rows.append(forming[chosen])
            chart_rows = (prev_rows + cur_rows)[-156:]

            # Recent completed real trading days recap (only when history is loaded, i.e. live feed).
            recent_days = (
                _evaluate_recent_days(
                    symbols=syms,
                    history=history,
                    common_days=common_prior,
                    nav=self.nav,
                    peak=self.peak,
                    cfg=self.cfg,
                    limit=12,
                )
                if len(common_prior) > WARM
                else []
            )

            # Build chart overlay (signal diamond & limit/stop/target levels) for chosen symbol.
            chart_signals = []
            chart_plan = None
            chart_fills = []
            mf_live = self._live_manual_fill(quotes, active_day, now)
            if optimal and optimal.get('symbol') == chosen and not optimal.get('provisional'):
                s_info = optimal['sizing']
                chart_signals.append(
                    dict(
                        at=f'{active_day} 10:00',
                        symbol=chosen,
                        side=optimal['side'],
                        qty=s_info['qty'],
                        price=s_info['signalPrice'],
                        limit=s_info['limitPrice'],
                        stop=s_info['stopPrice'],
                        target=s_info['targetPrice'],
                        extensionFactor=optimal.get('extensionFactor', 1.0),
                        openingConfirmed=optimal.get('openingConfirmed'),
                        openingBand=optimal.get('openingBand'),
                    )
                )
                sched = optimal.get('scheduledCheck')
                if sched and sched.get('fillable'):
                    chart_plan = dict(
                        symbol=chosen,
                        side=optimal['side'],
                        qty=s_info['qty'],
                        entry=sched['slippedEntry'],
                        stop=sched['stopPrice'],
                        target=sched['targetPrice'],
                        limit=s_info['limitPrice'],
                    )
                    chart_fills.append(
                        dict(
                            at=sched['scheduledAt'],
                            symbol=chosen,
                            action='买入' if optimal['side'] > 0 else '卖空',
                            qty=s_info['qty'],
                            price=sched['slippedEntry'],
                            pnl=None,
                            reason='计划 10:05 入场参考',
                        )
                    )
                    if sched.get('exitAt') and sched.get('exitPrice') is not None:
                        chart_fills.append(
                            dict(
                                at=sched['exitAt'],
                                symbol=chosen,
                                action='卖出' if optimal['side'] > 0 else '回补',
                                qty=s_info['qty'],
                                price=sched['exitPrice'],
                                pnl=sched.get('pnl'),
                                reason=sched.get('exitReason') or '平仓参考',
                            )
                        )
                else:
                    chart_plan = dict(
                        symbol=chosen,
                        side=optimal['side'],
                        qty=s_info['qty'],
                        limit=s_info['limitPrice'],
                        stop=s_info['stopPrice'],
                        target=s_info['targetPrice'],
                    )
            if mf_live and mf_live['symbol'] == chosen:
                chart_plan = dict(
                    symbol=chosen,
                    side=mf_live['side'],
                    qty=mf_live['qty'],
                    entry=mf_live['entryPrice'],
                    stop=mf_live['stopPrice'],
                    target=mf_live['targetPrice'],
                )

            base['sourceLabel'] = bundle['source']
            return deepcopy(
                dict(
                    **base,
                    ready=True,
                    phase=phase,
                    phaseLabel=phase_label,
                    activeDay=active_day,
                    countdown=countdown,
                    fetchedAt=bundle['fetchedAt'],
                    symbol=chosen,
                    optimal=optimal,
                    books=books,
                    bars=self._pack_bars(chart_rows),
                    chartSignals=chart_signals,
                    chartPlan=chart_plan,
                    chartFills=chart_fills,
                    recentDays=recent_days,
                    manualFill=mf_live,
                )
            )
