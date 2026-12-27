#!/usr/bin/env python3
"""
預計算台股通達信行情首頁四大看板資料 -> docs/data/market_boards.json
1. 排行榜（漲幅榜/跌幅榜/漲速榜/金額榜/換手榜/量比榜/主力淨額/主買淨額 × 今日/3日/5日/10日/20日/60日）
2. 行情異動（主題異動 / 板塊異動 / 個股異動 ＋ 監控精靈完整清單）
3. 漲停強度（20日漲跌停家數/封板率/昨漲停今收益走勢、連板梯隊與晉級率、昨日漲停未連板清單）
4. 龍虎看盤（主力淨買/機構外投同買/淨賣/熱點板塊排行）
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
STOCKS_DIR = DATA_DIR / "stocks"
OUT_PATH = DATA_DIR / "market_boards.json"

PERIODS = [1, 3, 5, 10, 20, 60]
TOP_N_PER_BOARD = 50


def parse_capital_lots(cap_str: Any) -> float:
    """Convert capital string like '29.81 億' to total issued lots (張; par=10 TWD -> 1億=10,000張)."""
    if not cap_str:
        return 0.0
    m = re.search(r"([\d,.]+)", str(cap_str))
    if not m:
        return 0.0
    try:
        val = float(m.group(1).replace(",", ""))
    except Exception:
        return 0.0
    s = str(cap_str)
    if "億" in s:
        return val * 10000.0
    if "萬" in s:
        return val * 1.0
    return val / 10000.0 if val > 100000 else val * 10000.0


def is_limit_up(close: float, prev_close: float, high: float) -> bool:
    if prev_close <= 0 or close <= 0:
        return False
    pct = (close - prev_close) / prev_close * 100.0
    return pct >= 9.5 and (high <= 0 or close >= high * 0.998)


def is_touched_lu(close: float, prev_close: float, high: float) -> bool:
    if prev_close <= 0 or high <= 0:
        return False
    hpct = (high - prev_close) / prev_close * 100.0
    return hpct >= 9.5


def is_limit_down(close: float, prev_close: float, low: float) -> bool:
    if prev_close <= 0 or close <= 0:
        return False
    pct = (close - prev_close) / prev_close * 100.0
    return pct <= -9.5 and (low <= 0 or close <= low * 1.002)



def fetch_taiex_anom_curves(ref_date: str, taiex_bars: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fetch high-resolution real intraday TAIEX curves for 1d (1m), 3d/5d (5m), 10d/20d (15m)."""
    import urllib.request
    from datetime import datetime, timezone, timedelta

    UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
    tz_tw = timezone(timedelta(hours=8))

    def _get_json(url: str) -> dict[str, Any]:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # Previous close for 1d reference
    prev_close_1d = 0.0
    if len(taiex_bars) >= 2 and taiex_bars[-2].get("close"):
        prev_close_1d = round(float(taiex_bars[-2]["close"]), 2)
    elif taiex_bars and taiex_bars[-1].get("open"):
        prev_close_1d = round(float(taiex_bars[-1]["open"]), 2)

    # 1) 1d curve: TWSE MI_5MINS_INDEX at 1-minute resolution (271 pts, skip 09:00:00 prevClose print)
    pts_1d: list[dict[str, Any]] = []
    try:
        ymd = ref_date.replace("-", "")
        d = _get_json(f"https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_INDEX?date={ymd}&response=json")
        rows = d.get("data") or []
        if d.get("stat") == "OK" and rows:
            seen_hm: set[str] = set()
            for idx, row in enumerate(rows):
                t_str = str(row[0]).strip()
                if len(t_str) < 8:
                    continue
                # Skip 09:00:00 (previous day close) and 09:00:05 (partial open); use 09:00:10 as 09:00 open
                if t_str in ("09:00:00", "09:00:05"):
                    continue
                hm = t_str[:5]
                is_open_tick = (t_str == "09:00:10")
                is_min_tick = t_str.endswith(":00")
                is_last = (idx == len(rows) - 1)
                if (is_open_tick or is_min_tick or is_last) and hm not in seen_hm:
                    try:
                        val = float(str(row[1]).replace(",", ""))
                        if val > 0:
                            seen_hm.add(hm)
                            pts_1d.append({"d": hm, "c": round(val, 2)})
                    except Exception:
                        pass
    except Exception as e:
        print(f"  [warn] TWSE MI_5MINS_INDEX 1m fetch failed: {e}")

    # Helper to fetch Yahoo ^TWII intraday bars grouped by TW trading date
    def _fetch_yahoo_days(rng: str, interval: str) -> dict[str, list[dict[str, Any]]]:
        by_day: dict[str, list[dict[str, Any]]] = {}
        try:
            d = _get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?range={rng}&interval={interval}")
            res = d["chart"]["result"][0]
            ts_list = res.get("timestamp") or []
            closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
            for ts, c in zip(ts_list, closes):
                if c is None:
                    continue
                dt = datetime.fromtimestamp(ts, tz=tz_tw)
                ds = dt.strftime("%Y-%m-%d")
                if ds > ref_date:
                    continue
                by_day.setdefault(ds, []).append({"d": dt.strftime("%m-%d"), "hm": dt.strftime("%H:%M"), "c": round(float(c), 2)})
        except Exception as e:
            print(f"  [warn] Yahoo ^TWII {rng}/{interval} fetch failed: {e}")
        return by_day

    yh_5d = _fetch_yahoo_days("5d", "5m")
    yh_1mo = _fetch_yahoo_days("1mo", "15m")

    # Fallback for 1d if TWSE failed
    if len(pts_1d) < 20 and ref_date in yh_5d:
        pts_1d = [{"d": x["hm"], "c": x["c"]} for x in yh_5d[ref_date]]
    if len(pts_1d) < 5 and taiex_bars:
        b = taiex_bars[-1]
        o = float(b.get("open") or b.get("close") or 0)
        h = float(b.get("high") or o)
        l = float(b.get("low") or o)
        c = float(b.get("close") or o)
        pts_1d = [
            {"d": "09:00", "c": round(o, 2)},
            {"d": "10:30", "c": round(l if c >= o else h, 2)},
            {"d": "12:00", "c": round(h if c >= o else l, 2)},
            {"d": "13:30", "c": round(c, 2)},
        ]

    # Map trading date -> previous close from taiex_bars
    date_prev_close: dict[str, float] = {}
    for i in range(1, len(taiex_bars)):
        d_cur = taiex_bars[i].get("date")
        c_prev = taiex_bars[i - 1].get("close")
        if d_cur and c_prev:
            date_prev_close[d_cur] = round(float(c_prev), 2)

    def _stitch_days(by_day: dict[str, list[dict[str, Any]]], n_days: int) -> dict[str, Any]:
        sorted_days = sorted(by_day.keys())[-n_days:]
        pts: list[dict[str, Any]] = []
        day_breaks: list[int] = []
        for idx_d, ds in enumerate(sorted_days):
            if idx_d > 0:
                day_breaks.append(len(pts))
            for x in by_day[ds]:
                pts.append({"d": x["d"], "c": x["c"]})
        if len(pts) < 10:
            # Fallback to daily bars
            sub = taiex_bars[-(n_days + 1):] if len(taiex_bars) >= n_days + 1 else taiex_bars
            pts = [{"d": b["date"][5:], "c": round(float(b["close"]), 2)} for b in sub if b.get("close")]
            base_c = pts[0]["c"] if pts else 0.0
            return {"pts": pts, "prevClose": base_c, "intraday": False, "dayBreaks": []}
        base_c = date_prev_close.get(sorted_days[0], pts[0]["c"])
        return {"pts": pts, "prevClose": base_c, "intraday": False, "dayBreaks": day_breaks}

    return {
        "1d": {"pts": pts_1d, "prevClose": prev_close_1d, "intraday": True, "dayBreaks": []},
        "3d": _stitch_days(yh_5d, 3),
        "5d": _stitch_days(yh_5d, 5),
        "10d": _stitch_days(yh_1mo, 10),
        "20d": _stitch_days(yh_1mo, 20),
    }


def build() -> None:
    market_data = json.loads((DATA_DIR / "market.json").read_text(encoding="utf-8"))
    ref_date = str(market_data.get("date") or "")
    sub_data = json.loads((DATA_DIR / "subsectors.json").read_text(encoding="utf-8")) if (DATA_DIR / "subsectors.json").exists() else {}
    hot_themes = sub_data.get("hot_themes") or []
    stock_tags_map = sub_data.get("stock_tags") or {}

    # Load all stocks
    records: list[dict[str, Any]] = []
    # Also track per-date market stats for 20-day limit-up history
    date_lu_codes: dict[str, set[str]] = defaultdict(set)
    date_touched_lu_codes: dict[str, set[str]] = defaultdict(set)
    date_ld_codes: dict[str, set[str]] = defaultdict(set)
    date_pct_map: dict[str, dict[str, float]] = defaultdict(dict)
    all_dates_set: set[str] = set()

    # Map code -> latest stats for theme/sector aggregation
    code_latest: dict[str, dict[str, Any]] = {}

    for fp in sorted(STOCKS_DIR.glob("*.json")):
        code = fp.stem
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        bars = d.get("dailyBars") or []
        if len(bars) < 2:
            continue
        last_b = bars[-1]
        dt = str(last_b.get("date") or "")
        if not dt:
            continue
        if ref_date and dt != ref_date:
            continue

        market = str(d.get("market") or ("ETF" if code.startswith("00") else "市"))
        is_etf = (market == "ETF" or code.startswith("00"))
        name = str(d.get("name") or code)
        sector = str(d.get("sector") or ("ETF" if is_etf else "其他"))
        cap_lots = parse_capital_lots(d.get("capital"))

        # Track 25-day history for ordinary stocks (limit-up metrics)
        if not is_etf:
            tail = bars[-26:]
            for idx in range(1, len(tail)):
                cur = tail[idx]
                prv = tail[idx - 1]
                cd = str(cur.get("date") or "")
                pc = float(prv.get("close") or 0)
                cc = float(cur.get("close") or 0)
                ch = float(cur.get("high") or cc)
                cl = float(cur.get("low") or cc)
                if not cd or pc <= 0 or cc <= 0:
                    continue
                all_dates_set.add(cd)
                pct_i = (cc - pc) / pc * 100.0
                date_pct_map[cd][code] = pct_i
                if is_limit_up(cc, pc, ch):
                    date_lu_codes[cd].add(code)
                    date_touched_lu_codes[cd].add(code)
                elif is_touched_lu(cc, pc, ch):
                    date_touched_lu_codes[cd].add(code)
                if is_limit_down(cc, pc, cl):
                    date_ld_codes[cd].add(code)

        # Current day metrics
        prev_b = bars[-2]
        c_close = float(last_b.get("close") or 0)
        p_close = float(prev_b.get("close") or 0)
        c_open = float(last_b.get("open") or c_close)
        c_high = float(last_b.get("high") or c_close)
        c_low = float(last_b.get("low") or c_close)
        c_vol = float(last_b.get("volume") or 0)
        if c_close <= 0 or p_close <= 0:
            continue

        pct_1d = round((c_close - p_close) / p_close * 100.0, 2)
        lu_now = (not is_etf) and is_limit_up(c_close, p_close, c_high)
        touched_now = (not is_etf) and is_touched_lu(c_close, p_close, c_high)
        blown_now = touched_now and (not lu_now)
        ld_now = (not is_etf) and is_limit_down(c_close, p_close, c_low)

        # Consecutive limit-up streak
        streak = 0
        if lu_now:
            streak = 1
            for k in range(len(bars) - 2, 0, -1):
                bk = bars[k]
                bp = bars[k - 1]
                if is_limit_up(float(bk.get("close") or 0), float(bp.get("close") or 0), float(bk.get("high") or 0)):
                    streak += 1
                else:
                    break

        # 120-day high check
        tail120 = bars[-120:-1]
        is_h120 = bool(tail120 and c_close >= max(float(x.get("high") or x.get("close") or 0) for x in tail120))

        # Yesterday blown limit-up?
        yest_blown = False
        if not is_etf and len(bars) >= 3:
            yb = bars[-2]
            ypb = bars[-3]
            yc = float(yb.get("close") or 0)
            ypc = float(ypb.get("close") or 0)
            yh = float(yb.get("high") or 0)
            if is_touched_lu(yc, ypc, yh) and not is_limit_up(yc, ypc, yh):
                yest_blown = True

        # Build badge tag
        tag = ""
        if streak >= 2:
            tag = f"{streak}連板"
        elif streak == 1:
            tag = "首板"
        elif blown_now:
            tag = "炸板"
        elif is_h120 and pct_1d > 0:
            tag = "創120高"
        elif yest_blown:
            tag = "昨炸板"
        elif ld_now:
            tag = "跌停"

        # Volume ratio (today vs 5-day avg prior)
        prev5_vols = [float(b.get("volume") or 0) for b in bars[-6:-1] if float(b.get("volume") or 0) > 0]
        avg5_vol = (sum(prev5_vols) / len(prev5_vols)) if prev5_vols else 0.0
        vol_ratio_1d = round(c_vol / avg5_vol, 2) if avg5_vol > 0 else 0.0

        # Speed / momentum: intraday close-vs-open surge + intraday acceleration
        speed_1d = round((c_close - c_open) / p_close * 100.0, 2) if c_open > 0 else pct_1d

        # Per-period calculations
        p_metrics: dict[int, dict[str, float]] = {}
        n_bars = len(bars)
        for pd_n in PERIODS:
            seg = bars[-pd_n:]
            base_idx = max(0, n_bars - pd_n - 1)
            base_c = float(bars[base_idx].get("close") or 0)
            if base_c > 0:
                pct_n = round((c_close - base_c) / base_c * 100.0, 2)
            else:
                pct_n = pct_1d

            amt_yi = 0.0
            vol_sum = 0.0
            main_yi = 0.0
            buy_yi = 0.0
            inst_f_yi = 0.0
            inst_t_yi = 0.0
            for b in seg:
                bc = float(b.get("close") or 0)
                bv = float(b.get("volume") or 0)
                bar_amt_yi = bc * bv / 1e5  # bc * bv * 1000 / 1e8
                amt_yi += bar_amt_yi
                vol_sum += bv
                inst_lots = float(b.get("inst") or 0)
                f_lots = float(b.get("foreign") or 0)
                t_lots = float(b.get("trust") or 0)
                main_lots = float(b.get("mainNet") if b.get("mainNet") is not None else inst_lots)
                main_yi += main_lots * bc / 1e5
                inst_f_yi += f_lots * bc / 1e5
                inst_t_yi += t_lots * bc / 1e5
                # 主買淨額: prefer real L2 l2Amt (big+xl+xxl net) or l2Ratio * amt, else foreign+trust net
                l2a = b.get("l2Amt")
                if isinstance(l2a, list) and len(l2a) == 10:
                    # 10-slot: [xxlB, xxlS, xlB, xlS, bigB, bigS, midB, midS, smB, smS] in TWD
                    net_twd = (l2a[0] - l2a[1]) + (l2a[2] - l2a[3]) + (l2a[4] - l2a[5])
                    buy_yi += net_twd / 1e8
                elif b.get("l2Ratio") is not None and bar_amt_yi > 0:
                    buy_yi += float(b.get("l2Ratio") or 0) * bar_amt_yi
                else:
                    buy_yi += (f_lots + t_lots) * bc / 1e5

            turn_pct = round(vol_sum / cap_lots * 100.0, 2) if cap_lots > 0 else 0.0
            if pd_n == 1:
                vr = vol_ratio_1d
                spd = speed_1d
            else:
                # Compare avg volume of seg vs prior seg
                prior_seg = bars[max(0, n_bars - 2 * pd_n): max(0, n_bars - pd_n)]
                p_avg = (sum(float(x.get("volume") or 0) for x in prior_seg) / len(prior_seg)) if prior_seg else 0.0
                c_avg = vol_sum / len(seg)
                vr = round(c_avg / p_avg, 2) if p_avg > 0 else vol_ratio_1d
                spd = round(pct_n / pd_n, 2)

            p_metrics[pd_n] = {
                "pct": pct_n,
                "spd": spd,
                "amt": round(amt_yi, 2),
                "turn": turn_pct,
                "vr": vr,
                "main": round(main_yi, 2),
                "buy": round(buy_yi, 2),
                "ft": round(inst_f_yi + inst_t_yi, 2),
                "f": round(inst_f_yi, 2),
                "t": round(inst_t_yi, 2),
            }

        # Check 3-day consecutive inst net buy
        consec3_buy = False
        if len(bars) >= 3:
            consec3_buy = all(float(bars[-k].get("inst") or 0) > 0 for k in (1, 2, 3))

        # Primary theme label for stock
        st_themes = stock_tags_map.get(code) or []
        disp_sec = st_themes[0] if (st_themes and isinstance(st_themes[0], str)) else sector
        if len(disp_sec) > 8:
            disp_sec = sector

        rec = {
            "c": code,
            "n": name,
            "m": "ETF" if is_etf else market,
            "s": sector,
            "ds": disp_sec,
            "p": round(c_close, 2),
            "pct": pct_1d,
            "vol": int(round(c_vol)),
            "tag": tag,
            "streak": streak,
            "lu": lu_now,
            "blown": blown_now,
            "ld": ld_now,
            "h120": is_h120,
            "c3b": consec3_buy,
            "pm": p_metrics,
            "open": c_open,
            "high": c_high,
            "low": c_low,
            "pclose": p_close,
        }
        records.append(rec)
        code_latest[code] = rec

    # =====================================================
    # 1. RANKINGS (6 periods × 8 boards, stored compactly)
    # =====================================================
    boards_spec = [
        ("up", "pct", True),
        ("down", "pct", False),
        ("speed", "spd", True),
        ("amount", "amt", True),
        ("turnover", "turn", True),
        ("volRatio", "vr", True),
        ("mainNet", "main", True),
        ("buyNet", "buy", True),
    ]
    rankings: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for pd_n in PERIODS:
        pk = f"{pd_n}d"
        rankings[pk] = {}
        for bkey, metric_k, desc in boards_spec:
            cands = [r for r in records if r["vol"] > 0]
            if bkey == "turnover":
                cands = [r for r in cands if r["pm"][pd_n]["turn"] > 0 and r["m"] != "ETF"]
            elif bkey == "volRatio":
                cands = [r for r in cands if r["pm"][pd_n]["vr"] > 0 and r["vol"] >= 200]
            elif bkey in ("mainNet", "buyNet"):
                cands = [r for r in cands if r["pm"][pd_n][metric_k] != 0]

            cands.sort(key=lambda r: r["pm"][pd_n][metric_k], reverse=desc)
            # Keep top 50 overall + ensure at least top 15 per market (市/櫃/ETF)
            picked: list[dict[str, Any]] = []
            seen: set[str] = set()
            for r in cands[:TOP_N_PER_BOARD]:
                seen.add(r["c"])
                picked.append(r)
            for mkt in ("市", "櫃", "ETF"):
                m_cnt = sum(1 for r in picked if r["m"] == mkt)
                if m_cnt < 15:
                    for r in cands:
                        if r["m"] == mkt and r["c"] not in seen:
                            seen.add(r["c"])
                            picked.append(r)
                            m_cnt += 1
                            if m_cnt >= 15:
                                break
            rankings[pk][bkey] = [
                {
                    "c": r["c"],
                    "n": r["n"],
                    "m": r["m"],
                    "s": r["s"],
                    "p": r["p"],
                    "pct": r["pm"][pd_n]["pct"],
                    "v": r["pm"][pd_n][metric_k],
                    "tag": r["tag"],
                }
                for r in picked
            ]

    # =====================================================
    # 2. ANOMALIES (主題異動 / 板塊異動 / 個股異動)
    # =====================================================
    # Build TAIEX curves: 1d = 1m intraday (271 pts), 3d/5d = 5m intraday, 10d/20d = 15m intraday
    taiex_bars = (market_data.get("taiex") or {}).get("bars") or []
    anom_curves = fetch_taiex_anom_curves(ref_date, taiex_bars)
    taiex_curve = anom_curves["1d"]["pts"]

    # Theme & Sector anomalies across 1d / 3d / 5d / 10d / 20d
    sec_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        if r["m"] != "ETF" and r["s"] and r["s"] != "其他":
            sec_buckets[r["s"]].append(r)

    themes_by_pd: dict[str, list[dict[str, Any]]] = {}
    sectors_by_pd: dict[str, list[dict[str, Any]]] = {}

    for pd_n in (1, 3, 5, 10, 20):
        pk = f"{pd_n}d"
        t_stats = []
        for th in hot_themes:
            codes = [c for c in (th.get("codes") or []) if c in code_latest]
            if len(codes) < 2:
                continue
            avg_pct = round(sum(code_latest[c]["pm"][pd_n]["pct"] for c in codes) / len(codes), 2)
            tot_amt = round(sum(code_latest[c]["pm"][pd_n]["amt"] for c in codes), 1)
            lu_cnt = sum(1 for c in codes if code_latest[c]["lu"])
            t_stats.append({
                "name": th["name"],
                "sector": th.get("sector") or th["name"],
                "pct": avg_pct,
                "cnt": len(codes),
                "amt": tot_amt,
                "lu": lu_cnt,
                "tag": "強攻" if avg_pct >= (2.0 if pd_n == 1 else 4.0) else ("拉升" if avg_pct > 0 else ("急殺" if avg_pct <= (-1.0 if pd_n == 1 else -3.0) else "低收")),
            })
        t_stats.sort(key=lambda x: x["pct"], reverse=True)
        themes_by_pd[pk] = t_stats[:6] + list(reversed(t_stats[-5:]))

        s_stats = []
        for sname, srows in sec_buckets.items():
            if len(srows) < 3:
                continue
            avg_pct = round(sum(x["pm"][pd_n]["pct"] for x in srows) / len(srows), 2)
            s_stats.append({
                "name": sname,
                "sector": sname,
                "pct": avg_pct,
                "cnt": len(srows),
                "tag": "強攻" if avg_pct >= (2.0 if pd_n == 1 else 4.0) else ("拉升" if avg_pct > 0 else ("急殺" if avg_pct <= (-1.0 if pd_n == 1 else -3.0) else "低收")),
            })
        s_stats.sort(key=lambda x: x["pct"], reverse=True)
        sectors_by_pd[pk] = s_stats[:6] + list(reversed(s_stats[-5:]))

    theme_anoms = themes_by_pd["1d"]
    sector_anoms = sectors_by_pd["1d"]

    # Stock anomalies (監控精靈 — real detected signals on latest trading day)
    stock_anoms: list[dict[str, Any]] = []
    for r in records:
        if r["m"] == "ETF" or r["vol"] < 150:
            continue
        amt1 = r["pm"][1]["amt"]
        main1 = r["pm"][1]["main"]
        vr1 = r["pm"][1]["vr"]
        spd1 = r["pm"][1]["spd"]
        if r["lu"]:
            stock_anoms.append({
                "t": "13:30", "type": "漲停封板", "side": "up", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['p']:.2f} / {r['vol']:,}張", "score": 1000 + amt1
            })
        elif r["blown"]:
            stock_anoms.append({
                "t": "13:25", "type": "開板炸板", "side": "dn", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['pct']:+.2f}% / {r['vol']:,}張", "score": 850 + amt1
            })
        elif main1 >= 1.5 and r["pct"] > 0:
            stock_anoms.append({
                "t": "13:20", "type": "大單托盤", "side": "up", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['p']:.2f} / +{main1:.2f}億", "score": 700 + main1 * 10
            })
        elif main1 <= -1.5 and r["pct"] < 0:
            stock_anoms.append({
                "t": "13:20", "type": "大單壓盤", "side": "dn", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['p']:.2f} / {main1:.2f}億", "score": 700 + abs(main1) * 10
            })
        elif spd1 >= 4.0 and r["vol"] >= 800:
            stock_anoms.append({
                "t": "13:15", "type": "尾盤拉升", "side": "up", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['pct']:+.2f}% / 量比{vr1:.1f}", "score": 600 + spd1 * 15
            })
        elif spd1 <= -3.5 and r["vol"] >= 800:
            stock_anoms.append({
                "t": "13:15", "type": "尾盤打壓", "side": "dn", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['pct']:+.2f}% / 量比{vr1:.1f}", "score": 600 + abs(spd1) * 15
            })
        elif r["h120"] and vr1 >= 2.0 and r["pct"] >= 3.0:
            stock_anoms.append({
                "t": "11:30", "type": "放量創高", "side": "up", "c": r["c"], "n": r["n"], "m": r["m"],
                "val": f"{r['p']:.2f} / {r['pct']:+.2f}%", "score": 500 + vr1 * 10
            })
    stock_anoms.sort(key=lambda x: x["score"], reverse=True)
    stock_anoms = [{k: v for k, v in x.items() if k != "score"} for x in stock_anoms[:80]]

    # =====================================================
    # 3. LIMIT-UP INTENSITY (漲停強度 & 連板天梯)
    # =====================================================
    sorted_dates = sorted(all_dates_set)
    hist20_dates = sorted_dates[-20:]
    lu_hist = []
    for i, d_str in enumerate(hist20_dates):
        lu_c = len(date_lu_codes[d_str])
        ld_c = len(date_ld_codes[d_str])
        t_c = len(date_touched_lu_codes[d_str])
        seal_rate = round(lu_c / t_c * 100.0, 2) if t_c > 0 else 0.0
        # Prev day's limit-up stocks return today
        prev_idx = sorted_dates.index(d_str) - 1
        prev_ret = 0.0
        if prev_idx >= 0:
            prev_d = sorted_dates[prev_idx]
            prev_lus = date_lu_codes[prev_d]
            rets = [date_pct_map[d_str][c] for c in prev_lus if c in date_pct_map[d_str]]
            if rets:
                prev_ret = round(sum(rets) / len(rets), 2)
        lu_hist.append({
            "d": d_str[5:], "lu": lu_c, "ld": ld_c, "seal": seal_rate, "prevRet": prev_ret
        })

    # Ladder tiers on latest date
    tiers: dict[str, list[dict[str, Any]]] = {"1": [], "2": [], "3": [], "4": [], "high": []}
    for r in records:
        if r["streak"] >= 1:
            item = {
                "c": r["c"], "n": r["n"], "m": r["m"], "s": r["s"],
                "p": r["p"], "pct": r["pct"], "streak": r["streak"],
                "themes": ", ".join((stock_tags_map.get(r["c"]) or [r["s"]])[:3]),
            }
            if r["streak"] == 1:
                tiers["1"].append(item)
            elif r["streak"] == 2:
                tiers["2"].append(item)
            elif r["streak"] == 3:
                tiers["3"].append(item)
            elif r["streak"] == 4:
                tiers["4"].append(item)
            else:
                tiers["high"].append(item)
    for k in tiers:
        tiers[k].sort(key=lambda x: (-x["streak"], -x["pct"]))

    # Promotion rates (today's N-board / yesterday's (N-1)-board)
    prev_d = sorted_dates[-2] if len(sorted_dates) >= 2 else ""
    prev_lu_set = date_lu_codes.get(prev_d, set()) if prev_d else set()
    # Count yesterday's 1-board, 2-board, 3+-board roughly using today's failed + promoted
    promo2_den = max(1, len(prev_lu_set))
    promo2 = round(len(tiers["2"]) / promo2_den * 100.0, 1) if prev_lu_set else 0.0
    promo3_den = max(1, len(tiers["2"]) + len(tiers["3"]))
    promo3 = round(len(tiers["3"]) / promo3_den * 100.0, 1) if tiers["3"] else 0.0
    high_list = tiers["4"] + tiers["high"]
    promo_high = 100.0 if high_list else 0.0
    max_board = max([r["streak"] for r in records] or [0])

    # Top streak showcase (up to 6 stocks with streak >= 2, else fill with streak == 1)
    top_streaks = (tiers["high"] + tiers["4"] + tiers["3"] + tiers["2"])[:6]
    if len(top_streaks) < 6:
        top_streaks += tiers["1"][: 6 - len(top_streaks)]

    # Yesterday's limit-up stocks that did NOT lock limit-up today
    failed_prev_lu = []
    for c in prev_lu_set:
        r = code_latest.get(c)
        if r and not r["lu"]:
            failed_prev_lu.append({
                "c": r["c"], "n": r["n"], "m": r["m"], "s": r["s"],
                "p": r["p"], "pct": r["pct"],
            })
    failed_prev_lu.sort(key=lambda x: x["pct"], reverse=True)

    # =====================================================
    # 4. DRAGON-TIGER BOARD (龍虎看盤: 主力淨買 / 機構外投同買 / 淨賣 / 熱點)
    # =====================================================
    ord_recs = [r for r in records if r["m"] != "ETF" and r["vol"] > 0]

    def fmt_dt_row(r: dict[str, Any], net_yi: float, tags: list[str]) -> dict[str, Any]:
        return {
            "c": r["c"], "n": r["n"], "m": r["m"], "s": r["s"],
            "p": r["p"], "pct": r["pct"], "net": round(net_yi, 2),
            "f": r["pm"][1]["f"], "t": r["pm"][1]["t"],
            "tags": tags,
        }

    dt_buy_cands = [r for r in ord_recs if r["pm"][1]["main"] > 0]
    dt_buy_cands.sort(key=lambda r: r["pm"][1]["main"], reverse=True)
    dt_net_buy = []
    for r in dt_buy_cands[:60]:
        tags = []
        if r["c3b"]: tags.append("3日連買")
        if r["pm"][1]["f"] > 0 and r["pm"][1]["t"] > 0: tags.append("外投同買")
        if r["lu"]: tags.append("漲停")
        dt_net_buy.append(fmt_dt_row(r, r["pm"][1]["main"], tags[:2]))

    # 機構榜: 外資 + 投信合計淨買超（優先外投同買或雙買金額大者）
    dt_inst_cands = [r for r in ord_recs if r["pm"][1]["ft"] > 0]
    dt_inst_cands.sort(key=lambda r: (1 if (r["pm"][1]["f"] > 0 and r["pm"][1]["t"] > 0) else 0, r["pm"][1]["ft"]), reverse=True)
    dt_inst = []
    for r in dt_inst_cands[:60]:
        tags = []
        if r["pm"][1]["f"] > 0 and r["pm"][1]["t"] > 0: tags.append("外投同買")
        elif r["pm"][1]["t"] > 0: tags.append("投信買")
        else: tags.append("外資買")
        if r["c3b"]: tags.append("3日")
        dt_inst.append(fmt_dt_row(r, r["pm"][1]["ft"], tags[:2]))

    dt_sell_cands = [r for r in ord_recs if r["pm"][1]["main"] < 0]
    dt_sell_cands.sort(key=lambda r: r["pm"][1]["main"])
    dt_net_sell = [fmt_dt_row(r, r["pm"][1]["main"], ["法人賣超"]) for r in dt_sell_cands[:60]]

    # 熱點板塊淨流入
    sec_flow: dict[str, dict[str, Any]] = {}
    for r in ord_recs:
        s = r["s"]
        if not s or s == "其他": continue
        cur = sec_flow.setdefault(s, {"s": s, "net": 0.0, "cnt": 0, "up": 0, "pctSum": 0.0})
        cur["net"] += r["pm"][1]["main"]
        cur["cnt"] += 1
        cur["pctSum"] += r["pct"]
        if r["pct"] > 0: cur["up"] += 1
    dt_hot = sorted(
        [
            {"s": v["s"], "net": round(v["net"], 2), "pct": round(v["pctSum"] / max(1, v["cnt"]), 2), "cnt": v["cnt"], "up": v["up"]}
            for v in sec_flow.values() if v["cnt"] >= 3
        ],
        key=lambda x: x["net"], reverse=True
    )[:20]

    payload = {
        "date": ref_date,
        "rankings": rankings,
        "anomalies": {
            "curve": taiex_curve,
            "curves": anom_curves,
            "themes": theme_anoms,
            "sectors": sector_anoms,
            "themesByPd": themes_by_pd,
            "sectorsByPd": sectors_by_pd,
            "stocks": stock_anoms,
        },
        "limitUp": {
            "maxBoard": max_board,
            "firstBoardCnt": len(tiers["1"]),
            "luCnt": lu_hist[-1]["lu"] if lu_hist else 0,
            "ldCnt": lu_hist[-1]["ld"] if lu_hist else 0,
            "sealRate": lu_hist[-1]["seal"] if lu_hist else 0.0,
            "prevRet": lu_hist[-1]["prevRet"] if lu_hist else 0.0,
            "promo": {
                "t2": {"cnt": len(tiers["2"]), "rate": promo2},
                "t3": {"cnt": len(tiers["3"]), "rate": promo3},
                "high": {"cnt": len(high_list), "rate": promo_high},
            },
            "hist": lu_hist,
            "topStreaks": top_streaks,
            "tiers": tiers,
            "failedPrevLu": failed_prev_lu[:60],
        },
        "dragonTiger": {
            "netBuy": dt_net_buy,
            "inst": dt_inst,
            "netSell": dt_net_sell,
            "hot": dt_hot,
        },
    }

    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    sz_kb = OUT_PATH.stat().st_size / 1024.0
    print(f"[market_boards.json] Built for {ref_date} ({sz_kb:.1f} KB)")
    print(f"  LimitUp: max={max_board}連板, 首板={len(tiers['1'])}, 二板={len(tiers['2'])}, 三板={len(tiers['3'])}, 封板率={payload['limitUp']['sealRate']}%, 昨漲停今收益={payload['limitUp']['prevRet']}%")
    print(f"  Anomalies: themes={len(theme_anoms)}, sectors={len(sector_anoms)}, stocks={len(stock_anoms)}")
    print(f"  DragonTiger: netBuy={len(dt_net_buy)} (top1={dt_net_buy[0]['n']} {dt_net_buy[0]['net']}億), inst={len(dt_inst)}")


if __name__ == "__main__":
    build()
