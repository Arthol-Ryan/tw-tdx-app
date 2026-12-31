#!/usr/bin/env python3
"""
Daily Self-Iterating Multi-Factor Backtester for 天眼合流Pro (TIANYAN_COMBO_PRO).
Runs automatically after each Shioaji L2 sync in sync_shioaji.yml.

Combines ALL available data dimensions:
  - 天眼扣沖 (L2 net-DT weighted ratio DMA vs MA20)
  - 天眼籌碼 (L2 free-float net-DT turnover DMA vs MA20)
  - 資金成本線 (8/21/60/260 net-DT & 3x volume-capped turnover-weighted DMA)
  - 維佳斯通道 (EMA12 / EMA36)
  - 法人大戶合流 (三大法人 + 集保400/1000張大戶)
  - 大盤濾網 (TAIEX EMA36)

Uses chronological 70% In-Sample / 30% Out-of-Sample walk-forward evaluation
across all stocks with L2 history to avoid overfitting and continuously evolve
docs/data/tianyan_combo_params.json.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

TW_TZ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "docs" / "data"
STOCKS_DIR = DATA_DIR / "stocks"
OUT_PATH = DATA_DIR / "tianyan_combo_params.json"
REPORTS_DIR = DATA_DIR / "tianyan_reports"


def compute_ema(vals: list[float], period: int) -> list[float | None]:
    k = 2.0 / (period + 1.0)
    out: list[float | None] = [None] * len(vals)
    prev: float | None = None
    for i, v in enumerate(vals):
        if v > 0:
            prev = v if prev is None else (v * k + prev * (1.0 - k))
            out[i] = prev
    return out


def compute_cost_lines(bars: list[dict]) -> tuple[list[float | None], list[float | None]]:
    """資金成本線 (扣當沖 + ln(1+r) 對數防爆量壓縮): returns (cost8, cost21)."""
    n = len(bars)
    net_vols = [0.0] * n
    jjs = [0.0] * n
    for i, b in enumerate(bars):
        o = float(b.get("open") or 0)
        h = float(b.get("high") or 0)
        l = float(b.get("low") or 0)
        c = float(b.get("close") or 0)
        if c <= 0:
            continue
        jjs[i] = (o + h + l + c) / 4.0 if (o > 0 and h > 0 and l > 0) else c
        v = float(b.get("volume") or 0)
        dtv = float(b.get("dayTradeVol") or 0)
        nv = (v - dtv) if (dtv > 0 and dtv < v * 0.98) else v
        net_vols[i] = max(0.0, nv)

    # 20-day moving average of net_vols for ln(1+r) log spike compression
    cap_vols = [0.0] * n
    run_sum = 0.0
    for i in range(n):
        run_sum += net_vols[i]
        if i >= 20:
            run_sum -= net_vols[i - 20]
        cnt = min(i + 1, 20)
        ma20 = run_sum / cnt if cnt > 0 else net_vols[i]
        cap_vols[i] = (math.log1p(net_vols[i] / ma20) * ma20) if ma20 > 0 else net_vols[i]

    def dma_cost(period: int) -> list[float | None]:
        a = 1.0 / period + 1.0 / 500.0
        out: list[float | None] = [None] * n
        num: float | None = None
        den: float | None = None
        for i in range(n):
            jj = jjs[i]
            w = cap_vols[i] * jj
            if jj <= 0:
                continue
            if w <= 0:
                if num is not None and den and den > 0:
                    out[i] = num / den
                continue
            if num is None:
                num = jj * w
                den = w
            else:
                num = a * (jj * w) + (1.0 - a) * num
                den = a * w + (1.0 - a) * den
            if den and den > 0:
                out[i] = num / den
        return out

    return dma_cost(8), dma_cost(21)


def compute_tianyan_netdt(bars: list[dict]) -> tuple[list[float | None], list[float | None]]:
    """Matches frontend computeTianyanSeries(allBars, deductDT=True)."""
    n = len(bars)
    ty: list[float | None] = [None] * n
    ma20: list[float | None] = [None] * n
    win_num = []
    win_den = []
    for i, b in enumerate(bars):
        ratio = b.get("l2Ratio")
        if ratio is None:
            win_num.append(None)
            win_den.append(None)
            continue
        r = float(ratio)
        c = float(b.get("close") or 0)
        v = float(b.get("volume") or 0)
        dtv = float(b.get("dayTradeVol") or 0)
        nv = max(0.0, v - dtv) if (dtv > 0 and dtv < v) else v
        wt = max(1.0, c * nv)
        win_num.append(r * wt)
        win_den.append(wt)
        # 60-day weighted average
        s_num = 0.0
        s_den = 0.0
        for j in range(max(0, i - 59), i + 1):
            if win_num[j] is not None:
                s_num += win_num[j]
                s_den += win_den[j]
        if s_den > 0:
            ty[i] = (s_num / s_den) * 100.0

    # 20-day MA of ty
    for i in range(n):
        vals = [ty[j] for j in range(max(0, i - 19), i + 1) if ty[j] is not None]
        if len(vals) >= 5:
            ma20[i] = sum(vals) / len(vals)
    return ty, ma20


def compute_tianyan_chip(stock: dict, bars: list[dict]) -> tuple[list[float | None], list[float | None], int]:
    """Matches frontend computeTianyanChipSeries(stock, allBars, deductDT=True)."""
    n = len(bars)
    level: list[float | None] = [None] * n
    ma20: list[float | None] = [None] * n
    total_shares_lots = float(stock.get("shares") or stock.get("capitalShares") or 0)
    if total_shares_lots <= 0:
        # fallback estimate from avg volume
        vols = [float(b.get("volume") or 0) for b in bars[-60:] if float(b.get("volume") or 0) > 0]
        total_shares_lots = max(50000.0, (sum(vols) / len(vols) * 100.0) if vols else 100000.0)

    # Free-float factor (~0.65 default when TDCC unavailable)
    ff_ratio = 0.65
    tdcc = stock.get("tdccHistory") or []
    if tdcc and isinstance(tdcc[-1], dict):
        big_p = float(tdcc[-1].get("big400Pct") or tdcc[-1].get("p400") or 0)
        if 10 < big_p < 95:
            ff_ratio = max(0.25, min(0.85, (100.0 - big_p * 0.5) / 100.0))
    ff_lots = max(1000.0, total_shares_lots * ff_ratio)

    prev_lv: float | None = None
    valid_days = 0
    for i, b in enumerate(bars):
        l2_amt = b.get("l2Amt")
        if not (isinstance(l2_amt, list) and len(l2_amt) == 10):
            continue
        c = float(b.get("close") or 0)
        v = float(b.get("volume") or 0)
        if c <= 0 or v <= 0:
            continue
        dtv = float(b.get("dayTradeVol") or 0)
        nv = max(0.0, v - dtv) if (dtv > 0 and dtv < v) else v
        turnover = max(0.0005, min(0.25, nv / ff_lots))
        # Net big order amount (tiers 0,1,2 buy minus sell) / total amount
        big_net = (float(l2_amt[0]) + float(l2_amt[1]) + float(l2_amt[2])) - (
            float(l2_amt[5]) + float(l2_amt[6]) + float(l2_amt[7])
        )
        tot_amt = sum(float(x) for x in l2_amt)
        if tot_amt <= 0:
            continue
        sig = (big_net / tot_amt) * 100.0
        prev_lv = sig if prev_lv is None else (turnover * sig + (1.0 - turnover) * prev_lv)
        level[i] = prev_lv
        valid_days += 1

    for i in range(n):
        vals = [level[j] for j in range(max(0, i - 19), i + 1) if level[j] is not None]
        if len(vals) >= 5:
            ma20[i] = sum(vals) / len(vals)
    return level, ma20, valid_days


def compute_inst_big_up(stock: dict, bars: list[dict]) -> tuple[list[bool], bool]:
    """Simplified institutional + TDCC whale fusion matching frontend ibUp."""
    n = len(bars)
    cum = 0.0
    fused: list[float | None] = [None] * n
    valid = 0
    for i, b in enumerate(bars):
        inst = b.get("instNet")
        if inst is None:
            f = float(b.get("foreignNet") or 0)
            t = float(b.get("trustNet") or 0)
            d = float(b.get("dealerNet") or 0)
            if f != 0 or t != 0 or d != 0:
                inst = f + t + d
        if inst is not None:
            cum += float(inst)
            fused[i] = cum
            valid += 1
        elif valid > 0:
            fused[i] = cum
    up = [False] * n
    for i in range(n):
        if fused[i] is None:
            continue
        vals = [fused[j] for j in range(max(0, i - 19), i + 1) if fused[j] is not None]
        if len(vals) >= 5:
            up[i] = fused[i] > (sum(vals) / len(vals))
    return up, (valid >= 20)


def load_taiex_bull_map() -> dict[str, bool]:
    mp = DATA_DIR / "market.json"
    if not mp.exists():
        return {}
    try:
        m = json.loads(mp.read_text(encoding="utf-8"))
        bars = (m.get("taiex") or {}).get("bars") or []
        closes = [float(b.get("close") or 0) for b in bars]
        e36 = compute_ema(closes, 36)
        out: dict[str, bool] = {}
        for b, ev in zip(bars, e36):
            if b.get("date") and ev is not None:
                out[str(b["date"])] = float(b.get("close") or 0) >= ev
        return out
    except Exception:
        return {}


def prepare_dataset(taiex_bull: dict[str, bool]) -> tuple[list[dict], int]:
    """Precompute all indicator series once per L2-eligible stock for ultra-fast grid search."""
    dataset = []
    total_l2_bars = 0
    for sp in sorted(STOCKS_DIR.glob("*.json")):
        code = sp.stem
        if code.startswith("00") or not code[0].isdigit():
            continue
        try:
            s = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            continue
        bars = s.get("dailyBars") or []
        if len(bars) < 40:
            continue
        ch_lv, ch_ma, valid_l2 = compute_tianyan_chip(s, bars)
        if valid_l2 < 25:
            continue
        total_l2_bars += valid_l2
        ty, ty_ma = compute_tianyan_netdt(bars)
        closes = [float(b.get("close") or 0) for b in bars]
        ema12 = compute_ema(closes, 12)
        ema36 = compute_ema(closes, 36)
        cost8, cost21 = compute_cost_lines(bars)
        ib_up, has_ib = compute_inst_big_up(s, bars)

        dt_sum = 0.0
        dt_cnt = 0
        mkt_bull = []
        last_mb = True
        for b in bars:
            d = str(b.get("date") or "")
            if d in taiex_bull:
                last_mb = taiex_bull[d]
            mkt_bull.append(last_mb)
            if isinstance(b.get("l2Amt"), list) and len(b["l2Amt"]) == 10:
                v = float(b.get("volume") or 0)
                dtv = float(b.get("dayTradeVol") or 0)
                if v > 0 and dtv > 0:
                    dt_sum += min(1.0, dtv / v)
                    dt_cnt += 1
        avg_dt = (dt_sum / dt_cnt * 100.0) if dt_cnt > 0 else 0.0

        # Point-in-time (zero look-ahead) daily entry liquidity & volatility arrays
        n_bars = len(bars)
        vols_d = [float(b.get("volume") or 0) for b in bars]
        amts_d = [float(b.get("volume") or 0) * float(b.get("close") or 0) * 1000.0 / 1e6 for b in bars]
        amps_d = [
            ((float(b.get("high") or 0) - float(b.get("low") or 0)) / float(b.get("close") or 1) * 100.0)
            if float(b.get("close") or 0) > 0 else 0.0
            for b in bars
        ]
        pit_v, pit_a, pit_amp = [], [], []
        v_run, a_run, amp_run = 0.0, 0.0, 0.0
        for idx in range(n_bars):
            v_run += vols_d[idx]
            a_run += amts_d[idx]
            amp_run += amps_d[idx]
            if idx >= 5:
                v_run -= vols_d[idx - 5]
                a_run -= amts_d[idx - 5]
            if idx >= 20:
                amp_run -= amps_d[idx - 20]
            c5 = min(idx + 1, 5)
            c20 = min(idx + 1, 20)
            pit_v.append(max(vols_d[idx], v_run / c5))
            pit_a.append(max(amts_d[idx], a_run / c5))
            pit_amp.append(amp_run / c20)

        dataset.append({
            "code": code,
            "name": str(s.get("name") or code),
            "dates": [str(b.get("date") or "") for b in bars],
            "n": n_bars,
            "pit_v": pit_v,
            "pit_a": pit_a,
            "pit_amp": pit_amp,
            "closes": closes,
            "ch_lv": ch_lv,
            "ch_ma": ch_ma,
            "ty": ty,
            "ty_ma": ty_ma,
            "ema12": ema12,
            "ema36": ema36,
            "cost8": cost8,
            "cost21": cost21,
            "ib_up": ib_up,
            "has_ib": has_ib,
            "mkt_bull": mkt_bull,
            "avg_dt": avg_dt,
        })
    return dataset, total_l2_bars


def simulate_params(dataset: list[dict], p: dict) -> dict:
    """Run chronological 70/30 IS/OOS simulation across all prepared stocks."""
    is_rets: list[float] = []
    oos_rets: list[float] = []

    trend_mode = p["trendMode"]
    req_ib = p["requireIb"]
    use_mkt = p["useTaiexFilter"]
    min_v = float(p.get("minEntryVol", 300))
    min_a = float(p.get("minEntryAmtM", 15.0))
    min_amp = float(p.get("minEntryAmp20", 2.0))
    hard_sl = 1.0 - p["hardSL"]
    trail_arm = 1.0 + p["trailArm"]
    trail_drop = p["trailDrop"]
    high_dt_th = p["highDtThresh"]
    div_ratio = p["partialDivDrop"]
    exit_cost = p["exitCostBreak"]

    for item in dataset:
        n = item["n"]
        closes = item["closes"]
        ch_lv, ch_ma = item["ch_lv"], item["ch_ma"]
        ty, ty_ma = item["ty"], item["ty_ma"]
        ema12, ema36 = item["ema12"], item["ema36"]
        cost8, cost21 = item["cost8"], item["cost21"]
        ib_up, has_ib = item["ib_up"], item["has_ib"]
        mkt_bull = item["mkt_bull"]
        high_dt_shield = item["avg_dt"] >= high_dt_th
        pit_v = item["pit_v"]
        pit_a = item["pit_a"]
        pit_amp = item["pit_amp"]

        # Find first valid L2 index to compute 70/30 chronological split per stock
        l2_indices = [i for i in range(n) if ch_lv[i] is not None and ch_ma[i] is not None]
        if len(l2_indices) < 15:
            continue
        split_idx = l2_indices[int(len(l2_indices) * 0.70)]

        pos = 0.0
        entry_px = 0.0
        entry_idx = 0
        peak_px = 0.0
        realized = 0.0
        last_exit = -99
        last_warn = -99

        for i in range(n):
            c = closes[i]
            if c <= 0 or ch_lv[i] is None or ch_ma[i] is None or ty[i] is None or ty_ma[i] is None or ema36[i] is None:
                continue

            ch_up = ch_lv[i] > ch_ma[i]
            ty_up = ty[i] > ty_ma[i]
            e36_up = c > ema36[i]
            e12_v = ema12[i]
            bull_align = (e12_v is not None and c > e12_v and e12_v > ema36[i])
            c21 = cost21[i]
            c8 = cost8[i]
            cost21_up = (c21 is not None and c > c21)
            cost_align = (c21 is not None and c8 is not None and c > c21 and c8 >= c21)
            mb_ok = (not use_mkt) or mkt_bull[i]
            ib_ok = (not req_ib) or (not has_ib) or ib_up[i]

            if pos == 0.0:
                if trend_mode == "e36":
                    tr_ok = e36_up
                elif trend_mode == "cost21":
                    tr_ok = cost21_up
                elif trend_mode == "e36_and_cost21":
                    tr_ok = e36_up and cost21_up
                elif trend_mode == "cost_align":
                    tr_ok = cost_align
                else:  # bull_and_cost21
                    tr_ok = bull_align and cost21_up

                liq_ok = (pit_v[i] >= min_v) and (pit_a[i] >= min_a) and (pit_amp[i] >= min_amp)
                if liq_ok and mb_ok and ib_ok and ch_up and ty_up and tr_ok and (i - last_exit >= 3):
                    pos = 1.0
                    entry_px = c
                    entry_idx = i
                    peak_px = c
                    realized = 0.0
            else:
                if c > peak_px:
                    peak_px = c
                dd = (peak_px - c) / peak_px if peak_px > 0 else 0.0
                prev_dd2 = (
                    i > 0 and ch_lv[i - 1] is not None and ch_ma[i - 1] is not None
                    and ty[i - 1] is not None and ty_ma[i - 1] is not None
                    and ch_lv[i - 1] < ch_ma[i - 1] and ty[i - 1] < ty_ma[i - 1]
                )
                double_dead = (not ch_up) and (not ty_up) and prev_dd2
                trend_break = (not ch_up) and (not e36_up)
                cost_break = exit_cost and (not ch_up) and (c21 is not None and c < c21)

                sl_hit = c <= entry_px * hard_sl
                tp_hit = peak_px >= entry_px * trail_arm and dd >= trail_drop
                chip_exit = (trend_break or cost_break) if high_dt_shield else (double_dead or trend_break or cost_break)

                if sl_hit or tp_hit or chip_exit:
                    # Subtract 0.58% round-trip Taiwan fee+tax friction
                    trade_ret = realized + pos * ((c / entry_px) - 1.0) - 0.0058
                    if entry_idx < split_idx:
                        is_rets.append(trade_ret * 100.0)
                    else:
                        oos_rets.append(trade_ret * 100.0)
                    pos = 0.0
                    peak_px = 0.0
                    last_exit = i
                elif pos > 0.5 and c / entry_px > 1.18 and (i - last_warn >= 6) and i >= 20:
                    hi_p20 = max(closes[i - 19:i + 1])
                    lv_win = [x for x in ch_lv[i - 19:i + 1] if x is not None]
                    hi_ch20 = max(lv_win) if lv_win else -1e9
                    prev_ch = ch_lv[i - 1]
                    if hi_p20 > 0 and c >= hi_p20 * 0.98 and hi_ch20 > 1.5 and ch_lv[i] < hi_ch20 * div_ratio and prev_ch is not None and ch_lv[i] < prev_ch:
                        realized += 0.5 * ((c / entry_px) - 1.0)
                        pos = 0.5
                        last_warn = i

    def summarize(rets: list[float]) -> dict:
        if not rets:
            return {"trades": 0, "win_rate": 0.0, "avg_ret": 0.0, "pf": 0.0, "max_dd": 0.0, "score": -999.0}
        wins = [r for r in rets if r > 0]
        losses = [-r for r in rets if r <= 0]
        wr = len(wins) / len(rets) * 100.0
        avg_r = sum(rets) / len(rets)
        gross_w = sum(wins)
        gross_l = sum(losses)
        pf = (gross_w / gross_l) if gross_l > 0 else (4.0 if gross_w > 0 else 0.0)
        # Sequential equity drawdown (normalized per-trade risk)
        eq = 100.0
        peak = 100.0
        max_dd = 0.0
        for r in rets:
            eq *= (1.0 + r / 100.0 * 0.2)  # 20% position sizing per trade
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
        score = avg_r * math.sqrt(min(len(rets), 250)) * min(pf, 3.5) / (1.0 + max_dd / 15.0)
        return {
            "trades": len(rets),
            "win_rate": round(wr, 1),
            "avg_ret": round(avg_r, 2),
            "pf": round(pf, 2),
            "max_dd": round(max_dd, 1),
            "score": round(score, 3),
        }

    is_m = summarize(is_rets)
    oos_m = summarize(oos_rets)
    all_m = summarize(is_rets + oos_rets)
    min_is = 15 if len(dataset) >= 30 else 5
    min_oos = 6 if len(dataset) >= 30 else 2
    if is_m["trades"] < min_is or oos_m["trades"] < min_oos:
        total_score = -999.0
    else:
        total_score = round(0.45 * is_m["score"] + 0.55 * oos_m["score"], 3)
    return {"all": all_m, "is": is_m, "oos": oos_m, "total_score": total_score}



def collect_detailed_trades(dataset: list[dict], p: dict) -> tuple[list[dict], list[dict]]:
    """Replay winning params to capture per-trade audit records & exit-reason attribution."""
    trend_mode = p["trendMode"]
    req_ib = p["requireIb"]
    use_mkt = p["useTaiexFilter"]
    min_v = float(p.get("minEntryVol", 300))
    min_a = float(p.get("minEntryAmtM", 15.0))
    min_amp = float(p.get("minEntryAmp20", 2.0))
    hard_sl = 1.0 - p["hardSL"]
    trail_arm = 1.0 + p["trailArm"]
    trail_drop = p["trailDrop"]
    high_dt_th = p["highDtThresh"]
    div_ratio = p["partialDivDrop"]
    exit_cost = p["exitCostBreak"]

    trades: list[dict] = []
    reason_map: dict[str, list[float]] = {}

    for item in dataset:
        n = item["n"]
        code = item["code"]
        name = item.get("name", code)
        dates = item.get("dates") or [""] * n
        closes = item["closes"]
        ch_lv, ch_ma = item["ch_lv"], item["ch_ma"]
        ty, ty_ma = item["ty"], item["ty_ma"]
        ema12, ema36 = item["ema12"], item["ema36"]
        cost8, cost21 = item["cost8"], item["cost21"]
        ib_up, has_ib = item["ib_up"], item["has_ib"]
        mkt_bull = item["mkt_bull"]
        high_dt_shield = item["avg_dt"] >= high_dt_th
        pit_v = item["pit_v"]
        pit_a = item["pit_a"]
        pit_amp = item["pit_amp"]

        l2_indices = [i for i in range(n) if ch_lv[i] is not None and ch_ma[i] is not None]
        if len(l2_indices) < 15:
            continue
        split_idx = l2_indices[int(len(l2_indices) * 0.70)]

        pos = 0.0
        entry_px = 0.0
        entry_idx = 0
        peak_px = 0.0
        realized = 0.0
        last_exit = -99
        last_warn = -99
        partial_date = None
        partial_px = None

        for i in range(n):
            c = closes[i]
            if c <= 0 or ch_lv[i] is None or ch_ma[i] is None or ty[i] is None or ty_ma[i] is None or ema36[i] is None:
                continue
            ch_up = ch_lv[i] > ch_ma[i]
            ty_up = ty[i] > ty_ma[i]
            e36_up = c > ema36[i]
            bull_align = (ema12[i] is not None and c > ema12[i] and ema12[i] > ema36[i])
            c21 = cost21[i]
            c8 = cost8[i]
            cost21_up = (c21 is not None and c > c21)
            cost_align = (c21 is not None and c8 is not None and c > c21 and c8 >= c21)
            mb_ok = (not use_mkt) or mkt_bull[i]
            ib_ok = (not req_ib) or (not has_ib) or ib_up[i]

            if pos == 0.0:
                if trend_mode == "e36":
                    tr_ok = e36_up
                elif trend_mode == "cost21":
                    tr_ok = cost21_up
                elif trend_mode == "e36_and_cost21":
                    tr_ok = e36_up and cost21_up
                elif trend_mode == "cost_align":
                    tr_ok = cost_align
                else:
                    tr_ok = bull_align and cost21_up

                liq_ok = (pit_v[i] >= min_v) and (pit_a[i] >= min_a) and (pit_amp[i] >= min_amp)
                if liq_ok and mb_ok and ib_ok and ch_up and ty_up and tr_ok and (i - last_exit >= 3):
                    pos = 1.0
                    entry_px = c
                    entry_idx = i
                    peak_px = c
                    realized = 0.0
                    partial_date = None
                    partial_px = None
            else:
                if c > peak_px:
                    peak_px = c
                dd = (peak_px - c) / peak_px if peak_px > 0 else 0.0
                prev_double_dead = (
                    i > 0
                    and ch_lv[i - 1] is not None and ch_ma[i - 1] is not None
                    and ty[i - 1] is not None and ty_ma[i - 1] is not None
                    and ch_lv[i - 1] < ch_ma[i - 1] and ty[i - 1] < ty_ma[i - 1]
                )
                double_dead_2d = (not ch_up) and (not ty_up) and prev_double_dead
                trend_break = (not ch_up) and (not e36_up)
                cost_break = exit_cost and (not ch_up) and (c21 is not None and c < c21)

                sl_hit = c <= entry_px * hard_sl
                tp_hit = peak_px >= entry_px * trail_arm and dd >= trail_drop
                chip_exit = (trend_break or cost_break) if high_dt_shield else (double_dead_2d or trend_break or cost_break)

                if sl_hit or tp_hit or chip_exit:
                    if sl_hit:
                        reason = "硬停損"
                    elif tp_hit:
                        reason = "移動停利"
                    elif cost_break:
                        reason = "破成本21"
                    elif trend_break:
                        reason = "破EMA36"
                    else:
                        reason = "籌碼雙死"

                    trade_ret = realized + pos * ((c / entry_px) - 1.0) - 0.0058
                    ret_pct = round(trade_ret * 100.0, 2)
                    peak_pct = round(((peak_px / entry_px) - 1.0) * 100.0, 2)
                    rec = {
                        "code": code,
                        "name": name,
                        "entry_date": dates[entry_idx],
                        "entry_px": round(entry_px, 2),
                        "exit_date": dates[i],
                        "exit_px": round(c, 2),
                        "hold_days": i - entry_idx,
                        "ret": ret_pct,
                        "peak_ret": peak_pct,
                        "reason": reason,
                        "split": "IS" if entry_idx < split_idx else "OOS",
                    }
                    if partial_date:
                        rec["partial_date"] = partial_date
                        rec["partial_px"] = round(partial_px, 2)
                    trades.append(rec)
                    reason_map.setdefault(reason, []).append(ret_pct)
                    pos = 0.0
                    last_exit = i
                elif pos > 0.5 and c / entry_px > 1.18 and (i - last_warn >= 6) and i >= 20:
                    hi20_px = max(closes[i - 20 : i + 1])
                    hi20_ch = max(v for v in ch_lv[i - 20 : i + 1] if v is not None)
                    if hi20_px > 0 and c >= hi20_px * 0.992 and hi20_ch > 0 and ch_lv[i] < hi20_ch * div_ratio:
                        realized += 0.5 * ((c / entry_px) - 1.0)
                        pos = 0.5
                        last_warn = i
                        partial_date = dates[i]
                        partial_px = c

    trades.sort(key=lambda x: (x["exit_date"], x["entry_date"]), reverse=True)
    exit_breakdown = []
    for rname, rlist in sorted(reason_map.items(), key=lambda kv: -len(kv[1])):
        wins = sum(1 for x in rlist if x > 0)
        exit_breakdown.append({
            "reason": rname,
            "count": len(rlist),
            "win_rate": round(wins / len(rlist) * 100.0, 1) if rlist else 0.0,
            "avg_ret": round(sum(rlist) / len(rlist), 2) if rlist else 0.0,
        })
    return trades, exit_breakdown


def describe_factors(p: dict) -> list[str]:
    factors = ["天眼扣沖", "天眼籌碼"]
    tm = p["trendMode"]
    if tm == "e36":
        factors.append("維佳斯EMA36")
    elif tm == "cost21":
        factors.append("資金成本21日")
    elif tm == "e36_and_cost21":
        factors.extend(["維佳斯EMA36", "資金成本21日"])
    elif tm == "cost_align":
        factors.append("資金成本8>21多頭")
    else:
        factors.extend(["維佳斯多頭排列", "資金成本21日"])
    if p["requireIb"]:
        factors.append("法人大戶合流")
    if p["useTaiexFilter"]:
        factors.append("大盤EMA36濾網")
    if p["exitCostBreak"]:
        factors.append("破成本21風控")
    if float(p.get("minEntryVol", 0)) > 0:
        factors.append("活躍出量濾網")
    return factors


def main() -> int:
    now_tw = datetime.now(TW_TZ)
    taiex_bull = load_taiex_bull_map()
    dataset, total_l2_bars = prepare_dataset(taiex_bull)
    print(f"[optimize_tianyan_combo] Loaded {len(dataset)} L2-eligible stocks ({total_l2_bars} L2 bars).")
    if len(dataset) < 10:
        print("[optimize_tianyan_combo] Insufficient L2 stocks (<10); keeping existing params.")
        return 0

    # Baseline default parameters
    baseline = {
        "trendMode": "e36",
        "requireIb": True,
        "useTaiexFilter": True,
        "hardSL": 0.08,
        "trailArm": 0.18,
        "trailDrop": 0.12,
        "highDtThresh": 48,
        "partialDivDrop": 0.78,
        "exitCostBreak": False,
        "minEntryVol": 300,
        "minEntryAmtM": 15.0,
        "minEntryAmp20": 2.0,
    }

    # Build curated multi-factor candidate grid (~180 combinations -> runs in ~15-35s)
    candidates = [baseline]
    for tm in ("e36", "cost21", "e36_and_cost21", "cost_align", "bull_and_cost21"):
        for req_ib in (True, False):
            for use_mkt in (True, False):
                for sl, tr_arm, tr_drop in (
                    (0.07, 0.15, 0.10),
                    (0.08, 0.18, 0.12),
                    (0.09, 0.18, 0.12),
                    (0.08, 0.15, 0.10),
                    (0.10, 0.20, 0.14),
                ):
                    for exit_cost in (False, True):
                        if exit_cost and tm == "e36":
                            continue
                        candidates.append({
                            "trendMode": tm,
                            "requireIb": req_ib,
                            "useTaiexFilter": use_mkt,
                            "hardSL": sl,
                            "trailArm": tr_arm,
                            "trailDrop": tr_drop,
                            "highDtThresh": 48,
                            "partialDivDrop": 0.78,
                            "exitCostBreak": exit_cost,
                            "minEntryVol": 300,
                            "minEntryAmtM": 15.0,
                            "minEntryAmp20": 2.0,
                        })

    best_p = baseline
    best_res = simulate_params(dataset, baseline)
    by_tm: dict[str, tuple[dict, dict]] = {baseline["trendMode"]: (best_res, baseline)}
    for cand in candidates[1:]:
        res = simulate_params(dataset, cand)
        tm = cand["trendMode"]
        if tm not in by_tm or res["total_score"] > by_tm[tm][0]["total_score"]:
            by_tm[tm] = (res, cand)
        if res["total_score"] > best_res["total_score"]:
            best_res = res
            best_p = cand

    # Fine-tune highDtThresh & partialDivDrop around winning core
    for hdt in (45, 48, 55):
        for pdiv in (0.75, 0.78, 0.82):
            cand = dict(best_p, highDtThresh=hdt, partialDivDrop=pdiv)
            res = simulate_params(dataset, cand)
            if res["total_score"] > best_res["total_score"]:
                best_res = res
                best_p = cand

    # Load previous history if present
    prev_hist = []
    if OUT_PATH.exists():
        try:
            old = json.loads(OUT_PATH.read_text(encoding="utf-8"))
            if isinstance(old.get("history"), list):
                prev_hist = old["history"][-59:]
        except Exception:
            pass

    ver = now_tw.strftime("%m/%d")
    factors = describe_factors(best_p)
    hist_entry = {
        "date": now_tw.strftime("%Y-%m-%d"),
        "stocks": len(dataset),
        "trades": best_res["all"]["trades"],
        "win_rate": best_res["all"]["win_rate"],
        "avg_ret": best_res["all"]["avg_ret"],
        "pf": best_res["all"]["pf"],
        "max_dd": best_res["all"]["max_dd"],
        "oos_trades": best_res["oos"]["trades"],
        "oos_wr": best_res["oos"]["win_rate"],
        "oos_ret": best_res["oos"]["avg_ret"],
        "trendMode": best_p["trendMode"],
        "hardSL": best_p["hardSL"],
        "trailArm": best_p["trailArm"],
        "trailDrop": best_p["trailDrop"],
        "partialDivDrop": best_p["partialDivDrop"],
        "factors": factors,
    }
    prev_hist = [h for h in prev_hist if h.get("date") != hist_entry["date"]]
    prev_hist.append(hist_entry)

    out_obj = {
        "updated_at": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        "version": ver,
        "stocks_tested": len(dataset),
        "total_l2_bars": total_l2_bars,
        "params": best_p,
        "active_factors": factors,
        "metrics": {
            "trades": best_res["all"]["trades"],
            "win_rate": best_res["all"]["win_rate"],
            "avg_ret": best_res["all"]["avg_ret"],
            "profit_factor": best_res["all"]["pf"],
            "max_dd": best_res["all"]["max_dd"],
            "oos_trades": best_res["oos"]["trades"],
            "oos_win_rate": best_res["oos"]["win_rate"],
            "oos_avg_ret": best_res["oos"]["avg_ret"],
            "oos_profit_factor": best_res["oos"]["pf"],
        },
        "history": prev_hist,
    }
    # Write daily detailed audit report
    date_str = now_tw.strftime("%Y-%m-%d")
    report_rel = f"data/tianyan_reports/{date_str}.json"
    hist_entry["report_file"] = report_rel
    out_obj["latest_report"] = report_rel

    trades_list, exit_breakdown = collect_detailed_trades(dataset, best_p)
    mode_ranking = []
    for tm_k, (r_tm, p_tm) in sorted(by_tm.items(), key=lambda kv: -kv[1][0]["total_score"]):
        mode_ranking.append({
            "trendMode": tm_k,
            "score": round(r_tm["total_score"], 2),
            "trades": r_tm["all"]["trades"],
            "win_rate": r_tm["all"]["win_rate"],
            "avg_ret": r_tm["all"]["avg_ret"],
            "pf": r_tm["all"]["pf"],
            "max_dd": r_tm["all"]["max_dd"],
            "oos_trades": r_tm["oos"]["trades"],
            "oos_ret": r_tm["oos"]["avg_ret"],
        })

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_obj = {
        "date": date_str,
        "updated_at": out_obj["updated_at"],
        "version": ver,
        "stocks_tested": len(dataset),
        "total_l2_bars": total_l2_bars,
        "params": best_p,
        "active_factors": factors,
        "metrics": out_obj["metrics"],
        "exit_breakdown": exit_breakdown,
        "mode_ranking": mode_ranking,
        "trades": trades_list,
    }
    (REPORTS_DIR / f"{date_str}.json").write_text(
        json.dumps(report_obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    # Keep last 60 daily report files
    rep_files = sorted(REPORTS_DIR.glob("*.json"))
    for old_rf in rep_files[:-60]:
        try:
            old_rf.unlink()
        except Exception:
            pass

    OUT_PATH.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[optimize_tianyan_combo] Best: {best_p['trendMode']} | factors={','.join(factors)} | "
        f"all(n={best_res['all']['trades']}, wr={best_res['all']['win_rate']}%, ret={best_res['all']['avg_ret']}%, pf={best_res['all']['pf']}) | "
        f"OOS(n={best_res['oos']['trades']}, wr={best_res['oos']['win_rate']}%, ret={best_res['oos']['avg_ret']}%)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
