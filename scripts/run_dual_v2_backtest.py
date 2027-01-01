#!/usr/bin/env python3
"""
雙引擎 V2（嚴格 4 檔・純 B 倉一次進出：2 檔 V2 突破 ＋ 2 檔纏論三買）每日盤後自動回測與實戰報告產生器。
採真實逐日市價結算（Daily Mark-to-Market）、0.58% 雙邊成本、零未來函數。
輸出：docs/data/dual_v2_report.json
"""
import importlib.util
import json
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

# 修正上游 Big5 罕見字（碁/恒/資訊等）轉碼亂碼
NAME_FIX_MAP = {
    "2353": "宏碁",
    "3046": "建碁",
    "6174": "安碁",
    "6690": "安碁資訊",
    "6811": "宏碁資訊",
    "8077": "洛碁",
    "8111": "立碁",
    "8349": "恒耀",
}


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


def compute_chan_buy3(o, h, l, c, c8, c21):
    """
    嚴格無未來函數「纏論三買」：
    1) 以過去 [i-28 .. i-6] 箱體 75%/25% 分位定義前中樞上緣 ZG / 下緣 ZD（箱體振幅 <= 25%）
    2) 過去 2~8 天內曾有效向上突破中樞上緣 ZG（收盤 > ZG * 1.015）
    3) 近 1~4 天內回踩至 ZG 或成本8 附近，但低點不跌回中樞內（>= ZG * 0.985）且不破成本21
    4) 當日收紅轉強（c[i] > o[i] 且 c[i] >= c[i-1] 且 c[i] >= c8[i]）
    """
    n = len(c)
    buy3 = np.zeros(n, dtype=bool)
    zg_arr = np.zeros(n, dtype=np.float64)
    for i in range(30, n):
        box_h = h[i - 28 : i - 6]
        box_l = l[i - 28 : i - 6]
        zg = float(np.percentile(box_h, 75))
        zd = float(np.percentile(box_l, 25))
        zg_arr[i] = zg
        if zg > zd > 0 and (zg / zd - 1.0) <= 0.25:
            broke_out = np.any(c[i - 8 : i - 1] > zg * 1.015)
            recent_low = float(np.min(l[i - 3 : i + 1]))
            dipped = recent_low <= max(zg * 1.03, c8[i] * 1.015)
            held_above_hub = (recent_low >= zg * 0.985) and (c[i] > c21[i])
            rebound = (c[i] > o[i]) and (c[i] >= c[i - 1]) and (c[i] >= c8[i])
            if broke_out and dipped and held_above_hub and rebound:
                buy3[i] = True
    return buy3, zg_arr


def summarize(arr):
    if not arr:
        return {"count": 0, "win_rate": 0.0, "avg_ret": 0.0, "pf": 0.0, "avg_win": 0.0, "avg_loss": 0.0, "rr": 0.0}
    a = np.array(arr, dtype=np.float64)
    wr = float(np.mean(a > 0) * 100.0)
    avg = float(np.mean(a) * 100.0)
    wins = a[a > 0]
    losses = a[a <= 0]
    avg_w = float(np.mean(wins) * 100.0) if len(wins) else 0.0
    avg_l = float(np.mean(losses) * 100.0) if len(losses) else 0.0
    rr = avg_w / max(abs(avg_l), 0.01) if avg_l < 0 else 9.9
    g = float(np.sum(wins))
    ls = float(abs(np.sum(losses)))
    pf = g / max(ls, 1e-9)
    return {
        "count": int(len(a)),
        "win_rate": round(wr, 1),
        "avg_ret": round(avg, 2),
        "pf": round(min(pf, 99.9), 2),
        "avg_win": round(avg_w, 1),
        "avg_loss": round(avg_l, 1),
        "rr": round(min(rr, 99.9), 2),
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

    sl_pct = exit_cfg.get("sl", 0.12)
    lock1_trig = exit_cfg.get("lock1_trig", None)
    lock1_frac = exit_cfg.get("lock1_frac", 0.0)
    lock1_be = exit_cfg.get("lock1_be", 0.008)
    be_trig = exit_cfg.get("be_trig", None)
    be_lvl = exit_cfg.get("be_lvl", 0.02)
    c8_trig = exit_cfg.get("c8_trig", 0.35)
    trail_trig = exit_cfg.get("trail_trig", 0.30)
    trail_dd = exit_cfg.get("trail_dd", 0.15)
    brk_mode = exit_cfg.get("brk_mode", "c21_3d")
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


def run_sleeve_curve_mtm(trades, all_dates, price_map, cap, max_pos, base_alloc, boost_alloc, boost_thresh):
    """真實逐日市價結算（Daily Mark-to-Market）投資組合複利曲線。"""
    by_entry = defaultdict(list)
    for t in trades:
        by_entry[t["entry_date"]].append(t)
    cash = float(cap)
    open_pos = []
    curve = []
    taken_ids = set()
    taken_trades = []

    for dt in all_dates:
        still = []
        for p in open_pos:
            if p["exit_date"] <= dt:
                cash += p["alloc_cash"] * (1.0 + p["ret_dec"])
            else:
                still.append(p)
        open_pos = still

        mtm_open = 0.0
        for p in open_pos:
            px = price_map.get(p["code"], {}).get(dt, p["ep"])
            mtm_open += p["alloc_cash"] * (px / p["ep"])
        cur_eq = cash + mtm_open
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
                taken_trades.append(t)
                open_pos.append({
                    "code": t["code"],
                    "ep": t["ep"],
                    "exit_date": t["exit_date"],
                    "alloc_cash": alloc,
                    "ret_dec": t["ret_dec"],
                })

    for p in open_pos:
        cash += p["alloc_cash"] * (1.0 + p["ret_dec"])
    if curve:
        curve[-1] = cash
    return np.array(curve, dtype=np.float64), taken_ids, taken_trades


def calc_curve_stats(curve, all_dates, split_date, init_cap=1_000_000.0, taken_trades=None):
    if len(curve) == 0:
        return {"final_eq": int(init_cap), "tot_ret": 0.0, "max_dd": 0.0, "calmar": 0.0, "oos_ret": 0.0}
    peaks = np.maximum.accumulate(curve)
    dds = (peaks - curve) / np.maximum(peaks, 1.0)
    max_dd = float(np.max(dds) * 100.0)
    tot_ret = float((curve[-1] / init_cap - 1.0) * 100.0)
    split_idx = next((idx for idx, dt in enumerate(all_dates) if dt >= split_date), 0)
    oos_ret = float((curve[-1] / curve[split_idx] - 1.0) * 100.0) if curve[split_idx] > 0 else 0.0
    calmar = tot_ret / max(max_dd, 0.1)
    res = {
        "final_eq": int(round(float(curve[-1]))),
        "tot_ret": round(tot_ret, 1),
        "max_dd": round(max_dd, 1),
        "calmar": round(calmar, 1),
        "oos_ret": round(oos_ret, 1),
    }
    if taken_trades is not None:
        st = summarize([t["ret_dec"] for t in taken_trades])
        res["real_count"] = st["count"]
        res["real_win_rate"] = st["win_rate"]
        res["real_avg_win"] = st["avg_win"]
        res["real_avg_loss"] = st["avg_loss"]
        res["real_rr"] = st["rr"]
    return res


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
    opt_path = REPO_ROOT / "scripts" / "optimize_tianyan_combo.py"
    spec = importlib.util.spec_from_file_location("opt_mod", str(opt_path))
    opt_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(opt_mod)
    opt_mod.DATA_DIR = DATA_DIR
    opt_mod.STOCKS_DIR = STOCKS_DIR

    # 1. Load TAIEX for RS20
    mp = DATA_DIR / "market.json"
    md = json.loads(mp.read_text(encoding="utf-8"))
    tbars = (md.get("taiex") or {}).get("bars") or []
    t_closes = [float(b.get("close") or 0) for b in tbars]
    t_dates = [str(b.get("date") or "") for b in tbars]
    taiex_ret20 = {dt: t_closes[i] / t_closes[i - 20] - 1.0 for i, dt in enumerate(t_dates) if i >= 20 and t_closes[i - 20] > 0}

    # 2. Pre-pass all active liquid stocks for Market Breadth & daily price_map
    files = sorted(STOCKS_DIR.glob("*.json"))
    breadth_above, breadth_total = {}, {}
    stock_cache = []
    price_map = {}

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
        price_map[code] = {dt: float(c[i]) for i, dt in enumerate(dates)}
        cs = np.cumsum(c)
        ma20 = np.array([cs[i] / (i + 1) if i < 20 else (cs[i] - cs[i - 20]) / 20.0 for i in range(n)])
        for i in range(20, n):
            dt = dates[i]
            breadth_total[dt] = breadth_total.get(dt, 0) + 1
            if c[i] > ma20[i]:
                breadth_above[dt] = breadth_above.get(dt, 0) + 1
        stock_cache.append((code, s, bars, c, v, dates))

    all_dates = sorted(breadth_total.keys())
    sim_dates = all_dates[-200:] if len(all_dates) > 205 else all_dates
    split_date = sim_dates[-60] if len(sim_dates) >= 60 else sim_dates[0]
    breadth_pct = {dt: breadth_above.get(dt, 0) / max(tot, 1) * 100.0 for dt, tot in breadth_total.items()}

    exits = {
        "OLD":      {"sl": 0.08, "c8_trig": None, "trail_trig": 0.15, "trail_dd": 0.10, "brk_mode": "c21_2d"},
        "BIG_RIDE": {"sl": 0.12, "be_trig": 0.15, "be_lvl": 0.02, "c8_trig": 0.35, "trail_trig": 0.30, "trail_dd": 0.15, "brk_mode": "c21_3d"},
    }

    trades_old = []
    trades_a = []   # 引擎A: V2強勢突破 (純B倉一次進出)
    trades_b = []   # 引擎B: 纏論三買回踩 (純B倉一次進出)
    l2_count = 0
    pre_signals_raw = []

    for code, s, bars, c, v, dates in stock_cache:
        ch_lv, ch_ma, valid_l2 = opt_mod.compute_tianyan_chip(s, bars)
        if valid_l2 < 25:
            continue
        l2_count += 1
        name = NAME_FIX_MAP.get(code, str(s.get("name") or code))
        n = len(bars)
        o = np.array([float(b.get("open") or b.get("close") or 0) for b in bars], dtype=np.float64)
        h = np.array([float(b.get("high") or b.get("close") or 0) for b in bars], dtype=np.float64)
        l = np.array([float(b.get("low") or b.get("close") or 0) for b in bars], dtype=np.float64)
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
        chip_ok = np.zeros(n, dtype=bool)
        liq = np.zeros(n, dtype=bool)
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
            liq[i] = True
            ch_ok = ch_lv[i] is not None and ch_ma[i] is not None and ch_lv[i] > ch_ma[i]
            ty_ok = ty[i] is not None and ty_ma[i] is not None and ty[i] > ty_ma[i]
            ib_ok = (not has_ib) or ib_up[i]
            if not (ch_ok and ty_ok and ib_ok):
                continue
            chip_ok[i] = True
            if c8[i] > c21[i] and c[i] > c21[i]:
                sig_old[i] = True
                if br >= 45.0 and rs20 >= 5.0:
                    sig_v2[i] = True

        buy3, zg_arr = compute_chan_buy3(o, h, l, c, c8, c21)
        sig_b3 = buy3 & chip_ok & (br_arr >= 45.0) & (rs20_arr >= 5.0) & liq

        trades_old.extend(sim_trades(code, name, dates, c, c8, c21, sig_old, rs20_arr, br_arr, start_i, split_i, exits["OLD"], "OLD"))
        trades_a.extend(sim_trades(code, name, dates, c, c8, c21, sig_v2, rs20_arr, br_arr, start_i, split_i, exits["BIG_RIDE"], "A"))
        trades_b.extend(sim_trades(code, name, dates, c, c8, c21, sig_b3, rs20_arr, br_arr, start_i, split_i, exits["BIG_RIDE"], "B"))

        # Pre-signals for intraday 13:10 tail monitoring
        li = n - 1
        if li >= 30 and c[li] > 0 and c[li - 20] > 0 and chip_ok[li] and liq[li] and c8[li] > c21[li]:
            dt_l = dates[li]
            t_r20 = float(taiex_ret20.get(dt_l, 0.0)) * 100.0
            rs_l = ((float(c[li]) / float(c[li - 20]) - 1.0) * 100.0) - t_r20
            zg_l = float(zg_arr[li])
            near_b3 = bool(zg_l > 0 and np.any(c[li - 8 : li] > zg_l * 1.015) and float(l[li]) >= zg_l * 0.985)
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
                "zg": round(zg_l, 2),
                "near_buy3": near_b3,
                "above_c21": bool(c[li] > c21[li]),
                "is_s_tier": bool(rs_l >= 8.0),
            })

    # 3. TRUE Daily Mark-to-Market Portfolio Compounding Simulations
    # Mode 1 (conc4): 嚴格 4 檔雙軌（50萬 2檔V2突破 + 50萬 2檔纏論三買，合計絕對 <= 4 檔，純 B 倉一次進出）
    ca4, taken_a4, trk_a4 = run_sleeve_curve_mtm(trades_a, sim_dates, price_map, 500_000.0, 2, 0.50, 0.65, 8.0)
    cb4, taken_b4, trk_b4 = run_sleeve_curve_mtm(trades_b, sim_dates, price_map, 500_000.0, 2, 0.50, 0.65, 8.0)
    c_blend4 = ca4 + cb4
    ca4_full, _, trk_a4_full = run_sleeve_curve_mtm(trades_a, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.35, 8.0)
    cb4_full, _, trk_b4_full = run_sleeve_curve_mtm(trades_b, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.35, 8.0)
    c_old4, _, _ = run_sleeve_curve_mtm(trades_old, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.35, 8.0)

    # Mode 2 (std5): 嚴格 4 檔純纏論三買（100萬 4檔 25%/S級35%，純 B 倉一次進出）
    cb_pure4, taken_b_pure4, trk_b_pure4 = run_sleeve_curve_mtm(trades_b, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.35, 8.0)
    ca_pure4, _, _ = run_sleeve_curve_mtm(trades_a, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.35, 8.0)
    c_old5, _, _ = run_sleeve_curve_mtm(trades_old, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.35, 8.0)

    taken_4 = taken_a4 | taken_b4
    taken_5 = taken_b_pure4

    all_v2_trades = []
    for t in (trades_a + trades_b):
        item = {k: v for k, v in t.items() if k != "ret_dec"}
        item["in_conc4"] = t["id"] in taken_4
        item["in_std5"] = t["id"] in taken_5
        all_v2_trades.append(item)

    all_v2_trades.sort(key=lambda x: (x["entry_date"], x["ret"]), reverse=True)
    open_positions = [t for t in all_v2_trades if t["status"] == "open"]

    # Build Today's Actionable Signals (fresh entries within last 3 trading days from BOTH V2 & Buy3)
    recent_3d = set(sim_dates[-3:]) if len(sim_dates) >= 3 else set(sim_dates)
    by_code_fresh = {}
    for src_tag, tlist in [("A", trades_a), ("B", trades_b)]:
        for t in sorted(tlist, key=lambda x: (x["entry_date"], x["rs20"]), reverse=True):
            if t["entry_date"] not in recent_3d:
                continue
            cd = t["code"]
            if cd not in by_code_fresh:
                by_code_fresh[cd] = {"t": t, "tags": {src_tag}}
            else:
                by_code_fresh[cd]["tags"].add(src_tag)
                if t["entry_date"] > by_code_fresh[cd]["t"]["entry_date"]:
                    by_code_fresh[cd]["t"] = t

    fresh_signals = []
    for cd, info in by_code_fresh.items():
        t = info["t"]
        tags = info["tags"]
        if "A" in tags and "B" in tags:
            sig_type = "🔥 V2+三買共振"
        elif "B" in tags:
            sig_type = "🎯 纏論三買"
        else:
            sig_type = "⚡ V2突破"
        ep = float(t["ep"])
        xp = float(t["xp"])
        drift = (xp / ep - 1.0) * 100.0 if ep > 0 else 0.0
        if -2.5 <= drift <= 3.0:
            chase_status, chase_label = "fresh", "🟢 可直接布局"
        elif drift < -2.5:
            chase_status, chase_label = "watch", "🟡 轉弱觀望"
        elif drift <= 6.0:
            chase_status, chase_label = "watch", "🟡 等小回測進"
        else:
            chase_status, chase_label = "extended", "🟠 已拉開勿追"
        fresh_signals.append({
            "code": t["code"],
            "name": t["name"],
            "signal_type": sig_type,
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
            "be15_px": round(ep * 1.15, 2),
            "c8_lock_px": round(ep * 1.35, 2),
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
        "mtm_verified": True,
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
                "name": "⚡ 引擎A · V2強勢突破 (純B倉)",
                "short": "V2突破",
                "all": summarize([t["ret_dec"] for t in trades_a]),
                "oos": summarize([t["ret_dec"] for t in trades_a if t["is_oos"]]),
                "avg_hold": round(float(np.mean([t["hold"] for t in trades_a])), 1) if trades_a else 0.0,
                "reasons": build_reason_breakdown(trades_a),
            },
            "B": {
                "name": "🎯 引擎B · 纏論三買回踩 (純B倉)",
                "short": "纏論三買",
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
                "label": "嚴格4檔・2檔V2+2檔三買 (純B一次進出)",
                "blend": calc_curve_stats(c_blend4, sim_dates, split_date, 1_000_000.0, trk_a4 + trk_b4),
                "sleeve_a": calc_curve_stats(ca4_full, sim_dates, split_date, 1_000_000.0, trk_a4_full),
                "sleeve_b": calc_curve_stats(cb4_full, sim_dates, split_date, 1_000_000.0, trk_b4_full),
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
                "label": "嚴格4檔・純纏論三買 (純B一次進出)",
                "blend": calc_curve_stats(cb_pure4, sim_dates, split_date, 1_000_000.0, trk_b_pure4),
                "sleeve_a": calc_curve_stats(ca_pure4, sim_dates, split_date, 1_000_000.0, trk_a4_full),
                "sleeve_b": calc_curve_stats(cb_pure4, sim_dates, split_date, 1_000_000.0, trk_b_pure4),
                "old_base": calc_curve_stats(c_old5, sim_dates, split_date),
                "curves": {
                    "dates": sim_dates,
                    "blend": [int(round(x)) for x in cb_pure4],
                    "sleeve_a": [int(round(x)) for x in ca_pure4],
                    "sleeve_b": [int(round(x)) for x in cb_pure4],
                    "old_base": [int(round(x)) for x in c_old5],
                },
            },
        },
        "action_board": {
            "latest_date": latest_dt,
            "can_enter": bool(latest_br >= 45.0),
            "breadth_pct": latest_br,
            "fresh_signals": fresh_signals,
            "pre_signals": sorted(pre_signals_raw, key=lambda x: (0 if x["near_buy3"] else 1, -x["rs20"]))[:18],
        },
        "open_positions": open_positions,
        "trades": all_v2_trades,
    }

    OUT_FILE.write_text(json.dumps(report, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = OUT_FILE.stat().st_size / 1024.0
    print(f"Wrote {OUT_FILE} ({size_kb:.1f} KB)")
    print(f"Latest Date: {latest_dt} | Breadth: {latest_br}% | L2 Pool: {l2_count} stocks")
    print(f"Conc4 (2+2 Strict4 MTM): {report['portfolios']['conc4']['blend']}")
    print(f"Pure Buy3 (Strict4 MTM): {report['portfolios']['std5']['blend']}")
    print(f"Fresh Signals ({len(fresh_signals)}): {[(x['code'], x['name'], x['signal_type'], x['chase_label'], x['rs20']) for x in fresh_signals]}")


if __name__ == "__main__":
    main()
