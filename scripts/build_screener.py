#!/usr/bin/env python3
"""
全市場盤後預計算腳本：
1. 產生 docs/data/screener.json（全市場真實日 K 維加斯三方案訊號 + 已補齊天眼個股指標）
2. 同步最新 TWSE OpenAPI 重大訊息與除權息至 docs/data/events_news.json
3. 校正 docs/data/market.json 日期（若 Yahoo ^TWII 落後台股真實交易日）
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
from pathlib import Path
from typing import Any
import urllib.request

TW_TZ = dt.timezone(dt.timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "docs" / "data"
STOCKS_DIR = DATA_DIR / "stocks"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def roc_to_iso(s: str) -> str:
    s = re.sub(r"[^0-9]", "", str(s or ""))
    if len(s) == 7:
        y = int(s[:3]) + 1911
        return f"{y:04d}-{s[3:5]}-{s[5:7]}"
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_json_url(url: str, timeout: int = 25) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def sync_events_news() -> bool:
    """從證交所 OpenAPI 抓取最新全市場重大訊息與除權息預告，寫入 docs/data/events_news.json。"""
    try:
        ann_raw = fetch_json_url("https://openapi.twse.com.tw/v1/opendata/t187ap04_L")
        exd_raw = fetch_json_url("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL")
    except Exception as e:
        print(f"[events_news] 抓取 TWSE OpenAPI 失敗: {e}")
        return False

    latest_list: list[dict[str, Any]] = []
    by_code: dict[str, list[dict[str, Any]]] = {}
    max_date = ""

    if isinstance(ann_raw, list):
        for row in ann_raw:
            if not isinstance(row, dict):
                continue
            code = str(row.get("公司代號") or "").strip()
            name = str(row.get("公司名稱") or "").strip()
            title = str(row.get("主旨 ") or row.get("主旨") or "").strip()
            clause = str(row.get("符合條款") or "").strip()
            d_iso = roc_to_iso(row.get("發言日期") or row.get("事實發生日") or row.get("出表日期") or "")
            if d_iso > max_date:
                max_date = d_iso
            if not code or not title:
                continue
            item = {
                "code": code,
                "name": name,
                "date": d_iso,
                "title": title,
                "clause": clause,
            }
            latest_list.append(item)
            by_code.setdefault(code, []).append(item)

    latest_list.sort(key=lambda x: x.get("date", ""), reverse=True)
    for k in by_code:
        by_code[k].sort(key=lambda x: x.get("date", ""), reverse=True)

    ex_by_code: dict[str, list[dict[str, Any]]] = {}
    ex_total = 0
    if isinstance(exd_raw, list):
        for row in exd_raw:
            if not isinstance(row, dict):
                continue
            code = str(row.get("Code") or "").strip()
            name = str(row.get("Name") or "").strip()
            d_iso = roc_to_iso(row.get("Date") or "")
            kind = str(row.get("Exdividend") or "").strip()
            if not code or not d_iso:
                continue
            try:
                cash = float(str(row.get("CashDividend") or "0").replace(",", "").strip() or 0)
            except Exception:
                cash = 0.0
            try:
                stock_div = float(str(row.get("StockDividendRatio") or "0").replace(",", "").strip() or 0)
            except Exception:
                stock_div = 0.0
            parts = []
            if cash > 0:
                parts.append(f"現股息{cash:g}")
            if stock_div > 0:
                parts.append(f"股利{stock_div:g}")
            label = f"除{kind}" if kind else "除權息"
            title = f"{label} ({'、'.join(parts)})" if parts else label
            ex_by_code.setdefault(code, []).append({
                "code": code,
                "name": name,
                "date": d_iso,
                "kind": kind,
                "cashDividend": cash,
                "stockDividend": stock_div,
                "title": title,
            })
            ex_total += 1

    now_tw = dt.datetime.now(TW_TZ)
    payload = {
        "date": max_date or now_tw.strftime("%Y-%m-%d"),
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "TWSE OpenAPI",
        "counts": {
            "announcements": len(latest_list),
            "exDividends": ex_total,
        },
        "latestAnnouncements": latest_list[:60],
        "announcements": by_code,
        "exDividends": ex_by_code,
    }
    (DATA_DIR / "events_news.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"[events_news] 更新完成: date={payload['date']}, announcements={len(latest_list)}, exDividends={ex_total}")
    return True


def compute_ema_frac(arr: list[float], period: float) -> list[float]:
    if not arr:
        return []
    k = 2.0 / (period + 1.0)
    out = [arr[0]]
    prev = arr[0]
    for i in range(1, len(arr)):
        prev = arr[i] * k + prev * (1.0 - k)
        out.append(prev)
    return out


def compute_ma(arr: list[float], period: int) -> list[float | None]:
    n = len(arr)
    out: list[float | None] = [None] * n
    s = 0.0
    for i, v in enumerate(arr):
        s += v
        if i >= period:
            s -= arr[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def compute_vegas_recent(bars: list[dict[str, Any]], lookback: int = 10) -> list[dict[str, Any]]:
    """與前端 computeVegasSignals 完全一致的維加斯三方案掃描，回傳近 lookback 日內的最新訊號。"""
    if len(bars) < 40:
        return []
    # 取最近 720 根讓 EMA576 充分收斂，同時大幅加速
    sub = bars[-720:]
    n = len(sub)
    C = [float(b.get("close") or 0) for b in sub]
    O = [float(b.get("open") or C[i]) for i, b in enumerate(sub)]
    H = [float(b.get("high") or C[i]) for i, b in enumerate(sub)]
    L = [float(b.get("low") or C[i]) for i, b in enumerate(sub)]
    V = [float(b.get("volume") or 0) for b in sub]
    if C[-1] <= 0:
        return []

    e12 = compute_ema_frac(C, 12)
    e36 = compute_ema_frac(C, 36)
    e425 = compute_ema_frac(C, 42.5)
    e144 = compute_ema_frac(C, 144)
    e169 = compute_ema_frac(C, 169)
    e576 = compute_ema_frac(C, 576)
    ma5V = compute_ma(V, 5)

    mFast = compute_ema_frac(C, 10)
    mSlow = compute_ema_frac(C, 20)
    dif = [mFast[i] - mSlow[i] for i in range(n)]
    dea = compute_ema_frac(dif, 7)
    osc = [(dif[i] - dea[i]) * 2.0 for i in range(n)]

    K = [50.0] * n
    D = [50.0] * n
    kp, dp = 50.0, 50.0
    for i in range(n):
        j0 = max(0, i - 8)
        lo = min(L[j0 : i + 1])
        hi = max(H[j0 : i + 1])
        rsv = 50.0 if hi == lo else ((C[i] - lo) / (hi - lo)) * 100.0
        kp = (2.0 / 3.0) * kp + (1.0 / 3.0) * rsv
        dp = (2.0 / 3.0) * dp + (1.0 / 3.0) * kp
        K[i] = kp
        D[i] = dp

    bollMid = compute_ma(C, 20)
    bollUp: list[float | None] = [None] * n
    bollLo: list[float | None] = [None] * n
    for i in range(19, n):
        m = bollMid[i]
        if m is None:
            continue
        var = sum((C[j] - m) ** 2 for j in range(i - 19, i + 1)) / 20.0
        sd = math.sqrt(var)
        bollUp[i] = m + 2.0 * sd
        bollLo[i] = m - 2.0 * sd

    botFrac = [False] * n
    topFrac = [False] * n
    for i in range(3, n):
        if L[i - 1] < L[i - 2] and L[i - 1] < L[i] and H[i - 1] < H[i - 2] and H[i - 1] < H[i]:
            botFrac[i] = True
        if H[i - 1] > H[i - 2] and H[i - 1] > H[i] and L[i - 1] > L[i - 2] and L[i - 1] > L[i]:
            topFrac[i] = True

    min_idx = max(25, n - lookback)
    out: list[dict[str, Any]] = []

    for sid in ("v21", "v4l", "v4r"):
        lastBuy = -99
        lastSell = -99
        recent_sigs: list[dict[str, Any]] = []
        for i in range(25, n):
            c, o, h, l, v = C[i], O[i], H[i], L[i], V[i]
            mv = ma5V[i] or v or 1.0
            vr = v / mv
            bUp = bollUp[i] if bollUp[i] is not None else c * 1.05
            bLo = bollLo[i] if bollLo[i] is not None else c * 0.95

            j_start = max(0, i - 25)
            j_end = max(0, i - 5)
            if j_end > j_start:
                prevMinL = min(L[j_start:j_end])
                prevMinO = min(osc[j_start:j_end])
                prevMaxH = max(H[j_start:j_end])
                prevMaxO = max(osc[j_start:j_end])
            else:
                prevMinL, prevMinO, prevMaxH, prevMaxO = float("inf"), 0.0, float("-inf"), 0.0

            bullDiv = osc[i] < 0 and osc[i] > osc[i - 1] and l <= prevMinL * 1.02 and osc[i] > prevMinO * 0.78
            bearDiv = osc[i] > 0 and osc[i] < osc[i - 1] and h >= prevMaxH * 0.98 and osc[i] < prevMaxO * 0.85

            trendOk = (e144[i] >= e169[i] * 0.992) or (c >= e576[i] * 0.95)
            nearShortTunnel = (l <= e36[i] * 1.032 and c >= e36[i] * 0.945) or (l <= e425[i] * 1.032 and c >= e425[i] * 0.945)
            nearMainTunnel = l <= e144[i] * 1.045 and c >= e169[i] * 0.935
            ext576 = (c / e576[i]) if e576[i] > 0 else 1.0

            isBuy = False
            isSell = False
            reason = ""

            if sid == "v21":
                if (
                    trendOk
                    and (nearShortTunnel or nearMainTunnel or l <= bLo * 1.015)
                    and (botFrac[i] or bullDiv or (osc[i] > osc[i - 1] and K[i] > K[i - 1]))
                    and K[i] <= 58
                    and (c >= o or c >= e12[i] * 0.985)
                ):
                    isBuy = True
                    reason = "回踩＋纏論底分型" if botFrac[i] else ("回踩＋MACD背馳" if bullDiv else "通道回踩轉穩")
                elif (
                    ((h >= bUp * 0.99 or c >= e144[i] * 1.24) and (topFrac[i] or bearDiv) and K[i] >= 68)
                    or (c < e36[i] and c < e425[i] and C[i - 1] >= e36[i - 1] and osc[i] < 0 and osc[i] < osc[i - 1])
                ):
                    isSell = True
                    reason = "高檔纏論頂背馳" if (topFrac[i] or bearDiv) else "跌破短通道轉弱"
            elif sid == "v4l":
                strongPullback = c <= e12[i] * 1.008 and (nearShortTunnel or nearMainTunnel or l <= bLo * 1.01)
                lowVol = vr <= 1.08
                notOverExt = ext576 <= 1.48
                if trendOk and strongPullback and lowVol and notOverExt and K[i] <= 42 and (botFrac[i] or bullDiv or osc[i] > osc[i - 1]):
                    isBuy = True
                    reason = "縮量低接＋底背馳" if bullDiv else "EMA12強回踩縮量低接"
                elif (ext576 >= 1.42 and osc[i] > 0 and osc[i] < osc[i - 1]) or (
                    c < e12[i] and C[i - 1] >= e12[i - 1] and (K[i] >= 66 or topFrac[i] or bearDiv)
                ):
                    isSell = True
                    reason = "偏離EMA576＋MACD縮柱" if ext576 >= 1.42 else "提前破EMA12鎖利"
            elif sid == "v4r":
                reclaim12 = c > e12[i] and (C[i - 1] <= e12[i - 1] or C[i - 2] <= e12[i - 2] or C[i - 3] <= e12[i - 3])
                freshRed = osc[i] > 0 and (osc[i - 1] <= 0 or osc[i] > osc[i - 1])
                kdjUp = (K[i] > D[i] or K[i] > K[i - 1]) and 28 <= K[i] <= 82
                volConfirm = vr >= 1.2 or v > mv * 1.05
                if trendOk and reclaim12 and freshRed and kdjUp and volConfirm and c >= e36[i] * 0.96:
                    isBuy = True
                    reason = "收復EMA12＋紅柱放量" if vr >= 1.2 else "收復EMA12＋KDJ轉強"
                elif (c < e12[i] and C[i - 1] >= e12[i - 1] and (osc[i] < 0 or osc[i] < osc[i - 1])) or (
                    K[i] < D[i] and K[i - 1] >= D[i - 1] and K[i] >= 68 and topFrac[i]
                ):
                    isSell = True
                    reason = "高檔KDJ死叉頂分型" if (K[i] < D[i] and topFrac[i]) else "跌破EMA12轉弱"

            if isBuy and i - lastBuy >= 4:
                lastBuy = i
                if i >= min_idx:
                    recent_sigs.append({
                        "scheme": sid,
                        "type": "buy",
                        "daysAgo": n - 1 - i,
                        "date": str(sub[i].get("date") or ""),
                        "reason": reason,
                    })
            elif isSell and i - lastSell >= 4:
                lastSell = i
                if i >= min_idx:
                    recent_sigs.append({
                        "scheme": sid,
                        "type": "sell",
                        "daysAgo": n - 1 - i,
                        "date": str(sub[i].get("date") or ""),
                        "reason": reason,
                    })

        # 同方案保留最新買點與最新賣點（方便前端只看買或只看賣）
        latest_buy = next((x for x in reversed(recent_sigs) if x["type"] == "buy"), None)
        latest_sell = next((x for x in reversed(recent_sigs) if x["type"] == "sell"), None)
        if latest_buy:
            out.append(latest_buy)
        if latest_sell:
            out.append(latest_sell)

    return out


def compute_tianyan_entry(bars: list[dict[str, Any]]) -> dict[str, Any] | None:
    """與前端 computeTianyanSeries + executeTianyanScreener 完全一致的天眼預計算。"""
    if len(bars) < 25:
        return None
    # 檢查是否有任何 L2 欄位，沒有就立即跳過
    has_any_l2 = any(
        isinstance(b.get("l2DenomAmt"), (int, float)) or isinstance(b.get("l2Ratio"), (int, float))
        for b in bars[-120:]
    )
    if not has_any_l2:
        return None

    sub = bars[-260:]
    n = len(sub)
    ratio_arr: list[float | None] = [None] * n
    amt_arr: list[float] = [0.0] * n
    cur_big_net: list[float | None] = [None] * n

    for i, b in enumerate(sub):
        bn = b.get("l2BigNet")
        if isinstance(bn, (int, float)) and math.isfinite(bn):
            cur_big_net[i] = float(bn)
        na = b.get("l2NetAmt")
        da = b.get("l2DenomAmt")
        if isinstance(na, (int, float)) and isinstance(da, (int, float)) and da > 0:
            ratio_arr[i] = max(-0.85, min(0.85, float(na) / float(da)))
            amt_arr[i] = float(da)
        elif isinstance(b.get("l2Ratio"), (int, float)) and math.isfinite(b["l2Ratio"]):
            ratio_arr[i] = max(-0.85, min(0.85, float(b["l2Ratio"])))
            amt_arr[i] = max(1.0, float(b.get("close") or 1) * float(b.get("volume") or 1) * 1000.0)

    decay_lut = [math.exp(-(math.log(2.0) / 20.0) * age) for age in range(60)]
    roll: list[float | None] = [None] * n
    win_cnt: list[int] = [0] * n

    for i in range(n):
        j0 = max(0, i - 59)
        w_amts = []
        cnt = 0
        for j in range(j0, i + 1):
            if ratio_arr[j] is not None:
                cnt += 1
                if amt_arr[j] > 0:
                    w_amts.append(amt_arr[j])
        win_cnt[i] = cnt
        if cnt < 20 or not w_amts:
            continue
        w_amts.sort()
        med_amt = w_amts[len(w_amts) >> 1] or 1.0
        cap_amt = med_amt * 3.0
        sum_net = 0.0
        sum_tot = 0.0
        for j in range(j0, i + 1):
            r = ratio_arr[j]
            if r is None:
                continue
            eff = min(amt_arr[j], cap_amt) * decay_lut[i - j]
            sum_net += r * eff
            sum_tot += eff
        if sum_tot > 0:
            roll[i] = sum_net / sum_tot

    ty: list[float | None] = [None] * n
    prev_sma: float | None = None
    for i in range(n):
        if roll[i] is not None:
            prev_sma = roll[i] if prev_sma is None else (3.0 * roll[i] + 2.0 * prev_sma) / 5.0
            ty[i] = prev_sma

    ma20: list[float | None] = [None] * n
    m_sum = 0.0
    m_cnt = 0
    for i in range(n):
        if ty[i] is not None:
            m_sum += ty[i]
            m_cnt += 1
        if i >= 20 and ty[i - 20] is not None:
            m_sum -= ty[i - 20]
            m_cnt -= 1
        if m_cnt >= 10:
            ma20[i] = m_sum / m_cnt

    w_cnt = win_cnt[n - 1]
    t0 = ty[n - 1]
    t1 = ty[n - 2] if n >= 2 else None
    if w_cnt < 20 or t0 is None or t1 is None:
        return None

    t3 = ty[n - 4] if n >= 4 else None
    t10 = ty[n - 11] if n >= 11 else None
    t20 = ty[n - 21] if n >= 21 else None
    m0 = ma20[n - 1]
    m1 = ma20[n - 2] if n >= 2 else None

    c0 = float(sub[n - 1].get("close") or 0)
    c1 = float(sub[n - 2].get("close") or c0)
    c20 = float(sub[max(0, n - 21)].get("close") or c0)
    avg_vol5 = sum(float(b.get("volume") or 0) for b in sub[-5:]) / 5.0

    turn_up = ((t1 <= 0 and t0 > 0) or (m0 is not None and m1 is not None and t1 <= m1 and t0 > m0)) and t0 > t1
    bull_div = t20 is not None and t10 is not None and c0 <= c20 * 1.03 and t0 > t20 and t0 > t10 and t0 > t1
    trend_up = t0 > 0 and t3 is not None and t0 > t1 and t1 > t3 and m0 is not None and t0 >= m0
    bear_div = t20 is not None and c0 >= c20 * 1.05 and t0 < t20 and t0 < t1

    modes = []
    if turn_up:
        modes.append("turn_up")
    if bull_div:
        modes.append("bull_div")
    if trend_up:
        modes.append("trend_up")
    if bear_div:
        modes.append("bear_div")

    return {
        "wCnt": w_cnt,
        "ty": round(t0, 4),
        "c0": round(c0, 2),
        "diff": round(c0 - c1, 2),
        "pct": round(((c0 - c1) / c1 * 100.0) if c1 > 0 else 0.0, 2),
        "avgVol5": round(avg_vol5, 1),
        "bigNet": round(cur_big_net[n - 1], 1) if cur_big_net[n - 1] is not None else None,
        "modes": modes,
        "date": str(sub[n - 1].get("date") or ""),
    }


def fix_market_date(latest_stock_date: str) -> None:
    """若 market.json 的 date 落後全市場最新個股交易日，自動對齊日期標籤。"""
    mp = DATA_DIR / "market.json"
    if not mp.exists() or not latest_stock_date:
        return
    try:
        m = json.loads(mp.read_text(encoding="utf-8"))
        cur_d = str(m.get("date") or "")
        now_tw = dt.datetime.now(TW_TZ)
        today_tw = now_tw.strftime("%Y-%m-%d")
        before_close = (now_tw.hour * 60 + now_tw.minute) < 815
        if before_close and latest_stock_date >= today_tw:
            return
        if latest_stock_date > cur_d:
            m["date"] = latest_stock_date
            m["updated_at"] = dt.datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S")
            mp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
            print(f"[market.json] 日期已從 {cur_d} 校正為 {latest_stock_date}")
    except Exception as e:
        print(f"[market.json] 日期校正失敗: {e}")


def build_screener() -> dict[str, Any]:
    vegas_rows: list[dict[str, Any]] = []
    tianyan_rows: list[dict[str, Any]] = []
    total_scanned = 0
    latest_date = ""

    for p in sorted(STOCKS_DIR.glob("*.json")):
        code = p.stem
        if not re.fullmatch(r"[0-9A-Za-z]+", code):
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        name = str(d.get("name") or "")
        market = str(d.get("market") or "")
        sector = str(d.get("sector") or "")
        # ETF 直接不掃描（不計入掃描檔數）
        if code.startswith("00") or "ETF" in market.upper() or sector.upper() == "ETF":
            continue
        bars = d.get("dailyBars") or []
        if len(bars) < 25:
            continue
        total_scanned += 1
        last = bars[-1]
        prev = bars[-2] if len(bars) >= 2 else last
        ld = str(last.get("date") or "")
        if ld > latest_date:
            latest_date = ld

        c0 = float(last.get("close") or 0)
        c1 = float(prev.get("close") or c0)
        pct = round(((c0 - c1) / c1 * 100.0) if c1 > 0 else 0.0, 2)

        vol_win = bars[-20:]
        avg_vol20 = round(sum(float(b.get("volume") or 0) for b in vol_win) / max(1, len(vol_win)), 1)

        # 日平均成交量 < 150 張：仍計入掃描檔數，但判定為不符合
        if avg_vol20 >= 150.0:
            v_sigs = compute_vegas_recent(bars, lookback=10)
            if v_sigs:
                vegas_rows.append({
                    "code": code,
                    "name": name,
                    "market": market,
                    "close": round(c0, 2),
                    "diff": round(c0 - c1, 2),
                    "pct": pct,
                    "avgVol20": avg_vol20,
                    "lastDate": ld,
                    "sigs": v_sigs,
                })

        ty_info = compute_tianyan_entry(bars)
        if ty_info:
            tianyan_rows.append({
                "code": code,
                "name": name,
                "market": market,
                "avgVol20": avg_vol20,
                **ty_info,
            })

    now_tw = dt.datetime.now(TW_TZ)
    payload = {
        "date": latest_date or now_tw.strftime("%Y-%m-%d"),
        "updated_at": now_tw.strftime("%Y-%m-%d %H:%M:%S"),
        "total_scanned": total_scanned,
        "vegas_count": len(vegas_rows),
        "tianyan_count": len(tianyan_rows),
        "vegas": vegas_rows,
        "tianyan": tianyan_rows,
    }
    out_path = DATA_DIR / "screener.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(
        f"[screener.json] 掃描 {total_scanned} 檔 | date={payload['date']} | "
        f"維加斯近10日={len(vegas_rows)} 檔 | 天眼有效={len(tianyan_rows)} 檔"
    )
    fix_market_date(latest_date)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-news", action="store_true", help="略過抓取 TWSE OpenAPI 重大訊息")
    args = ap.parse_args()
    if not args.skip_news:
        sync_events_news()
    build_screener()


if __name__ == "__main__":
    main()
