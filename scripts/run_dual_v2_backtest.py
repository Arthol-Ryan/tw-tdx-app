#!/usr/bin/env python3
"""
雙引擎 V2（50% HYB33_6 高勝率倉 ＋ 50% BIG_RIDE 大波段倉）每日盤後自動回測與實戰報告產生器。
獨立於 scripts/optimize_tianyan_combo.py，不改動既有天眼迭代邏輯與輸出。
輸出：docs/data/dual_v2_report.json
"""
import importlib.util
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "docs" / "data"
STOCKS_DIR = DATA_DIR / "stocks"
OUT_FILE = DATA_DIR / "dual_v2_report.json"

A1 = 1.0 / 8.0 + 1.0 / 500.0
A2 = 1.0 / 21.0 + 1.0 / 500.0
A3 = 1.0 / 60.0 + 1.0 / 500.0
COST_RT = 0.0058


def dma_ratio(jj, w, a):
    n = len(jj)
    out = np.empty(n, dtype=np.float64)
    num, den = jj[0] * w[0], w[0]
    out[0] = jj[0]
    om = 1.0 - a
    for i in range(1, n):
        wi = w[i]
        num = a * jj[i] * wi + om * num
        den = a * wi + om * den
        out[i] = num / den if den > 1e-12 else jj[i]
    return out


def summarize(arr):
    if not arr:
        return {"count": 0, "win_rate": 0.0, "avg_ret": 0.0, "pf": 0.0}
    a = np.array(arr, dtype=np.float64)
    wr = float(np.mean(a > 0) * 100.0)
    avg = float(np.mean(a) * 100.0)
    g = float(np.sum(a[a > 0]))
    ls = float(abs(np.sum(a[a <= 0])))
    pf = g / max(ls, 1e-9)
    return {
        "count": int(len(a)),
        "win_rate": round(wr, 1),
        "avg_ret": round(avg, 2),
        "pf": round(min(pf, 99.9), 2),
    }


def sim_trades(code, name, dates, c, c8, c21, sig, rs20_arr, br_arr, start_i, split_i, exit_cfg, sleeve_tag):
    n = len(c)
    trades = []
    pos = 0.0
    ep = 0.0
    ei = 0
    pk = 0.0
    realized = 0.0
    be_armed = False
    t1_done = False
    t1_date = None
    last_ex = -99

    sl_pct = exit_cfg.get("sl", 0.10)
    lock1_trig = exit_cfg.get("lock1_trig", None)
    lock1_frac = exit_cfg.get("lock1_frac", 0.0)
    lock1_be = exit_cfg.get("lock1_be", 0.008)
    be_trig = exit_cfg.get("be_trig", None)
    be_lvl = exit_cfg.get("be_lvl", 0.02)
    c8_trig = exit_cfg.get("c8_trig", 0.25)
    trail_trig = exit_cfg.get("trail_trig", 0.20)
    trail_dd = exit_cfg.get("trail_dd", 0.11)
    brk_mode = exit_cfg.get("brk_mode", "c21_2d")
    cooldown = exit_cfg.get("cooldown", 5)

    for i in range(start_i, n):
        ci = c[i]
        if pos == 0.0:
            if i < n - 1 and sig[i] and (i - last_ex >= cooldown):
                pos = 1.0
                ep = ci
                ei = i
                pk = ci
                realized = 0.0
                be_armed = False
                t1_done = False
                t1_date = None
        else:
            if ci > pk:
                pk = ci
            ret_now = ci / ep - 1.0
            pk_gain = pk / ep - 1.0
            dd_pk = (pk - ci) / pk if pk > 0 else 0.0

            if lock1_trig is not None and (not t1_done) and ret_now >= lock1_trig:
                take = min(pos, lock1_frac)
                realized += take * ret_now
                pos -= take
                t1_done = True
                t1_date = dates[i]
                if lock1_be is not None:
                    be_armed = True

            if be_trig is not None and pk_gain >= be_trig:
                be_armed = True

            if be_armed:
                stop_px = ep * (1.0 + (lock1_be if (t1_done and lock1_be is not None) else be_lvl))
            else:
                stop_px = ep * (1.0 - sl_pct) if sl_pct is not None else 0.0

            reason = None
            is_open = False
            if ci <= stop_px:
                reason = "保本止盈" if be_armed else f"硬停損-{int(sl_pct*100)}%"
            elif c8_trig is not None and pk_gain >= c8_trig and ci < c8[i]:
                reason = "主升破成本8"
            elif trail_trig is not None and pk_gain >= trail_trig and dd_pk >= trail_dd:
                reason = "移動停利"
            elif brk_mode == "c21_2d" and (ci < c21[i]) and (c[i - 1] < c21[i - 1]):
                reason = "連2日破成本21"
            elif brk_mode == "c21_3d" and (ci < c21[i]) and (c[i - 1] < c21[i - 1]) and (c[i - 2] < c21[i - 2]):
                reason = "連3日破成本21"
            elif i == n - 1:
                reason = "持有中(市價結算)"
                is_open = True

            if reason is not None:
                tot = realized + pos * ret_now - COST_RT
                if t1_done and not is_open:
                    reason = "鎖1/3+" + reason
                rs_val = round(float(rs20_arr[ei]), 1)
                trades.append({
                    "id": f"{sleeve_tag}_{code}_{dates[ei]}",
                    "sleeve": sleeve_tag,
                    "code": code,
                    "name": name,
                    "entry_date": dates[ei],
                    "exit_date": dates[i],
                    "ep": round(float(ep), 2),
                    "xp": round(float(ci), 2),
                    "stop_px": round(float(stop_px), 2),
                    "ret": round(float(tot * 100.0), 2),
                    "ret_dec": float(tot),
                    "pk_gain": round(float(pk_gain * 100.0), 1),
                    "hold": int(i - ei),
                    "reason": reason,
                    "status": "open" if is_open else "closed",
                    "is_oos": bool(ei >= split_i),
                    "rs20": rs_val,
                    "breadth": round(float(br_arr[ei]), 1),
                    "is_s_tier": bool(rs_val >= 8.0),
                    "locked": bool(t1_done),
                    "lock_date": t1_date,
                    "be_armed": bool(be_armed),
                })
                pos = 0.0
                last_ex = i
    return trades


def run_sleeve_curve(trades, all_dates, cap, max_pos, base_alloc, boost_alloc, boost_thresh):
    by_entry = defaultdict(list)
    for t in trades:
        by_entry[t["entry_date"]].append(t)
    cash = float(cap)
    open_pos = []
    curve = []
    taken_ids = set()

    for dt in all_dates:
        still = []
        for p in open_pos:
            if p["exit_date"] <= dt:
                cash += p["alloc_cash"] * (1.0 + p["ret_dec"])
            else:
                still.append(p)
        open_pos = still
        cur_eq = cash + sum(p["alloc_cash"] for p in open_pos)
        curve.append(cur_eq)
        cands = by_entry.get(dt)
        if cands and len(open_pos) < max_pos:
            for t in sorted(cands, key=lambda x: x["rs20"], reverse=True):
                if len(open_pos) >= max_pos:
                    break
                if any(p["code"] == t["code"] for p in open_pos):
                    continue
                frac = boost_alloc if (boost_thresh is not None and t["rs20"] >= boost_thresh) else base_alloc
                alloc = min(cash, cur_eq * frac)
                if alloc < cur_eq * 0.05:
                    break
                cash -= alloc
                taken_ids.add(t["id"])
                open_pos.append({
                    "code": t["code"],
                    "exit_date": t["exit_date"],
                    "alloc_cash": alloc,
                    "ret_dec": t["ret_dec"],
                })

    for p in open_pos:
        cash += p["alloc_cash"] * (1.0 + p["ret_dec"])
    if curve:
        curve[-1] = cash
    return np.array(curve, dtype=np.float64), taken_ids


def calc_curve_stats(curve, all_dates, split_date, init_cap=1_000_000.0):
    if len(curve) == 0:
        return {"final_eq": int(init_cap), "tot_ret": 0.0, "max_dd": 0.0, "calmar": 0.0, "oos_ret": 0.0}
    peaks = np.maximum.accumulate(curve)
    dds = (peaks - curve) / np.maximum(peaks, 1.0)
    max_dd = float(np.max(dds) * 100.0)
    tot_ret = float((curve[-1] / init_cap - 1.0) * 100.0)
    split_idx = next((idx for idx, dt in enumerate(all_dates) if dt >= split_date), 0)
    oos_ret = float((curve[-1] / curve[split_idx] - 1.0) * 100.0) if curve[split_idx] > 0 else 0.0
    calmar = tot_ret / max(max_dd, 0.1)
    return {
        "final_eq": int(round(float(curve[-1]))),
        "tot_ret": round(tot_ret, 1),
        "max_dd": round(max_dd, 1),
        "calmar": round(calmar, 1),
        "oos_ret": round(oos_ret, 1),
    }


def build_reason_breakdown(trades):
    by_r = defaultdict(list)
    for t in trades:
        by_r[t["reason"]].append(t["ret_dec"])
    out = []
    for rname, arr in sorted(by_r.items(), key=lambda x: -len(x[1])):
        st = summarize(arr)
        out.append({"reason": rname, "count": st["count"], "win_rate": st["win_rate"], "avg_ret": st["avg_ret"]})
    return out


def main():
    # Load helper functions from existing optimizer without modifying it
    opt_path = REPO_ROOT / "scripts" / "optimize_tianyan_combo.py"
    spec = importlib.util.spec_from_file_location("opt_mod", str(opt_path))
    opt_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(opt_mod)
    opt_mod.DATA_DIR = DATA_DIR
    opt_mod.STOCKS_DIR = STOCKS_DIR

    # 1. Load TAIEX for RS20 calculation
    mp = DATA_DIR / "market.json"
    md = json.loads(mp.read_text(encoding="utf-8"))
    tbars = (md.get("taiex") or {}).get("bars") or []
    t_closes = [float(b.get("close") or 0) for b in tbars]
    t_dates = [str(b.get("date") or "") for b in tbars]
    taiex_ret20 = {}
    for i, dt in enumerate(t_dates):
        if i >= 20 and t_closes[i - 20] > 0:
            taiex_ret20[dt] = t_closes[i] / t_closes[i - 20] - 1.0

    # 2. Pre-pass all active liquid stocks to compute exact daily Market Breadth (% > MA20)
    files = sorted(STOCKS_DIR.glob("*.json"))
    breadth_above = {}
    breadth_total = {}
    stock_cache = []

    for fp in files:
        code = fp.stem
        if code.startswith("00") or not code[0].isdigit():
            continue
        try:
            s = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        bars = (s.get("dailyBars") or [])[-320:]
        n = len(bars)
        if n < 200:
            continue
        c = np.array([float(b.get("close") or 0) for b in bars], dtype=np.float64)
        v = np.array([float(b.get("volume") or 0) for b in bars], dtype=np.float64)
        if np.median(v[-120:]) < 150 or np.median(c[-120:]) < 10.0:
            continue
        dates = [str(b.get("date") or "") for b in bars]
        cs = np.cumsum(c)
        ma20 = np.array([cs[i] / (i + 1) if i < 20 else (cs[i] - cs[i - 20]) / 20.0 for i in range(n)])
        for i in range(20, n):
            dt = dates[i]
            breadth_total[dt] = breadth_total.get(dt, 0) + 1
            if c[i] > ma20[i]:
                breadth_above[dt] = breadth_above.get(dt, 0) + 1
        stock_cache.append((code, s, bars, c, v, dates))

    all_dates = sorted(breadth_total.keys())
    if len(all_dates) > 205:
        sim_dates = all_dates[-200:]
    else:
        sim_dates = all_dates
    split_date = sim_dates[-60] if len(sim_dates) >= 60 else sim_dates[0]
    breadth_pct = {dt: breadth_above.get(dt, 0) / max(tot, 1) * 100.0 for dt, tot in breadth_total.items()}

    exits = {
        "OLD":      {"sl": 0.08, "c8_trig": None, "trail_trig": 0.15, "trail_dd": 0.10, "brk_mode": "c21_2d"},
        "HYB33_6":  {"sl": 0.10, "lock1_trig": 0.06, "lock1_frac": 0.33, "lock1_be": 0.008, "c8_trig": 0.22, "trail_trig": 0.18, "trail_dd": 0.11, "brk_mode": "c21_2d"},
        "BIG_RIDE": {"sl": 0.12, "be_trig": 0.15, "be_lvl": 0.02, "c8_trig": 0.35, "trail_trig": 0.30, "trail_dd": 0.15, "brk_mode": "c21_3d"},
    }

    trades_old = []
    trades_a = []
    trades_b = []
    l2_count = 0
    pre_signals_raw = []

    for code, s, bars, c, v, dates in stock_cache:
        ch_lv, ch_ma, valid_l2 = opt_mod.compute_tianyan_chip(s, bars)
        if valid_l2 < 25:
            continue
        l2_count += 1
        name = str(s.get("name") or code)
        n = len(bars)
        o = np.array([float(b.get("open") or 0) for b in bars], dtype=np.float64)
        h = np.array([float(b.get("high") or 0) for b in bars], dtype=np.float64)
        l = np.array([float(b.get("low") or 0) for b in bars], dtype=np.float64)
        dtv = np.array([float(b.get("dayTradeVol") or 0) for b in bars], dtype=np.float64)
        jj = (o + h + l + c) * 0.25
        net_v = np.maximum(v - dtv, v * 0.1)
        cs = np.cumsum(net_v)
        ma20_nv = np.maximum(np.array([cs[i] / (i + 1) if i < 20 else (cs[i] - cs[i - 20]) / 20.0 for i in range(n)]), 1.0)
        w = np.maximum(np.log1p(net_v / ma20_nv) * ma20_nv, 1e-6) * jj
        c8 = dma_ratio(jj, w, A1)
        c21 = dma_ratio(jj, w, A2)
        amt_m = v * c * 1000.0 / 1e6

        ty, ty_ma = opt_mod.compute_tianyan_netdt(bars)
        ib_up, has_ib = opt_mod.compute_inst_big_up(s, bars)

        start_i = max(65, n - 200)
        split_i = n - 60

        sig_old = np.zeros(n, dtype=bool)
        sig_v2 = np.zeros(n, dtype=bool)
        rs20_arr = np.zeros(n, dtype=np.float64)
        br_arr = np.zeros(n, dtype=np.float64)

        for i in range(start_i, n):
            dt = dates[i]
            br = breadth_pct.get(dt, 50.0)
            br_arr[i] = br
            rs20 = ((c[i] / c[i - 20] - 1.0) - taiex_ret20.get(dt, 0.0)) * 100.0 if (i >= 20 and c[i - 20] > 0) else 0.0
            rs20_arr[i] = rs20

            v5 = np.mean(v[i - 4 : i + 1])
            a5 = np.mean(amt_m[i - 4 : i + 1])
            if max(v[i], v5) < 300 or max(amt_m[i], a5) < 15.0:
                continue
            ch_ok = ch_lv[i] is not None and ch_ma[i] is not None and ch_lv[i] > ch_ma[i]
            ty_ok = ty[i] is not None and ty_ma[i] is not None and ty[i] > ty_ma[i]
            ib_ok = (not has_ib) or ib_up[i]
            if not (ch_ok and ty_ok and ib_ok and c8[i] > c21[i] and c[i] > c21[i]):
                continue
            sig_old[i] = True
            if br >= 45.0 and rs20 >= 5.0:
                sig_v2[i] = True

        trades_old.extend(sim_trades(code, name, dates, c, c8, c21, sig_old, rs20_arr, br_arr, start_i, split_i, exits["OLD"], "OLD"))
        trades_a.extend(sim_trades(code, name, dates, c, c8, c21, sig_v2, rs20_arr, br_arr, start_i, split_i, exits["HYB33_6"], "A"))
        trades_b.extend(sim_trades(code, name, dates, c, c8, c21, sig_v2, rs20_arr, br_arr, start_i, split_i, exits["BIG_RIDE"], "B"))

        # Check if latest bar has Tianyan chip + NetDT + InstBig + c8>c21 ready (for intraday live 13:10 trigger)
        li = n - 1
        if li >= 25 and c[li] > 0 and c[li - 20] > 0:
            ch_l = ch_lv[li] is not None and ch_ma[li] is not None and ch_lv[li] > ch_ma[li]
            ty_l = ty[li] is not None and ty_ma[li] is not None and ty[li] > ty_ma[li]
            ib_l = (not has_ib) or ib_up[li]
            v5_l = float(np.mean(v[li - 4 : li + 1]))
            a5_l = float(np.mean(amt_m[li - 4 : li + 1]))
            if ch_l and ty_l and ib_l and c8[li] > c21[li] and max(float(v[li]), v5_l) >= 300 and max(float(amt_m[li]), a5_l) >= 15.0:
                dt_l = dates[li]
                t_r20 = float(taiex_ret20.get(dt_l, 0.0)) * 100.0
                rs_l = ((float(c[li]) / float(c[li - 20]) - 1.0) * 100.0) - t_r20
                pre_signals_raw.append({
                    "code": code,
                    "name": name,
                    "last_date": dt_l,
                    "last_close": round(float(c[li]), 2),
                    "close_20d": round(float(c[li - 20]), 2),
                    "taiex_ret20": round(t_r20, 2),
                    "rs20": round(rs_l, 1),
                    "c8": round(float(c8[li]), 2),
                    "c21": round(float(c21[li]), 2),
                    "above_c21": bool(c[li] > c21[li]),
                    "is_s_tier": bool(rs_l >= 8.0),
                })

    # 3. Portfolio compounding simulations (Conc4 Dynamic 25%/35% & Std5 20%)
    # Mode 1: Conc4 Dynamic (500k Sleeve A + 500k Sleeve B, max 4 pos each, 25% base / 35% for RS20>=8%)
    ca4, taken_a4 = run_sleeve_curve(trades_a, sim_dates, 500_000.0, 4, 0.25, 0.35, 8.0)
    cb4, taken_b4 = run_sleeve_curve(trades_b, sim_dates, 500_000.0, 4, 0.25, 0.35, 8.0)
    c_blend4 = ca4 + cb4
    ca4_full, _ = run_sleeve_curve(trades_a, sim_dates, 1_000_000.0, 4, 0.25, 0.35, 8.0)
    cb4_full, _ = run_sleeve_curve(trades_b, sim_dates, 1_000_000.0, 4, 0.25, 0.35, 8.0)
    c_old4, _ = run_sleeve_curve(trades_old, sim_dates, 1_000_000.0, 4, 0.25, 0.35, 8.0)

    # Mode 2: Std5 Balanced (500k Sleeve A + 500k Sleeve B, max 5 pos each, 20% each)
    ca5, taken_a5 = run_sleeve_curve(trades_a, sim_dates, 500_000.0, 5, 0.20, 0.20, None)
    cb5, taken_b5 = run_sleeve_curve(trades_b, sim_dates, 500_000.0, 5, 0.20, 0.20, None)
    c_blend5 = ca5 + cb5
    ca5_full, _ = run_sleeve_curve(trades_a, sim_dates, 1_000_000.0, 5, 0.20, 0.20, None)
    cb5_full, _ = run_sleeve_curve(trades_b, sim_dates, 1_000_000.0, 5, 0.20, 0.20, None)
    c_old5, _ = run_sleeve_curve(trades_old, sim_dates, 1_000_000.0, 5, 0.20, 0.20, None)

    taken_4 = taken_a4 | taken_b4
    taken_5 = taken_a5 | taken_b5

    # Strip internal ret_dec and tag portfolio inclusion
    all_v2_trades = []
    for t in (trades_a + trades_b):
        item = {k: v for k, v in t.items() if k != "ret_dec"}
        item["in_conc4"] = t["id"] in taken_4
        item["in_std5"] = t["id"] in taken_5
        all_v2_trades.append(item)

    all_v2_trades.sort(key=lambda x: (x["entry_date"], x["ret"]), reverse=True)
    open_positions = [t for t in all_v2_trades if t["status"] == "open"]

    # Build Today's Actionable Signals (fresh entries within last 3 trading days, deduped by code)
    recent_3d = set(sim_dates[-3:]) if len(sim_dates) >= 3 else set(sim_dates)
    seen_codes = set()
    fresh_signals = []
    for t in sorted(trades_a, key=lambda x: (x["entry_date"], x["rs20"]), reverse=True):
        if t["entry_date"] not in recent_3d or t["code"] in seen_codes:
            continue
        seen_codes.add(t["code"])
        ep = float(t["ep"])
        xp = float(t["xp"])
        drift = (xp / ep - 1.0) * 100.0 if ep > 0 else 0.0
        if drift <= 3.0:
            chase_status = "fresh"
            chase_label = "🟢 可直接布局"
        elif drift <= 6.0:
            chase_status = "watch"
            chase_label = "🟡 等小回測進"
        else:
            chase_status = "extended"
            chase_label = "🟠 已拉開勿追"
        fresh_signals.append({
            "code": t["code"],
            "name": t["name"],
            "signal_date": t["entry_date"],
            "is_today": bool(t["entry_date"] == (sim_dates[-1] if sim_dates else "")),
            "ep": round(ep, 2),
            "cur_price": round(xp, 2),
            "drift_pct": round(drift, 2),
            "rs20": t["rs20"],
            "breadth": t["breadth"],
            "is_s_tier": t["is_s_tier"],
            "alloc_pct": 35 if t["is_s_tier"] else 25,
            "max_buy_px": round(ep * 1.03, 2),
            "sl_a": round(ep * 0.90, 2),
            "sl_b": round(ep * 0.88, 2),
            "lock6_px": round(ep * 1.06, 2),
            "chase_status": chase_status,
            "chase_label": chase_label,
        })
    fresh_signals.sort(key=lambda x: (0 if x["chase_status"] == "fresh" else (1 if x["chase_status"] == "watch" else 2), -x["rs20"]))

    latest_dt = sim_dates[-1] if sim_dates else ""
    latest_br = round(float(breadth_pct.get(latest_dt, 50.0)), 1)
    recent_breadth = [{"date": d, "pct": round(float(breadth_pct.get(d, 50.0)), 1)} for d in sim_dates[-30:]]

    tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")

    report = {
        "updated_at": tw_now,
        "latest_date": latest_dt,
        "split_date": split_date,
        "universe": {
            "active_liquid_stocks": len(stock_cache),
            "l2_stocks": l2_count,
            "sim_days": len(sim_dates),
        },
        "market_breadth": {
            "latest_date": latest_dt,
            "latest_pct": latest_br,
            "threshold": 45.0,
            "can_enter": bool(latest_br >= 45.0),
            "recent_30d": recent_breadth,
            "by_date": {d: round(float(breadth_pct.get(d, 50.0)), 1) for d in sim_dates},
        },
        "sleeves": {
            "A": {
                "name": "A倉 · HYB33_6 高勝率現金牛",
                "short": "A倉(高勝率)",
                "all": summarize([t["ret_dec"] for t in trades_a]),
                "oos": summarize([t["ret_dec"] for t in trades_a if t["is_oos"]]),
                "avg_hold": round(float(np.mean([t["hold"] for t in trades_a])), 1) if trades_a else 0.0,
                "reasons": build_reason_breakdown(trades_a),
            },
            "B": {
                "name": "B倉 · BIG_RIDE 主升大波段",
                "short": "B倉(大波段)",
                "all": summarize([t["ret_dec"] for t in trades_b]),
                "oos": summarize([t["ret_dec"] for t in trades_b if t["is_oos"]]),
                "avg_hold": round(float(np.mean([t["hold"] for t in trades_b])), 1) if trades_b else 0.0,
                "reasons": build_reason_breakdown(trades_b),
            },
            "OLD": {
                "name": "舊版天眼基準",
                "all": summarize([t["ret_dec"] for t in trades_old]),
                "oos": summarize([t["ret_dec"] for t in trades_old if t["is_oos"]]),
            },
        },
        "portfolios": {
            "conc4": {
                "label": "4檔動態加碼 (25% / S級35%)",
                "blend": calc_curve_stats(c_blend4, sim_dates, split_date),
                "sleeve_a": calc_curve_stats(ca4_full, sim_dates, split_date),
                "sleeve_b": calc_curve_stats(cb4_full, sim_dates, split_date),
                "old_base": calc_curve_stats(c_old4, sim_dates, split_date),
                "curves": {
                    "dates": sim_dates,
                    "blend": [int(round(x)) for x in c_blend4],
                    "sleeve_a": [int(round(x)) for x in ca4_full],
                    "sleeve_b": [int(round(x)) for x in cb4_full],
                    "old_base": [int(round(x)) for x in c_old4],
                },
            },
            "std5": {
                "label": "5檔均衡配置 (各20%)",
                "blend": calc_curve_stats(c_blend5, sim_dates, split_date),
                "sleeve_a": calc_curve_stats(ca5_full, sim_dates, split_date),
                "sleeve_b": calc_curve_stats(cb5_full, sim_dates, split_date),
                "old_base": calc_curve_stats(c_old5, sim_dates, split_date),
                "curves": {
                    "dates": sim_dates,
                    "blend": [int(round(x)) for x in c_blend5],
                    "sleeve_a": [int(round(x)) for x in ca5_full],
                    "sleeve_b": [int(round(x)) for x in cb5_full],
                    "old_base": [int(round(x)) for x in c_old5],
                },
            },
        },
        "action_board": {
            "latest_date": latest_dt,
            "can_enter": bool(latest_br >= 45.0),
            "breadth_pct": latest_br,
            "fresh_signals": fresh_signals,
            "pre_signals": sorted(pre_signals_raw, key=lambda x: x["rs20"], reverse=True)[:18],
        },
        "open_positions": open_positions,
        "trades": all_v2_trades,
    }

    OUT_FILE.write_text(json.dumps(report, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = OUT_FILE.stat().st_size / 1024.0
    print(f"Wrote {OUT_FILE} ({size_kb:.1f} KB)")
    print(f"Latest Date: {latest_dt} | Breadth: {latest_br}% | L2 Pool: {l2_count} stocks")
    print(f"Conc4 Blend: {report['portfolios']['conc4']['blend']}")
    print(f"Std5  Blend: {report['portfolios']['std5']['blend']}")
    print(f"Sleeve A: {report['sleeves']['A']['all']} | OOS: {report['sleeves']['A']['oos']}")
    print(f"Sleeve B: {report['sleeves']['B']['all']} | OOS: {report['sleeves']['B']['oos']}")
    print(f"Open Positions: {len(open_positions)} | Total V2 Trades: {len(all_v2_trades)}")


if __name__ == "__main__":
    main()
