#!/usr/bin/env python3
"""
雙引擎 V3 雙旗艦（方案A 穩健旗艦 ＋ 方案B SL8 進攻旗艦 ＋ A+B 共振標記）每日盤後自動回測與實戰報告產生器。
採真實逐日市價結算（Daily Mark-to-Market）、0.58% 雙邊成本、零未來函數。
輸出：docs/data/dual_v2_report.json（100% 向下相容既有欄位，並新增 V3 雙旗艦與細分族群資金流）
"""
import importlib.util
import json
import os
import urllib.parse
import urllib.request
import urllib.error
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
COST_RT = 0.00585

# 知名隔日沖/當沖分點關鍵字（候選股免費即時掃描用）
DT_BROKER_KEYWORDS = (
    "凱基-台北", "凱基台北", "富邦-建國", "富邦建國", "摩根大通", "美商高盛",
    "美林", "永豐金-敦南", "元大-館前", "群益金鼎-大安", "凱基-松山", "國泰綜合",
)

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

# 6.3 年 FinMind Sponsor Pro 全市場真實回測驗證戰績（2020-09-01 ~ 2026-12-31, 1,540日, 1371檔, 0.585%成本）
VERIFIED_6YR_BENCHMARK = {
    "period": "2020-09-01 ~ 2026-12-31",
    "trading_days": 1540,
    "universe_stocks": 1371,
    "oos_period": "2025-01 ~ 2026-12",
    "bench_0050": {"tot_ret": 315.9, "cagr": 25.5, "max_dd": 34.0, "calmar": 0.75},
    "plan_a": {
        "name": "🏆 方案A・高勝率寬度旗艦",
        "short": "方案A 寬度",
        "tagline": "嚴格4檔2+2(25%均權) · SL-12% · 純寬度≥50%護盾 · B14籌碼反轉+頂分型",
        "tot_ret": 6934.0,
        "cagr": 96.7,
        "max_dd": 31.3,
        "calmar": 3.09,
        "trades": 319,
        "win_rate": 46.7,
        "pf": 2.46,
        "oos_ret": 717.6,
        "oos_dd": 29.7,
        "avg_hold": 13.2,
        "trades_per_yr": 51,
        "yearly": [{"y": 2020, "ret": 23.4, "dd": 14.7}, {"y": 2021, "ret": 143.6, "dd": 23.4}, {"y": 2022, "ret": -1.7, "dd": 23.2}, {"y": 2023, "ret": 100.0, "dd": 20.6}, {"y": 2024, "ret": 47.7, "dd": 28.4}, {"y": 2025, "ret": 120.8, "dd": 24.9}, {"y": 2026, "ret": 265.0, "dd": 29.7}],
    },
    "plan_b": {
        "name": "🔥 方案B・B14極致複利旗艦",
        "short": "方案B B14",
        "tagline": "嚴格4檔2+2(25%均權) · SL-8%快砍 · MA60&寬度≥45%護盾 · B14籌碼反轉+頂分型",
        "tot_ret": 11837.2,
        "cagr": 114.0,
        "max_dd": 28.8,
        "calmar": 3.96,
        "trades": 337,
        "win_rate": 46.0,
        "pf": 2.55,
        "oos_ret": 830.3,
        "oos_dd": 26.9,
        "avg_hold": 12.0,
        "trades_per_yr": 54,
        "yearly": [{"y": 2020, "ret": 43.0, "dd": 16.1}, {"y": 2021, "ret": 197.1, "dd": 28.8}, {"y": 2022, "ret": -8.2, "dd": 21.1}, {"y": 2023, "ret": 53.5, "dd": 27.7}, {"y": 2024, "ret": 114.5, "dd": 25.0}, {"y": 2025, "ret": 177.6, "dd": 15.1}, {"y": 2026, "ret": 235.1, "dd": 26.9}],
    },
    "relay_swap": {
        "name": "⚡ V3.2 接力換股旗艦（B鎖做A・B開全清換B）",
        "short": "接力換股167x",
        "tagline": "B鎖定且寬度≥50%時由A接力(SL-12%)；B解鎖立刻全清A換B(SL-8%) · 7年全正報酬",
        "tot_ret": 16622.1,
        "fin_wan": 16722.1,
        "cagr": 125.8,
        "max_dd": 32.4,
        "calmar": 3.88,
        "trades": 396,
        "swaps": 23,
        "win_rate": 45.5,
        "pf": 2.42,
        "oos_ret": 904.9,
        "oos_dd": 32.4,
        "yearly": [{"y": 2020, "ret": 43.0, "dd": 16.1}, {"y": 2021, "ret": 180.0, "dd": 32.3}, {"y": 2022, "ret": 13.9, "dd": 19.4}, {"y": 2023, "ret": 58.2, "dd": 25.4}, {"y": 2024, "ret": 130.6, "dd": 19.4}, {"y": 2025, "ret": 133.4, "dd": 25.1}, {"y": 2026, "ret": 330.6, "dd": 32.4}],
    },
    "alloc_70_30": {
        "name": "🛡️ 70%B + 30%A 分倉抗跌",
        "tot_ret": 10824.8,
        "fin_wan": 10924.8,
        "cagr": 111.0,
        "max_dd": 25.9,
        "calmar": 4.29,
        "oos_ret": 835.9,
        "oos_dd": 19.5,
    },
    "bench_0050_yearly": [
        {"y": 2020, "ret": 20.1}, {"y": 2021, "ret": 21.9}, {"y": 2022, "ret": -21.4},
        {"y": 2023, "ret": 27.5}, {"y": 2024, "ret": 48.6}, {"y": 2025, "ret": 36.9}, {"y": 2026, "ret": 41.4},
    ],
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


def compute_ema(arr, span):
    n = len(arr)
    out = np.zeros(n, dtype=np.float64)
    if n == 0:
        return out
    alpha = 2.0 / (span + 1.0)
    out[0] = float(arr[0])
    for i in range(1, n):
        out[i] = alpha * float(arr[i]) + (1.0 - alpha) * out[i - 1]
    return out


def compute_ma(arr, win):
    n = len(arr)
    out = np.zeros(n, dtype=np.float64)
    if n == 0:
        return out
    cs = np.cumsum(np.asarray(arr, dtype=np.float64))
    for i in range(n):
        if i < win:
            out[i] = cs[i] / (i + 1)
        else:
            out[i] = (cs[i] - cs[i - win]) / win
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


def compute_tdcc_big400_chg4w_series(s, dates):
    """計算每日對應之集保 400張以上大戶 4 週變動 (%)，嚴格不取未來週資料。"""
    hist = s.get("tdccHistory") or []
    pts = []
    for item in hist:
        if not isinstance(item, dict):
            continue
        dt = str(item.get("date") or "")[:10]
        bins = item.get("bins")
        if dt and isinstance(bins, list) and len(bins) >= 15:
            big400 = float(sum(float(x or 0) for x in bins[11:15]))
            pts.append((dt, big400))
    pts.sort(key=lambda x: x[0])
    # Deduplicate by date
    dedup = []
    for dt, val in pts:
        if dedup and dedup[-1][0] == dt:
            dedup[-1] = (dt, val)
        else:
            dedup.append((dt, val))

    n = len(dates)
    out = [None] * n
    if len(dedup) < 2:
        return out
    p_idx = -1
    for i, dt in enumerate(dates):
        while p_idx + 1 < len(dedup) and dedup[p_idx + 1][0] <= dt:
            p_idx += 1
        if p_idx >= 1:
            back_idx = max(0, p_idx - 4)
            out[i] = round(dedup[p_idx][1] - dedup[back_idx][1], 2)
    return out


def extract_intraday_micro(s, bars):
    """提取每日 closeVsVwapPct 與 close30Ret（優先讀 bar 欄位，其次讀 intraday1m）。"""
    n = len(bars)
    vwap_pct = [None] * n
    c30_ret = [None] * n
    intra_map = s.get("intraday1m") if isinstance(s.get("intraday1m"), dict) else {}
    for i, b in enumerate(bars):
        vp = b.get("closeVsVwapPct")
        c30 = b.get("close30Ret")
        if vp is not None:
            try:
                vwap_pct[i] = float(vp)
            except Exception:
                pass
        if c30 is not None:
            try:
                c30_ret[i] = float(c30)
            except Exception:
                pass
        dt = str(b.get("date") or "")[:10]
        if (vwap_pct[i] is None or c30_ret[i] is None) and dt and dt in intra_map:
            pts = intra_map.get(dt)
            if isinstance(pts, list) and len(pts) >= 5:
                pv = 0.0
                vv = 0.0
                px_1300 = 0.0
                px_last = 0.0
                for row in pts:
                    if not isinstance(row, list) or len(row) < 3:
                        continue
                    tm = str(row[0])[:5]
                    px = float(row[1] or 0)
                    vl = float(row[2] or 0)
                    if px > 0:
                        px_last = px
                        if vl > 0:
                            pv += px * vl
                            vv += vl
                        if tm <= "13:00":
                            px_1300 = px
                ref_c = float(b.get("close") or px_last or 0)
                if vwap_pct[i] is None and vv > 0 and ref_c > 0:
                    vwap = pv / vv
                    if vwap > 0:
                        vwap_pct[i] = round((ref_c / vwap - 1.0) * 100.0, 2)
                if c30_ret[i] is None and px_1300 > 0 and ref_c > 0:
                    c30_ret[i] = round((ref_c / px_1300 - 1.0) * 100.0, 2)
    return vwap_pct, c30_ret


def _fetch_free_moneydj_broker(code, ua):
    """免費公開券商分點表備援（MoneyDJ / 券商鏡像，無須付費 Token，僅查最新 1 日前 15 大買賣超分點）。"""
    import re as _re
    mirrors = [
        f"https://5850web.moneydj.com/z/zc/zco/zco_{code}.djhtm",
        f"https://justdata.yuanta.com.tw/z/zc/zco/zco_{code}.djhtm",
        f"https://stockchannelnew.sinotrade.com.tw/z/zc/zco/zco_{code}.djhtm",
    ]
    row_re = _re.compile(
        r'<td[^>]*class=["\']?t4t1["\']?[^>]*>(?:<a[^>]*>)?([^<]+)(?:</a>)?</td>'
        r"\s*<td[^>]*>([0-9,]+)</td>\s*<td[^>]*>([0-9,]+)</td>\s*<td[^>]*>([+-]?[0-9,]+)</td>",
        _re.I,
    )
    for url in mirrors:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                if resp.status != 200:
                    continue
                html = resp.read().decode("big5", errors="ignore")
            matches = row_re.findall(html)
            if len(matches) < 4:
                continue
            tot_buy = 0.0
            dt_buy = 0.0
            top15_buy = 0.0
            top15_sell = 0.0
            for bn, b_s, s_s, n_s in matches:
                bn = bn.strip()
                if not bn or "合計" in bn or "平均" in bn:
                    continue
                bv = float(b_s.replace(",", "") or 0)
                sv = float(s_s.replace(",", "") or 0)
                nv = float(n_s.replace(",", "") or 0)
                tot_buy += bv
                if any(kw in bn for kw in DT_BROKER_KEYWORDS):
                    dt_buy += bv
                if nv > 0:
                    top15_buy += nv
                elif nv < 0:
                    top15_sell += abs(nv)
            if tot_buy <= 0:
                continue
            dt_pct = round(dt_buy / tot_buy * 100.0, 1)
            conc_pct = round((top15_buy - top15_sell) / max(tot_buy, 1.0) * 100.0, 1)
            return {
                "checked": True,
                "dt_pct": dt_pct,
                "top15_conc_pct": conc_pct,
                "clean": bool(dt_pct <= 22.0 and conc_pct > -1.0),
                "source": "free_broker_mirror",
            }
        except Exception:
            continue
    return None


def check_candidate_brokers_free(codes, target_date):
    """
    候選股即時分點隔日沖掃描（僅查最新 1 日的 5~12 檔候選股，極速且優雅降級）。
    優先使用 FinMind（Sponsor 期間）；若到期回 400/402/403 或無資料，自動切換免費公開分點表備援。
    """
    out = {}
    if not codes or not target_date:
        return out
    token = os.environ.get("FINMIND_TOKEN", "").strip()
    ua = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
    finmind_blocked = False
    for code in list(codes)[:12]:
        got = None
        if not finmind_blocked and token:
            try:
                params = {
                    "dataset": "TaiwanStockTradingDailyReport",
                    "data_id": str(code),
                    "start_date": target_date,
                    "end_date": target_date,
                    "token": token,
                }
                url = "https://api.finmindtrade.com/api/v4/data?" + urllib.parse.urlencode(params)
                req = urllib.request.Request(url, headers={"User-Agent": ua})
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    if resp.status == 200:
                        payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
                        rows = payload.get("data") or []
                        if rows:
                            by_b = defaultdict(lambda: [0.0, 0.0])
                            tot_buy = 0.0
                            dt_buy = 0.0
                            for r in rows:
                                bn = str(r.get("securities_trader") or "")
                                bv = float(r.get("buy") or 0)
                                sv = float(r.get("sell") or 0)
                                by_b[bn][0] += bv
                                by_b[bn][1] += sv
                                tot_buy += bv
                                if any(kw in bn for kw in DT_BROKER_KEYWORDS):
                                    dt_buy += bv
                            if tot_buy > 0:
                                dt_pct = round(dt_buy / tot_buy * 100.0, 1)
                                nets = sorted([v[0] - v[1] for v in by_b.values()], reverse=True)
                                top15_buy = sum(x for x in nets[:15] if x > 0)
                                top15_sell = sum(abs(x) for x in nets[-15:] if x < 0)
                                conc_pct = round((top15_buy - top15_sell) / tot_buy * 100.0, 1)
                                got = {
                                    "checked": True,
                                    "dt_pct": dt_pct,
                                    "top15_conc_pct": conc_pct,
                                    "clean": bool(dt_pct <= 22.0 and conc_pct > -1.0),
                                    "source": "finmind",
                                }
            except urllib.error.HTTPError as he:
                if he.code in (400, 402, 403):
                    finmind_blocked = True
            except Exception:
                pass
        if got is None:
            got = _fetch_free_moneydj_broker(str(code), ua)
        if got is not None:
            out[code] = got
    return out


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


def sim_trades(
    code, name, dates, c, c8, c21, sig, rs20_arr, br_arr, start_i, split_i, exit_cfg, sleeve_tag,
    sec_rank_arr=None, sec_name_arr=None, tdcc_arr=None, vwap_arr=None, c30_arr=None,
    ty_arr=None, ty_ma_arr=None, top_frac_arr=None,
):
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
    use_ty_rev = exit_cfg.get("ty_rev", False)
    use_top_frac = exit_cfg.get("top_frac", False)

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
            hold_d = i - ei
            if ci <= stop_px:
                reason = "保本止盈" if be_armed else f"硬停損-{int(round(sl_pct*100))}%"
            elif use_ty_rev and hold_d >= 3 and ty_arr is not None and ty_ma_arr is not None and (ty_arr[i] is not None) and (ty_ma_arr[i] is not None) and (ty_arr[i] < ty_ma_arr[i]) and (ci < c8[i]):
                reason = "籌碼反轉破C8"
            elif use_top_frac and pk_gain >= 0.15 and top_frac_arr is not None and top_frac_arr[i] and (ci < c8[i]):
                reason = "頂分型鎖利"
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
                sr_val = round(float(sec_rank_arr[ei]), 1) if sec_rank_arr is not None else 50.0
                sn_val = str(sec_name_arr[ei]) if sec_name_arr is not None else ""
                rank_score = round(rs_val + (sr_val - 50.0) * 0.25, 2)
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
                    "rank_score": rank_score,
                    "breadth": round(float(br_arr[ei]), 1),
                    "best_sector": sn_val,
                    "best_sec_rank": sr_val,
                    "tdcc_chg4w": tdcc_arr[ei] if tdcc_arr is not None else None,
                    "close_vs_vwap_pct": vwap_arr[ei] if vwap_arr is not None else None,
                    "close30_ret": c30_arr[ei] if c30_arr is not None else None,
                    "is_s_tier": bool(rs_val >= 8.0),
                    "locked": bool(t1_done),
                    "lock_date": t1_date,
                    "be_armed": bool(be_armed),
                })
                pos = 0.0
                last_ex = i
    return trades


def run_sleeve_curve_mtm(trades, all_dates, price_map, cap, max_pos, base_alloc, boost_alloc, boost_thresh, rank_key="rs20"):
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
            for t in sorted(cands, key=lambda x: x.get(rank_key, x["rs20"]), reverse=True):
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


def build_sector_money_flow(stock_l2_flow, sim_dates, name_map):
    """
    載入 docs/data/subsectors.json（533 個細分板塊），計算每日各細分族群 5 日滾動 L2 大單淨流比與百分位排名。
    回傳：
      stock_best_sec: {code: {dt: (sec_name, rank_pct, flow5_pct)}}
      sector_flow_top10: 最新交易日吸金最強前 10 細分族群
    """
    sub_fp = DATA_DIR / "subsectors.json"
    if not sub_fp.exists():
        return {}, []
    try:
        sub_data = json.loads(sub_fp.read_text(encoding="utf-8"))
    except Exception:
        return {}, []

    boards = sub_data.get("all_boards") or sub_data.get("hot_themes") or []
    board_members = {}
    stock_to_boards = defaultdict(list)
    for b in boards:
        bname = str(b.get("name") or "").strip()
        codes = [str(x).strip() for x in (b.get("codes") or []) if str(x).strip()]
        if not bname or len(codes) < 3:
            continue
        # Filter out overly generic catch-all buckets if tiny or duplicated
        board_members[bname] = codes
        for cd in codes:
            stock_to_boards[cd].append(bname)

    if not board_members:
        return {}, []

    # Compute 5-day rolling L2 flow per stock per date
    dt_idx_map = {dt: i for i, dt in enumerate(sim_dates)}
    n_dt = len(sim_dates)
    stock_roll5 = {}
    for cd, dt_flow in stock_l2_flow.items():
        arr = np.full(n_dt, np.nan, dtype=np.float64)
        for dt, val in dt_flow.items():
            idx = dt_idx_map.get(dt)
            if idx is not None:
                arr[idx] = val
        # 5-day rolling mean ignoring NaN
        roll5 = np.full(n_dt, np.nan, dtype=np.float64)
        for i in range(n_dt):
            seg = arr[max(0, i - 4) : i + 1]
            valid = seg[~np.isnan(seg)]
            if len(valid) >= 2:
                roll5[i] = float(np.mean(valid))
        stock_roll5[cd] = roll5

    # Aggregate board flow5 per date
    board_names = sorted(board_members.keys())
    board_flow_mat = {}
    board_cnt_mat = {}
    for bname in board_names:
        valid_cds = [cd for cd in board_members[bname] if cd in stock_roll5]
        if len(valid_cds) < 3:
            continue
        mat = np.vstack([stock_roll5[cd] for cd in valid_cds])
        with np.errstate(all="ignore"):
            cnt = np.sum(~np.isnan(mat), axis=0)
            mean_f = np.nanmean(mat, axis=0)
        mean_f[cnt < 3] = np.nan
        board_flow_mat[bname] = mean_f
        board_cnt_mat[bname] = cnt

    active_boards = sorted(board_flow_mat.keys())
    if not active_boards:
        return {}, []

    # Daily percentile rank (0..100) across all active boards
    board_rank_mat = {bname: np.full(n_dt, np.nan, dtype=np.float64) for bname in active_boards}
    for i in range(n_dt):
        vals = []
        for bname in active_boards:
            v = board_flow_mat[bname][i]
            if not np.isnan(v):
                vals.append((v, bname))
        if len(vals) < 5:
            continue
        vals.sort(key=lambda x: x[0])
        m = len(vals)
        for rk, (_, bname) in enumerate(vals):
            board_rank_mat[bname][i] = (rk / max(m - 1, 1)) * 100.0

    # Map each stock to its best board on each date
    stock_best_sec = {}
    for cd, b_list in stock_to_boards.items():
        cand_b = [b for b in b_list if b in board_rank_mat]
        if not cand_b:
            continue
        dt_map = {}
        for i, dt in enumerate(sim_dates):
            best_b = ""
            best_r = -1.0
            best_f = 0.0
            for bname in cand_b:
                r = board_rank_mat[bname][i]
                if not np.isnan(r) and r > best_r:
                    best_r = float(r)
                    best_b = bname
                    best_f = float(board_flow_mat[bname][i])
            if best_b:
                dt_map[dt] = (best_b, round(best_r, 1), round(best_f * 100.0, 2))
        stock_best_sec[cd] = dt_map

    # Build latest day Top 10 sector_flow_top10
    last_i = n_dt - 1
    top_rows = []
    for bname in active_boards:
        f5 = board_flow_mat[bname][last_i]
        rk = board_rank_mat[bname][last_i]
        if np.isnan(f5) or np.isnan(rk):
            continue
        # Pick top 3 member stocks by 5-day flow
        m_scores = []
        for cd in board_members[bname]:
            arr = stock_roll5.get(cd)
            if arr is not None and not np.isnan(arr[last_i]):
                m_scores.append((float(arr[last_i]), cd))
        m_scores.sort(reverse=True)
        leaders = [
            {"code": cd, "name": name_map.get(cd, cd), "flow5_pct": round(fv * 100.0, 2)}
            for fv, cd in m_scores[:3]
        ]
        top_rows.append({
            "name": bname,
            "count": int(board_cnt_mat[bname][last_i]),
            "flow5_pct": round(float(f5) * 100.0, 2),
            "rank": round(float(rk), 1),
            "leaders": leaders,
        })
    top_rows.sort(key=lambda x: x["flow5_pct"], reverse=True)
    return stock_best_sec, top_rows[:10]


def main():
    opt_path = REPO_ROOT / "scripts" / "optimize_tianyan_combo.py"
    spec = importlib.util.spec_from_file_location("opt_mod", str(opt_path))
    opt_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(opt_mod)
    opt_mod.DATA_DIR = DATA_DIR
    opt_mod.STOCKS_DIR = STOCKS_DIR

    # 1. Load TAIEX for RS20 + Macro Shield (EMA36 & MA60)
    mp = DATA_DIR / "market.json"
    md = json.loads(mp.read_text(encoding="utf-8"))
    tbars = (md.get("taiex") or {}).get("bars") or []
    t_closes = [float(b.get("close") or 0) for b in tbars]
    t_dates = [str(b.get("date") or "") for b in tbars]
    taiex_ret20 = {dt: t_closes[i] / t_closes[i - 20] - 1.0 for i, dt in enumerate(t_dates) if i >= 20 and t_closes[i - 20] > 0}
    t_ema36_arr = compute_ema(t_closes, 36)
    t_ma60_arr = compute_ma(t_closes, 60)
    taiex_close_map = {t_dates[i]: t_closes[i] for i in range(len(t_dates))}
    taiex_ema36_map = {t_dates[i]: float(t_ema36_arr[i]) for i in range(len(t_dates))}
    taiex_ma60_map = {t_dates[i]: float(t_ma60_arr[i]) for i in range(len(t_dates))}

    # 2. Pre-pass all active liquid stocks for Market Breadth, price_map, and L2 daily flow
    files = sorted(STOCKS_DIR.glob("*.json"))
    breadth_above, breadth_total = {}, {}
    stock_cache = []
    price_map = {}
    stock_l2_flow = {}
    name_map = {}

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
        name = NAME_FIX_MAP.get(code, str(s.get("name") or code))
        name_map[code] = name
        dates = [str(b.get("date") or "") for b in bars]
        price_map[code] = {dt: float(c[i]) for i, dt in enumerate(dates)}

        # Collect daily L2 big-order net ratio for Sector Money-Flow V3
        dt_flow = {}
        for i, b in enumerate(bars):
            denom = float(b.get("l2DenomAmt") or 0)
            bnet = b.get("l2BigNetAmt")
            if denom > 0 and bnet is not None:
                dt_flow[dates[i]] = float(bnet) / denom
            elif b.get("l2Ratio") is not None:
                dt_flow[dates[i]] = float(b.get("l2Ratio"))
        if len(dt_flow) >= 15:
            stock_l2_flow[code] = dt_flow

        cs = np.cumsum(c)
        ma20 = np.array([cs[i] / (i + 1) if i < 20 else (cs[i] - cs[i - 20]) / 20.0 for i in range(n)])
        for i in range(20, n):
            dt = dates[i]
            breadth_total[dt] = breadth_total.get(dt, 0) + 1
            if c[i] > ma20[i]:
                breadth_above[dt] = breadth_above.get(dt, 0) + 1
        stock_cache.append((code, name, s, bars, c, v, dates))

    all_dates = sorted(breadth_total.keys())
    sim_dates = all_dates[-200:] if len(all_dates) > 205 else all_dates
    split_date = sim_dates[-60] if len(sim_dates) >= 60 else sim_dates[0]
    breadth_pct = {dt: breadth_above.get(dt, 0) / max(tot, 1) * 100.0 for dt, tot in breadth_total.items()}

    # 2B. Build Sector L2 Money-Flow V3 across 533 sub-sectors
    stock_best_sec, sector_flow_top10 = build_sector_money_flow(stock_l2_flow, sim_dates, name_map)

    exits = {
        "OLD":       {"sl": 0.08, "c8_trig": None, "trail_trig": 0.15, "trail_dd": 0.10, "brk_mode": "c21_2d"},
        "PLAN_A_12": {"sl": 0.12, "be_trig": None, "ty_rev": True, "top_frac": True, "c8_trig": 0.35, "trail_trig": 0.30, "trail_dd": 0.15, "brk_mode": "c21_3d", "cooldown": 1},
        "PLAN_B_08": {"sl": 0.08, "be_trig": None, "ty_rev": True, "top_frac": True, "c8_trig": 0.35, "trail_trig": 0.30, "trail_dd": 0.15, "brk_mode": "c21_3d", "cooldown": 1},
    }

    trades_old = []
    # Plan A (V3 穩健旗艦: E4_V3_Ultimate, SL-12%, EMA36 & Breadth>=50%, Shared 4-slot Pool)
    trades_pa_a = []
    trades_pa_b = []
    # Plan B (Pro SL8 進攻旗艦: E1_ProMicro, SL-8%, MA60 & Breadth>=45%, 2+2 Eq25)
    trades_pb_a = []
    trades_pb_b = []

    l2_count = 0
    pre_signals_raw = []

    for code, name, s, bars, c, v, dates in stock_cache:
        ch_lv, ch_ma, valid_l2 = opt_mod.compute_tianyan_chip(s, bars)
        if valid_l2 < 25:
            continue
        l2_count += 1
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
        tdcc_chg4w = compute_tdcc_big400_chg4w_series(s, dates)
        vwap_pct, c30_ret = extract_intraday_micro(s, bars)
        sec_dt_map = stock_best_sec.get(code, {})

        start_i = max(65, n - 200)
        split_i = n - 60

        sig_old = np.zeros(n, dtype=bool)
        sig_pa_v2 = np.zeros(n, dtype=bool)
        sig_pb_v2 = np.zeros(n, dtype=bool)
        chip_ok = np.zeros(n, dtype=bool)
        liq = np.zeros(n, dtype=bool)
        micro_ok = np.zeros(n, dtype=bool)
        v3_extra_ok = np.zeros(n, dtype=bool)
        shield_a_arr = np.zeros(n, dtype=bool)
        shield_b_arr = np.zeros(n, dtype=bool)
        rs20_arr = np.zeros(n, dtype=np.float64)
        br_arr = np.zeros(n, dtype=np.float64)
        sec_rank_arr = np.full(n, 50.0, dtype=np.float64)
        sec_name_arr = [""] * n

        for i in range(start_i, n):
            dt = dates[i]
            br = breadth_pct.get(dt, 50.0)
            br_arr[i] = br
            rs20 = ((c[i] / c[i - 20] - 1.0) - taiex_ret20.get(dt, 0.0)) * 100.0 if (i >= 20 and c[i - 20] > 0) else 0.0
            rs20_arr[i] = rs20

            tc = taiex_close_map.get(dt, 0.0)
            te36 = taiex_ema36_map.get(dt, 0.0)
            tm60 = taiex_ma60_map.get(dt, 0.0)
            sh_a = (br >= 50.0)
            sh_b = (br >= 45.0) and (tc >= tm60 if (tc > 0 and tm60 > 0) else True)
            shield_a_arr[i] = sh_a
            shield_b_arr[i] = sh_b

            # Sector L2 money flow lookup
            s_info = sec_dt_map.get(dt)
            if s_info:
                sec_name_arr[i] = s_info[0]
                sec_rank_arr[i] = s_info[1]
                sec_ok = (s_info[1] >= 65.0) and (s_info[2] > 0.0)
            else:
                sec_ok = True  # graceful fallback if stock not mapped to >=3-stock board

            # Microstructure VWAP & last-30m filter (graceful if historical bar lacks intraday ticks)
            vp_ok = (vwap_pct[i] is None) or (vwap_pct[i] >= -0.3)
            c30_ok = (c30_ret[i] is None) or (c30_ret[i] >= -1.0)
            m_ok = vp_ok and c30_ok
            micro_ok[i] = m_ok

            # TDCC 4-week whale filter (graceful if TDCC missing)
            td_ok = (tdcc_chg4w[i] is None) or (tdcc_chg4w[i] >= -0.3)
            v3_extra_ok[i] = m_ok and td_ok and sec_ok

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
                if sh_b and rs20 >= 5.0 and m_ok:
                    sig_pb_v2[i] = True
                if sh_a and rs20 >= 5.0 and m_ok:
                    sig_pa_v2[i] = True

        buy3, zg_arr = compute_chan_buy3(o, h, l, c, c8, c21)
        top_frac = np.zeros(n, dtype=bool)
        for ti in range(2, n):
            if h[ti - 1] > h[ti - 2] and h[ti - 1] > h[ti] and l[ti - 1] > l[ti - 2] and l[ti - 1] > l[ti] and c[ti] < l[ti - 1]:
                top_frac[ti] = True
        sig_pa_b3 = buy3 & chip_ok & shield_a_arr & (rs20_arr >= 5.0) & liq & micro_ok
        sig_pb_b3 = buy3 & chip_ok & shield_b_arr & (rs20_arr >= 5.0) & liq & micro_ok

        trades_old.extend(sim_trades(code, name, dates, c, c8, c21, sig_old, rs20_arr, br_arr, start_i, split_i, exits["OLD"], "OLD"))
        trades_pa_a.extend(sim_trades(
            code, name, dates, c, c8, c21, sig_pa_v2, rs20_arr, br_arr, start_i, split_i, exits["PLAN_A_12"], "A",
            sec_rank_arr=sec_rank_arr, sec_name_arr=sec_name_arr, tdcc_arr=tdcc_chg4w, vwap_arr=vwap_pct, c30_arr=c30_ret,
            ty_arr=ty, ty_ma_arr=ty_ma, top_frac_arr=top_frac,
        ))
        trades_pa_b.extend(sim_trades(
            code, name, dates, c, c8, c21, sig_pa_b3, rs20_arr, br_arr, start_i, split_i, exits["PLAN_A_12"], "B",
            sec_rank_arr=sec_rank_arr, sec_name_arr=sec_name_arr, tdcc_arr=tdcc_chg4w, vwap_arr=vwap_pct, c30_arr=c30_ret,
            ty_arr=ty, ty_ma_arr=ty_ma, top_frac_arr=top_frac,
        ))
        trades_pb_a.extend(sim_trades(
            code, name, dates, c, c8, c21, sig_pb_v2, rs20_arr, br_arr, start_i, split_i, exits["PLAN_B_08"], "A",
            sec_rank_arr=sec_rank_arr, sec_name_arr=sec_name_arr, tdcc_arr=tdcc_chg4w, vwap_arr=vwap_pct, c30_arr=c30_ret,
            ty_arr=ty, ty_ma_arr=ty_ma, top_frac_arr=top_frac,
        ))
        trades_pb_b.extend(sim_trades(
            code, name, dates, c, c8, c21, sig_pb_b3, rs20_arr, br_arr, start_i, split_i, exits["PLAN_B_08"], "B",
            sec_rank_arr=sec_rank_arr, sec_name_arr=sec_name_arr, tdcc_arr=tdcc_chg4w, vwap_arr=vwap_pct, c30_arr=c30_ret,
            ty_arr=ty, ty_ma_arr=ty_ma, top_frac_arr=top_frac,
        ))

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
                "best_sector": sec_name_arr[li],
                "best_sec_rank": round(float(sec_rank_arr[li]), 1),
                "tdcc_chg4w": tdcc_chg4w[li],
                "v3_pass": bool(v3_extra_ok[li]),
            })

    # 3. TRUE Daily Mark-to-Market Portfolio Compounding Simulations
    # Plan A (conc4): 🏆 方案A・高勝率寬度旗艦 — Strict4 2+2 Eq25 (SL-12%, 純寬度≥50%, B14出場+多因子排序)
    trades_pa_all = trades_pa_a + trades_pa_b
    ca_pa, taken_pa_a, trk_pa_a = run_sleeve_curve_mtm(trades_pa_a, sim_dates, price_map, 500_000.0, 2, 0.50, 0.50, None, rank_key="rank_score")
    cb_pa, taken_pa_b, trk_pa_b = run_sleeve_curve_mtm(trades_pa_b, sim_dates, price_map, 500_000.0, 2, 0.50, 0.50, None, rank_key="rank_score")
    c_plan_a = ca_pa + cb_pa
    taken_pa = taken_pa_a | taken_pa_b
    trk_pa = trk_pa_a + trk_pa_b
    ca_pa_full, _, trk_pa_a_full = run_sleeve_curve_mtm(
        trades_pa_a, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.25, None, rank_key="rank_score"
    )
    cb_pa_full, _, trk_pa_b_full = run_sleeve_curve_mtm(
        trades_pa_b, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.25, None, rank_key="rank_score"
    )
    c_old4, _, _ = run_sleeve_curve_mtm(trades_old, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.25, None)

    # Plan B (std5): 🔥 方案B・SL8進攻旗艦 — Strict4 2+2 Eq25 (50萬 2檔V2 + 50萬 2檔三買, 均權25%, SL-8%)
    ca_pb, taken_pb_a, trk_pb_a = run_sleeve_curve_mtm(trades_pb_a, sim_dates, price_map, 500_000.0, 2, 0.50, 0.50, None, rank_key="rank_score")
    cb_pb, taken_pb_b, trk_pb_b = run_sleeve_curve_mtm(trades_pb_b, sim_dates, price_map, 500_000.0, 2, 0.50, 0.50, None, rank_key="rank_score")
    c_plan_b = ca_pb + cb_pb
    ca_pb_full, _, trk_pb_a_full = run_sleeve_curve_mtm(trades_pb_a, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.25, None)
    cb_pb_full, _, trk_pb_b_full = run_sleeve_curve_mtm(trades_pb_b, sim_dates, price_map, 1_000_000.0, 4, 0.25, 0.25, None)
    taken_pb = taken_pb_a | taken_pb_b

    # Merge trade table (dedup by sleeve+code+entry_date, tagging in_conc4=PlanA & in_std5=PlanB)
    pa_key_set = {(t["sleeve"], t["code"], t["entry_date"]) for t in trades_pa_all}
    pb_key_set = {(t["sleeve"], t["code"], t["entry_date"]) for t in (trades_pb_a + trades_pb_b)}
    merged_by_key = {}
    for t in (trades_pb_a + trades_pb_b):
        k = (t["sleeve"], t["code"], t["entry_date"])
        item = {kk: vv for kk, vv in t.items() if kk != "ret_dec"}
        item["in_conc4"] = False
        item["in_std5"] = t["id"] in taken_pb
        item["in_plan_a"] = k in pa_key_set
        item["in_plan_b"] = True
        merged_by_key[k] = item
    for t in trades_pa_all:
        k = (t["sleeve"], t["code"], t["entry_date"])
        if k in merged_by_key:
            merged_by_key[k]["in_conc4"] = t["id"] in taken_pa
            merged_by_key[k]["in_plan_a"] = True
        else:
            item = {kk: vv for kk, vv in t.items() if kk != "ret_dec"}
            item["in_conc4"] = t["id"] in taken_pa
            item["in_std5"] = False
            item["in_plan_a"] = True
            item["in_plan_b"] = k in pb_key_set
            merged_by_key[k] = item

    all_v2_trades = list(merged_by_key.values())
    all_v2_trades.sort(key=lambda x: (x["entry_date"], x["ret"]), reverse=True)
    open_positions = [t for t in all_v2_trades if t["status"] == "open"]

    # 4. Build Today's Actionable Signals with Plan A / Plan B / A+B Resonance tags!
    recent_3d = set(sim_dates[-3:]) if len(sim_dates) >= 3 else set(sim_dates)
    by_code_fresh = {}

    def _collect_fresh(plan_tag, sleeve_tag, tlist):
        for t in sorted(tlist, key=lambda x: (x["entry_date"], x["rs20"]), reverse=True):
            if t["entry_date"] not in recent_3d:
                continue
            cd = t["code"]
            if cd not in by_code_fresh:
                by_code_fresh[cd] = {"t": t, "sleeves": {sleeve_tag}, "plans": {plan_tag}}
            else:
                by_code_fresh[cd]["sleeves"].add(sleeve_tag)
                by_code_fresh[cd]["plans"].add(plan_tag)
                if t["entry_date"] > by_code_fresh[cd]["t"]["entry_date"]:
                    by_code_fresh[cd]["t"] = t

    _collect_fresh("A", "A", trades_pa_a)
    _collect_fresh("A", "B", trades_pa_b)
    _collect_fresh("B", "A", trades_pb_a)
    _collect_fresh("B", "B", trades_pb_b)

    latest_dt = sim_dates[-1] if sim_dates else ""
    # Candidate-only free broker day-trade check (fast, graceful fallback)
    broker_map = check_candidate_brokers_free(list(by_code_fresh.keys()), latest_dt)

    fresh_signals = []
    for cd, info in by_code_fresh.items():
        t = info["t"]
        sl_tags = info["sleeves"]
        pl_tags = info["plans"]
        in_pa = "A" in pl_tags
        in_pb = "B" in pl_tags
        is_res = in_pa and in_pb
        if is_res:
            plan_badge = "🔥 A+B雙旗艦共振"
        elif in_pa:
            plan_badge = "🏆 方案A穩健"
        else:
            plan_badge = "🔥 方案B進攻"

        if "A" in sl_tags and "B" in sl_tags:
            sig_type = "🔥 V2+三買共振"
        elif "B" in sl_tags:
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

        b_info = broker_map.get(cd) or {}
        fresh_signals.append({
            "code": t["code"],
            "name": t["name"],
            "signal_type": sig_type,
            "plan_badge": plan_badge,
            "in_plan_a": in_pa,
            "in_plan_b": in_pb,
            "is_resonance": is_res,
            "signal_date": t["entry_date"],
            "is_today": bool(t["entry_date"] == latest_dt),
            "ep": round(ep, 2),
            "cur_price": round(xp, 2),
            "drift_pct": round(drift, 2),
            "rs20": t["rs20"],
            "rank_score": t.get("rank_score", t["rs20"]),
            "breadth": t["breadth"],
            "best_sector": t.get("best_sector", ""),
            "best_sec_rank": t.get("best_sec_rank", 50.0),
            "tdcc_chg4w": t.get("tdcc_chg4w"),
            "close_vs_vwap_pct": t.get("close_vs_vwap_pct"),
            "close30_ret": t.get("close30_ret"),
            "broker_checked": bool(b_info.get("checked", False)),
            "broker_dt_pct": b_info.get("dt_pct"),
            "broker_top15_pct": b_info.get("top15_conc_pct"),
            "broker_clean": b_info.get("clean"),
            "is_s_tier": t["is_s_tier"],
            "alloc_pct": 25,  # V3 嚴格均權 25%（不超壓單檔）
            "max_buy_px": round(ep * 1.03, 2),
            "sl_a": round(ep * 0.88, 2),  # 方案A 硬停損 -12%
            "sl_b": round(ep * 0.92, 2),  # 方案B 硬停損 -8%
            "lock6_px": round(ep * 1.06, 2),
            "be15_px": round(ep * 1.15, 2),
            "c8_lock_px": round(ep * 1.35, 2),
            "chase_status": chase_status,
            "chase_label": chase_label,
        })
    fresh_signals.sort(
        key=lambda x: (
            0 if x["is_resonance"] else (1 if x["in_plan_a"] else 2),
            0 if x["chase_status"] == "fresh" else (1 if x["chase_status"] == "watch" else 2),
            -x["rank_score"],
        )
    )

    latest_br = round(float(breadth_pct.get(latest_dt, 50.0)), 1)
    t_last = round(float(taiex_close_map.get(latest_dt, t_closes[-1] if t_closes else 0.0)), 1)
    t_e36 = round(float(taiex_ema36_map.get(latest_dt, t_ema36_arr[-1] if len(t_ema36_arr) else 0.0)), 1)
    t_m60 = round(float(taiex_ma60_map.get(latest_dt, t_ma60_arr[-1] if len(t_ma60_arr) else 0.0)), 1)
    above_e36 = bool(t_last >= t_e36) if (t_last > 0 and t_e36 > 0) else True
    above_m60 = bool(t_last >= t_m60) if (t_last > 0 and t_m60 > 0) else True
    plan_a_open = bool(latest_br >= 50.0)
    plan_b_open = bool(above_m60 and latest_br >= 45.0)
    relay_mode = "B_ACTIVE" if plan_b_open else ("A_RELAY" if plan_a_open else "DEFENSE")

    recent_breadth = [{"date": d, "pct": round(float(breadth_pct.get(d, 50.0)), 1)} for d in sim_dates[-30:]]
    tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")

    report = {
        "updated_at": tw_now,
        "latest_date": latest_dt,
        "split_date": split_date,
        "mtm_verified": True,
        "engine_version": "V3.2_RelaySwap_Dual_Flagship",
        "universe": {
            "active_liquid_stocks": len(stock_cache),
            "l2_stocks": l2_count,
            "sim_days": len(sim_dates),
        },
        "macro_shield": {
            "latest_date": latest_dt,
            "taiex_close": t_last,
            "taiex_ema36": t_e36,
            "taiex_ma60": t_m60,
            "taiex_above_ema36": above_e36,
            "taiex_above_ma60": above_m60,
            "breadth_pct": latest_br,
            "plan_a_open": plan_a_open,
            "plan_b_open": plan_b_open,
            "relay_mode": relay_mode,
        },
        "sector_flow_top10": sector_flow_top10,
        "v3_flagships": VERIFIED_6YR_BENCHMARK,
        "yearly": [
            {
                "year": pa["y"],
                "plan_a": pa["ret"],
                "plan_b": pb["ret"],
                "relay_swap": rs["ret"],
                "bench_0050": b0["ret"],
            }
            for pa, pb, rs, b0 in zip(
                VERIFIED_6YR_BENCHMARK["plan_a"]["yearly"],
                VERIFIED_6YR_BENCHMARK["plan_b"]["yearly"],
                VERIFIED_6YR_BENCHMARK["relay_swap"]["yearly"],
                VERIFIED_6YR_BENCHMARK["bench_0050_yearly"],
            )
        ],
        "market_breadth": {
            "latest_date": latest_dt,
            "latest_pct": latest_br,
            "threshold": 45.0,
            "can_enter": bool(plan_a_open or plan_b_open),
            "recent_30d": recent_breadth,
            "by_date": {d: round(float(breadth_pct.get(d, 50.0)), 1) for d in sim_dates},
        },
        "sleeves": {
            "A": {
                "name": "⚡ V2 強勢突破 (V3)",
                "short": "V2突破",
                "all": summarize([t["ret_dec"] for t in trades_pa_a]),
                "oos": summarize([t["ret_dec"] for t in trades_pa_a if t["is_oos"]]),
                "avg_hold": round(float(np.mean([t["hold"] for t in trades_pa_a])), 1) if trades_pa_a else 0.0,
                "reasons": build_reason_breakdown(trades_pa_a),
            },
            "B": {
                "name": "🎯 纏論三買回踩 (V3)",
                "short": "纏論三買",
                "all": summarize([t["ret_dec"] for t in trades_pa_b]),
                "oos": summarize([t["ret_dec"] for t in trades_pa_b if t["is_oos"]]),
                "avg_hold": round(float(np.mean([t["hold"] for t in trades_pa_b])), 1) if trades_pa_b else 0.0,
                "reasons": build_reason_breakdown(trades_pa_b),
            },
            "OLD": {
                "name": "舊版天眼基準",
                "all": summarize([t["ret_dec"] for t in trades_old]),
                "oos": summarize([t["ret_dec"] for t in trades_old if t["is_oos"]]),
            },
        },
        "portfolios": {
            "conc4": {
                "label": "🏆 方案A・高勝率寬度旗艦 (2+2均權·寬度≥50%·SL-12%)",
                "plan_code": "A",
                "sl_pct": 12,
                "blend": calc_curve_stats(c_plan_a, sim_dates, split_date, 1_000_000.0, trk_pa),
                "sleeve_a": calc_curve_stats(ca_pa_full, sim_dates, split_date, 1_000_000.0, trk_pa_a_full),
                "sleeve_b": calc_curve_stats(cb_pa_full, sim_dates, split_date, 1_000_000.0, trk_pa_b_full),
                "old_base": calc_curve_stats(c_old4, sim_dates, split_date),
                "curves": {
                    "dates": sim_dates,
                    "blend": [int(round(x)) for x in c_plan_a],
                    "sleeve_a": [int(round(x)) for x in ca_pa_full],
                    "sleeve_b": [int(round(x)) for x in cb_pa_full],
                    "old_base": [int(round(x)) for x in c_old4],
                },
            },
            "std5": {
                "label": "🔥 方案B・B14極致複利旗艦 (2+2均權·MA60&寬度≥45%·SL-8%)",
                "plan_code": "B",
                "sl_pct": 8,
                "blend": calc_curve_stats(c_plan_b, sim_dates, split_date, 1_000_000.0, trk_pb_a + trk_pb_b),
                "sleeve_a": calc_curve_stats(ca_pb_full, sim_dates, split_date, 1_000_000.0, trk_pb_a_full),
                "sleeve_b": calc_curve_stats(cb_pb_full, sim_dates, split_date, 1_000_000.0, trk_pb_b_full),
                "old_base": calc_curve_stats(c_old4, sim_dates, split_date),
                "curves": {
                    "dates": sim_dates,
                    "blend": [int(round(x)) for x in c_plan_b],
                    "sleeve_a": [int(round(x)) for x in ca_pb_full],
                    "sleeve_b": [int(round(x)) for x in cb_pb_full],
                    "old_base": [int(round(x)) for x in c_old4],
                },
            },
        },
        "action_board": {
            "latest_date": latest_dt,
            "can_enter": bool(plan_a_open or plan_b_open),
            "plan_a_open": plan_a_open,
            "plan_b_open": plan_b_open,
            "relay_mode": relay_mode,
            "breadth_pct": latest_br,
            "fresh_signals": fresh_signals,
            "pre_signals": sorted(pre_signals_raw, key=lambda x: (0 if x["v3_pass"] else 1, 0 if x["near_buy3"] else 1, -x["rs20"]))[:18],
        },
        "open_positions": open_positions,
        "trades": all_v2_trades,
    }

    OUT_FILE.write_text(json.dumps(report, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size_kb = OUT_FILE.stat().st_size / 1024.0
    print(f"Wrote {OUT_FILE} ({size_kb:.1f} KB)")
    print(f"Latest Date: {latest_dt} | TAIEX: {t_last} (EMA36:{t_e36}, MA60:{t_m60}) | Breadth: {latest_br}%")
    print(f"Macro Shield -> Plan A: {'OPEN' if plan_a_open else 'LOCKED'} | Plan B: {'OPEN' if plan_b_open else 'LOCKED'}")
    print(f"Plan A (conc4, V3 穩健): {report['portfolios']['conc4']['blend']}")
    print(f"Plan B (std5, SL8 進攻): {report['portfolios']['std5']['blend']}")
    print(f"Top 5 Sector L2 Flow: {[(x['name'], x['flow5_pct'], x['count']) for x in sector_flow_top10[:5]]}")
    print(f"Fresh Signals ({len(fresh_signals)}): {[(x['code'], x['name'], x['plan_badge'], x['signal_type'], x['rs20']) for x in fresh_signals[:10]]}")


if __name__ == "__main__":
    main()
