#!/usr/bin/env python3
"""
永豐金證券官方 Shioaji 真實逐筆成交 (Ticks) 同步與漸進式回補引擎：
  - 計算精確內外盤、l2Ratio = (outer - inner) / (outer + inner) 寫入 docs/data/stocks/<code>.json
  - 維護 docs/data/orderflow.json（分時圖右側『內外盤』與當日分時小折線圖）
  - 內建 api.usage() 流量保護（保留 25MB 安全緩衝）與時間保護（優雅停機並存檔推送）

模式 (SHIOAJI_MODE):
  codes             : 針對 SHIOAJI_CODES 回補 SHIOAJI_DAYS 個交易日（用於自選股 200 日等指定回補）
  daily_progressive :
    Step 0 (每日必跑): 更新全市場所有個股（上市+上櫃+ETF）最新交易日 l2Ratio（跳過已有當日者）
    Step 1 (優先補滿): 上市/上櫃普通股補滿近 60 日天眼 l2Ratio
    Step 2 (其次補滿): ETF 補滿近 60 日天眼 l2Ratio
    Step 3 (歷史回補): 全部 60 日滿後，依序往回補滿至 SHIOAJI_HISTORY_TARGET（預設 200 日）
"""
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TW_TZ = timezone(timedelta(hours=8))

PRIORITY_ORDERFLOW_CODES = [
    "00850", "3006", "8112", "5410", "2316", "8261", "2472", "2610", "8028", "2603",
    "2330", "2317", "2454", "2308", "2368", "6274", "3026", "3653", "3017",
    "2382", "3231", "2881", "2882", "2609", "0050", "0056", "00878", "00919",
    "00929", "006208",
]

# 台股 5 檔純金額標準（同時涵蓋「標準台股 300/100/30萬」與「權值股 500/300/100/30萬」無損存檔）
# 檔位順序：[0: >=500萬機構/權值超大, 1: 300-500萬超大, 2: 100-300萬大單, 3: 30-100萬中單, 4: <30萬小單]
XXL_AMT_TH = 5_000_000  # 特大(機構/權值超大)：>= 500 萬 TWD
XL_AMT_TH  = 3_000_000  # 超大單：300 萬 ~ 500 萬 TWD
L_AMT_TH   = 1_000_000  # 大單：  100 萬 ~ 300 萬 TWD
M_AMT_TH   = 300_000    # 中單：   30 萬 ~ 100 萬 TWD
SAFE_REMAINING_MB = 25.0


def last_weekday_tw() -> str:
    tw = datetime.now(timezone(timedelta(hours=8)))
    if tw.weekday() == 5:
        tw -= timedelta(days=1)
    elif tw.weekday() == 6:
        tw -= timedelta(days=2)
    elif tw.hour * 60 + tw.minute < 540:
        tw -= timedelta(days=3 if tw.weekday() == 0 else 1)
    return tw.strftime("%Y-%m-%d")


def resolve_contract(api, code: str):
    for getter in (
        lambda: api.Contracts.Stocks.TSE[code],
        lambda: api.Contracts.Stocks.OTC[code],
        lambda: api.Contracts.Stocks[code],
    ):
        try:
            c = getter()
            if c:
                return c
        except Exception:
            pass
    return None


def get_usage_mb(api):
    try:
        u = api.usage()
        used = float(getattr(u, "bytes", 0)) / (1024 * 1024)
        limit = float(getattr(u, "limit_bytes", 0)) / (1024 * 1024)
        rem = float(getattr(u, "remaining_bytes", 0)) / (1024 * 1024)
        return used, limit, rem
    except Exception:
        return None


def classify_ticks(ticks, include_candles: bool = False, include_flow: bool = False, day_close: float = 0.0, day_vol_lots: float = 0.0) -> dict | None:
    if not ticks or not getattr(ticks, "ts", None) or len(ticks.ts) == 0:
        return None
    outer = inner = 0
    buy_orders = sell_orders = 0
    # 5 檔金額：[>=500萬, 300-500萬, 100-300萬, 30-100萬, <30萬]
    b_amt = [0.0, 0.0, 0.0, 0.0, 0.0]
    s_amt = [0.0, 0.0, 0.0, 0.0, 0.0]
    # 5 檔張數：[>=500萬, 300-500萬, 100-300萬, 30-100萬, <30萬]
    b_vol = [0, 0, 0, 0, 0]
    s_vol = [0, 0, 0, 0, 0]
    minute_map: dict[str, list] = {}
    flow_buckets: dict[int, list] = {}
    flow_10_5m: dict[int, list] = {}
    vwap_pv = 0.0
    vwap_vol = 0
    px_1300 = 0.0
    px_last = 0.0

    closes = ticks.close
    vols = ticks.volume
    ttypes = ticks.tick_type
    timestamps = ticks.ts
    n = len(timestamps)

    def _commit_order(tt: int, o_vol: int, o_amt: float, o_ts: int | None = None):
        nonlocal outer, inner, buy_orders, sell_orders
        if o_vol <= 0 or o_amt <= 0:
            return
        if o_amt >= XXL_AMT_TH:
            tier = 0
        elif o_amt >= XL_AMT_TH:
            tier = 1
        elif o_amt >= L_AMT_TH:
            tier = 2
        elif o_amt >= M_AMT_TH:
            tier = 3
        else:
            tier = 4
        if tt == 1:
            outer += o_vol
            buy_orders += 1
            b_amt[tier] += o_amt
            b_vol[tier] += o_vol
            sign = 1.0
        elif tt == 2:
            inner += o_vol
            sell_orders += 1
            s_amt[tier] += o_amt
            s_vol[tier] += o_vol
            sign = -1.0
        else:
            return
        if include_flow and o_ts is not None:
            sec = o_ts // 1_000_000_000
            dt_obj = datetime.fromtimestamp(sec, tz=timezone.utc)
            mins = dt_obj.hour * 60 + dt_obj.minute - 540
            if -5 <= mins <= 275:
                slot = max(0, min(53, mins // 5))
                fb = flow_buckets.get(slot)
                if fb is None:
                    fb = [0.0, 0.0, 0.0]
                    flow_buckets[slot] = fb
                fb[0] += sign * o_amt
                if o_amt >= XL_AMT_TH:
                    fb[1] += sign * o_amt
                if o_amt >= L_AMT_TH:
                    fb[2] += sign * o_amt
                f10 = flow_10_5m.get(slot)
                if f10 is None:
                    f10 = [0.0] * 10
                    flow_10_5m[slot] = f10
                f10[(0 if tt == 1 else 5) + tier] += o_amt

    # 先還原再分類：同一時間戳 (ts) 且同方向 (tick_type) 的連續掃單先歸併為一筆母單
    cur_ts = None
    cur_tt = 0
    cur_vol = 0
    cur_amt = 0.0

    for i in range(n):
        price = float(closes[i] or 0)
        vol = int(vols[i] or 0)
        if price <= 0 or vol <= 0:
            continue
        ts_val = int(timestamps[i])
        tt = int(ttypes[i] or 0)
        amt = price * vol * 1000.0
        vwap_pv += price * vol
        vwap_vol += vol
        px_last = price
        # Check 13:00 cutoff for V3 close30Ret (13:00 -> close)
        sec_i = ts_val // 1_000_000_000
        hhmm_i = datetime.fromtimestamp(sec_i, tz=timezone.utc).strftime("%H:%M")
        if hhmm_i <= "13:00":
            px_1300 = price

        if tt in (1, 2):
            if ts_val == cur_ts and tt == cur_tt:
                cur_vol += vol
                cur_amt += amt
            else:
                if cur_tt in (1, 2):
                    _commit_order(cur_tt, cur_vol, cur_amt, cur_ts)
                cur_ts = ts_val
                cur_tt = tt
                cur_vol = vol
                cur_amt = amt
        else:
            if cur_tt in (1, 2):
                _commit_order(cur_tt, cur_vol, cur_amt, cur_ts)
                cur_ts = None
                cur_tt = 0
                cur_vol = 0
                cur_amt = 0.0

        if include_candles:
            sec = ts_val // 1_000_000_000
            hhmm = datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%H:%M")
            if "09:00" <= hhmm <= "13:35":
                prev = minute_map.get(hhmm)
                if prev is None:
                    minute_map[hhmm] = [price, vol]
                else:
                    prev[0] = price
                    prev[1] += vol

    if cur_tt in (1, 2):
        _commit_order(cur_tt, cur_vol, cur_amt, cur_ts)

    total_oi = outer + inner
    if total_oi == 0:
        return None

    buy_amt = sum(b_amt)
    sell_amt = sum(s_amt)
    # 預設大戶淨額 (>=100萬 = 500萬+ + 300-500萬 + 100-300萬)
    big_buy_amt = b_amt[0] + b_amt[1] + b_amt[2]
    big_sell_amt = s_amt[0] + s_amt[1] + s_amt[2]

    # 100% 對齊原版天眼公式：
    # 淨流入額 = 五檔主動買入額 - 五檔主動賣出額
    # 分母 = 收盤價 × 總成交股數 (台股 1 張 = 1000 股)
    net_amt = buy_amt - sell_amt
    denom_amt = (day_close * day_vol_lots * 1000.0) if (day_close > 0 and day_vol_lots > 0) else (buy_amt + sell_amt)
    ratio_amt = (net_amt / denom_amt) if denom_amt > 0 else 0.0

    # l2Amt (10格): [主買500+, 300-500, 100-300, 30-100, <30, 主賣500+, 300-500, 100-300, 30-100, <30] (台幣元)
    # l2Vol (10格): 同順序 (張)
    l2_amt_arr = [round(x) for x in b_amt] + [round(x) for x in s_amt]
    l2_vol_arr = list(b_vol) + list(s_vol)

    vwap_val = round(vwap_pv / vwap_vol, 2) if vwap_vol > 0 else 0.0
    ref_close = day_close if day_close > 0 else px_last
    close_vs_vwap_pct = round((ref_close / vwap_val - 1.0) * 100.0, 2) if (vwap_val > 0 and ref_close > 0) else None
    close_30_ret = round((ref_close / px_1300 - 1.0) * 100.0, 2) if (px_1300 > 0 and ref_close > 0) else None

    res = {
        "outer": outer,
        "inner": inner,
        "bigNet": (b_vol[0] + b_vol[1] + b_vol[2]) - (s_vol[0] + s_vol[1] + s_vol[2]),
        "buyAmt": round(buy_amt),
        "sellAmt": round(sell_amt),
        "netAmt": round(net_amt),
        "denomAmt": round(denom_amt),
        "bigNetAmt": round(big_buy_amt - big_sell_amt),
        "l2Ratio": round(ratio_amt, 6),
        "l2Amt": l2_amt_arr,
        "l2Vol": l2_vol_arr,
        "l2Orders": buy_orders + sell_orders,
        "l2BuyOrders": buy_orders,
        "l2SellOrders": sell_orders,
        "l2AvgAmt": round((buy_amt + sell_amt) / (buy_orders + sell_orders)) if (buy_orders + sell_orders) > 0 else 0,
        "ticks": n,
        "vwap": vwap_val if vwap_val > 0 else None,
        "closeVsVwapPct": close_vs_vwap_pct,
        "close30Ret": close_30_ret,
    }
    if include_flow and flow_buckets:
        c_all = c_300 = c_100 = 0.0
        max_slot = max(flow_buckets.keys())
        flow_series = []
        for s_idx in range(max_slot + 1):
            fb = flow_buckets.get(s_idx)
            if fb is not None:
                c_all += fb[0]
                c_300 += fb[1]
                c_100 += fb[2]
            tot_m = 540 + s_idx * 5
            hhmm = f"{tot_m // 60:02d}:{tot_m % 60:02d}"
            flow_series.append([hhmm, round(c_all), round(c_300), round(c_100)])
        res["intradayFlow"] = flow_series
    if include_flow and flow_10_5m:
        rows_5m = []
        agg_30m: dict[int, list[float]] = {}
        for s_idx in sorted(flow_10_5m.keys()):
            arr = flow_10_5m[s_idx]
            vals = [int(round(x / 1000.0)) for x in arr]
            if any(vals):
                tot_m = 540 + s_idx * 5
                hhmm = f"{tot_m // 60:02d}:{tot_m % 60:02d}"
                rows_5m.append([hhmm] + vals)
            s30 = min(8, s_idx // 6)
            b30 = agg_30m.get(s30)
            if b30 is None:
                b30 = [0.0] * 10
                agg_30m[s30] = b30
            for j in range(10):
                b30[j] += arr[j]
        rows_30m = []
        for s30 in sorted(agg_30m.keys()):
            vals30 = [int(round(x / 1000.0)) for x in agg_30m[s30]]
            if any(vals30):
                tot_m = 540 + s30 * 30
                hhmm = f"{tot_m // 60:02d}:{tot_m % 60:02d}"
                rows_30m.append([hhmm] + vals30)
        if rows_5m:
            res["l2Flow5m"] = rows_5m
        if rows_30m:
            res["l2Flow30m"] = rows_30m
    if include_candles:
        res.update({
            "xlBuy": b_vol[0] + b_vol[1], "xlSell": s_vol[0] + s_vol[1],
            "lBuy": b_vol[2], "lSell": s_vol[2],
            "mBuy": b_vol[3], "mSell": s_vol[3],
            "sBuy": b_vol[4], "sSell": s_vol[4],
            "candles": [[t, round(v[0], 2), v[1]] for t, v in sorted(minute_map.items())],
        })
    return res


def write_l2_fields(bar: dict, res: dict):
    bar["l2Ratio"] = res["l2Ratio"]
    bar["l2Outer"] = res["outer"]
    bar["l2Inner"] = res["inner"]
    bar["l2BigNet"] = res["bigNet"]
    bar["l2BuyAmt"] = res["buyAmt"]
    bar["l2SellAmt"] = res["sellAmt"]
    bar["l2NetAmt"] = res["netAmt"]
    bar["l2DenomAmt"] = res["denomAmt"]
    bar["l2BigNetAmt"] = res["bigNetAmt"]
    bar["l2Amt"] = res["l2Amt"]
    bar["l2Vol"] = res["l2Vol"]
    bar["l2Orders"] = res.get("l2Orders", 0)
    bar["l2BuyOrders"] = res.get("l2BuyOrders", 0)
    bar["l2SellOrders"] = res.get("l2SellOrders", 0)
    bar["l2AvgAmt"] = res.get("l2AvgAmt", 0)
    if res.get("vwap") is not None:
        bar["vwap"] = res["vwap"]
    if res.get("closeVsVwapPct") is not None:
        bar["closeVsVwapPct"] = res["closeVsVwapPct"]
    if res.get("close30Ret") is not None:
        bar["close30Ret"] = res["close30Ret"]


def _rollup_5m_to_30m(rows_5m: list) -> list:
    agg: dict[int, list[int]] = {}
    for row in (rows_5m or []):
        if not isinstance(row, list) or len(row) < 11:
            continue
        hm = str(row[0] or "")[:5]
        ps = hm.split(":")
        if len(ps) < 2:
            continue
        try:
            mins = int(ps[0]) * 60 + int(ps[1]) - 540
        except Exception:
            continue
        if mins < 0 or mins > 275:
            continue
        s30 = max(0, min(8, mins // 30))
        b = agg.get(s30)
        if b is None:
            b = [0] * 10
            agg[s30] = b
        for j in range(10):
            b[j] += int(row[1 + j] or 0)
    out = []
    for s30 in sorted(agg.keys()):
        vals = agg[s30]
        if any(vals):
            tot_m = 540 + s30 * 30
            out.append([f"{tot_m // 60:02d}:{tot_m % 60:02d}"] + vals)
    return out


def write_l2_minute_flows(sdata: dict, date_str: str, res: dict, is_recent_20: bool, keep_5m_days: int = 20):
    if not isinstance(res, dict) or not date_str:
        return
    f5 = sdata.get("l2Flow5m")
    if not isinstance(f5, dict):
        f5 = {}
    f30 = sdata.get("l2Flow30m")
    if not isinstance(f30, dict):
        f30 = {}
    if is_recent_20 and res.get("l2Flow5m"):
        f5[date_str] = res["l2Flow5m"]
        f30.pop(date_str, None)
    elif res.get("l2Flow30m"):
        f30[date_str] = res["l2Flow30m"]
        f5.pop(date_str, None)
    # 自動滾動：超過 20 個交易日的 5 分資料合併為 30 分
    if len(f5) > keep_5m_days:
        for old_d in sorted(f5.keys())[:-keep_5m_days]:
            rolled = _rollup_5m_to_30m(f5.pop(old_d, []))
            if rolled:
                f30[old_d] = rolled
    # 30 分 L2 滾動保留最近 60 個交易日（涵蓋 30/60/120 分完整一季波段且控制檔案大小）
    if len(f30) > 60:
        for old_30 in sorted(f30.keys())[:-60]:
            f30.pop(old_30, None)
    if f5:
        sdata["l2Flow5m"] = f5
    if f30:
        sdata["l2Flow30m"] = f30


def write_shioaji_intraday_flow(sdata: dict, date_str: str, res: dict, keep_days: int = 5):
    series = res.get("intradayFlow") if isinstance(res, dict) else None
    if not series or not date_str:
        return
    flow_map = sdata.get("shioajiIntradayFlow")
    if not isinstance(flow_map, dict):
        flow_map = {}
    flow_map[date_str] = series
    if len(flow_map) > keep_days:
        for old_d in sorted(flow_map.keys())[:-keep_days]:
            flow_map.pop(old_d, None)
    sdata["shioajiIntradayFlow"] = flow_map


def load_universe(data_dir: Path) -> list[dict]:
    idx_path = data_dir / "index.json"
    if not idx_path.exists():
        return []
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    stocks = idx.get("stocks", idx) if isinstance(idx, dict) else idx
    return [s for s in stocks if s.get("code") and s.get("market") in ("市", "櫃", "ETF")]


def load_stock(stocks_dir: Path, code: str):
    sp = stocks_dir / f"{code}.json"
    if not sp.exists():
        return sp, None, None
    data = json.loads(sp.read_text(encoding="utf-8"))
    bars = data.get("dailyBars") if isinstance(data, dict) else None
    if not isinstance(bars, list):
        return sp, data, None
    return sp, data, bars




DEFAULT_WATCHLIST_KV_URL = "https://tw-tdx-fugle.sunny22831775.workers.dev/kv/watchlist"


def fetch_cloud_watchlist_priority(data_dir: Path) -> tuple[list[str], list[str]]:
    """從 Cloudflare KV (/kv/watchlist) 自動讀取使用者自選股與追蹤板塊，展開為永豐最優先回補清單。"""
    import urllib.request
    kv_url = os.environ.get("WATCHLIST_KV_URL", DEFAULT_WATCHLIST_KV_URL).strip()
    direct_codes: list[str] = []
    expanded_board_names: list[str] = []
    board_codes: list[str] = []
    try:
        req = urllib.request.Request(
            kv_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"},
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        users = (payload.get("data") or {}).get("users") or []
        sub_data = None
        idx_data = None
        sub_path = data_dir / "subsectors.json"
        idx_path = data_dir / "index.json"
        for u in users:
            for g in (u.get("groups") or []):
                for raw in (g.get("codes") or []):
                    item = str(raw or "").strip()
                    if not item:
                        continue
                    if item.startswith("SUB:") and "::" in item:
                        rest = item[4:]
                        sec_nm, sub_nm = rest.split("::", 1)
                        if sub_data is None and sub_path.exists():
                            sub_data = json.loads(sub_path.read_text(encoding="utf-8"))
                        if sub_data:
                            matched = None
                            for grp in (sub_data.get("sector_to_groups") or {}).get(sec_nm, []):
                                if grp.get("name") == sub_nm:
                                    matched = grp.get("codes") or []
                                    break
                            if not matched:
                                for b in (sub_data.get("all_boards") or []):
                                    if b.get("name") == sub_nm:
                                        matched = b.get("codes") or []
                                        break
                            if matched:
                                expanded_board_names.append(sub_nm)
                                board_codes.extend(str(c) for c in matched)
                    elif item.startswith("SEC:"):
                        sec_nm = item[4:].strip()
                        if idx_data is None and idx_path.exists():
                            idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
                        if idx_data:
                            matched = [str(s["code"]) for s in (idx_data.get("stocks") or []) if s.get("sector") == sec_nm]
                            if matched:
                                expanded_board_names.append(sec_nm)
                                board_codes.extend(matched)
                    else:
                        direct_codes.append(item)
    except Exception as e:
        print(f"[雲端自選優先排隊] 讀取 KV 略過 ({e})，改用預設清單")

    # 同步納入 config.yaml 內的 intraday_watchlist
    cfg_path = data_dir.parent.parent / "config.yaml"
    if cfg_path.exists():
        try:
            for line in cfg_path.read_text(encoding="utf-8").splitlines():
                m = re.match(r'^\s*-\s*"?([0-9A-Za-z]{4,6})"?\s*$', line)
                if m:
                    direct_codes.append(m.group(1))
        except Exception:
            pass

    merged = list(dict.fromkeys(direct_codes + board_codes))
    return merged, list(dict.fromkeys(expanded_board_names))

def sort_codes_by_activity(stocks_dir: Path, codes: list[str], priority_set: set[str]) -> list[str]:
    """依近期成交值、量能放大倍數與10日波動幅度排序：熱門/大動作股最優先，低量死魚股排最後。"""
    scored = []
    for idx_pos, code in enumerate(codes):
        is_prio = 1 if code in priority_set else 0
        sp = stocks_dir / f"{code}.json"
        score = -100.0
        if sp.exists():
            try:
                d = json.loads(sp.read_text(encoding="utf-8"))
                bars = d.get("dailyBars") or []
                if len(bars) >= 5:
                    r20 = bars[-20:]
                    r10 = bars[-10:]
                    r5 = bars[-5:]
                    turns10 = [float(b.get("close") or 0) * float(b.get("volume") or 0) * 1000.0 for b in r10]
                    avg_turn10 = sum(turns10) / len(turns10)
                    v5 = sum(float(b.get("volume") or 0) for b in r5) / len(r5)
                    v20 = sum(float(b.get("volume") or 0) for b in r20) / len(r20)
                    vol_ratio = min(5.0, v5 / v20) if v20 > 10 else 0.0
                    c0 = float(r10[0].get("close") or 0)
                    c1 = float(r10[-1].get("close") or 0)
                    ret10 = abs(c1 / c0 - 1.0) * 100.0 if c0 > 0 else 0.0
                    amps = [
                        ((float(b.get("high") or 0) - float(b.get("low") or 0)) / float(b.get("close") or 1)) * 100.0
                        for b in r10 if float(b.get("close") or 0) > 0
                    ]
                    avg_amp10 = sum(amps) / len(amps) if amps else 0.0
                    turn_score = math.log10(max(avg_turn10, 1e5)) * 12.0
                    move_score = min(35.0, ret10 * 1.2 + avg_amp10 * 3.0)
                    surge_score = min(20.0, max(0.0, (vol_ratio - 1.0) * 10.0))
                    dead_penalty = -40.0 if avg_turn10 < 2e7 else (-20.0 if avg_turn10 < 5e7 else 0.0)
                    score = turn_score + move_score + surge_score + dead_penalty
            except Exception:
                pass
        scored.append((is_prio, score, -idx_pos, code))
    scored.sort(reverse=True)
    return [x[3] for x in scored]

def save_stock(sp: Path, data: dict):
    sp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def main():
    api_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    secret_key = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
    if not api_key or not secret_key:
        print("[錯誤] 未設定 SHIOAJI_API_KEY 或 SHIOAJI_SECRET_KEY 環境變數。")
        sys.exit(1)

    import shioaji as sj

    data_dir = Path("docs/data")
    stocks_dir = data_dir / "stocks"
    data_dir.mkdir(parents=True, exist_ok=True)
    of_path = data_dir / "orderflow.json"

    env_codes = os.environ.get("SHIOAJI_CODES", "").strip()
    mode = os.environ.get("SHIOAJI_MODE", "").strip()
    if not mode:
        mode = "codes" if env_codes else "daily_progressive"

    days = max(1, int(os.environ.get("SHIOAJI_DAYS", "200" if mode == "codes" else "1") or "1"))
    hist_target = max(60, int(os.environ.get("SHIOAJI_HISTORY_TARGET", "200") or "200"))
    max_minutes = float(os.environ.get("SHIOAJI_MAX_MINUTES", "95") or "95")
    safe_rem_mb = float(os.environ.get("SHIOAJI_SAFE_MB", str(SAFE_REMAINING_MB)) or SAFE_REMAINING_MB)
    force = os.environ.get("SHIOAJI_FORCE", "").strip() == "1"

    t_start = time.time()
    deadline = t_start + max_minutes * 60.0

    existing_of = {}
    if of_path.exists():
        try:
            old_p = json.loads(of_path.read_text(encoding="utf-8"))
            existing_of = dict(old_p.get("stocks") or {})
        except Exception:
            existing_of = {}
    stocks_of_out = dict(existing_of)
    latest_date_seen = ""
    cloud_wl_codes, cloud_wl_boards = fetch_cloud_watchlist_priority(data_dir)
    priority_set = set(PRIORITY_ORDERFLOW_CODES) | set(cloud_wl_codes)
    if cloud_wl_codes:
        b_note = f"（含 {len(cloud_wl_boards)} 個追蹤板塊展開：{', '.join(cloud_wl_boards[:6])}）" if cloud_wl_boards else ""
        print(f"[雲端自選優先排隊] 已從 Cloudflare KV 載入 {len(cloud_wl_codes)} 檔優先股{b_note}，總優先佇列 {len(priority_set)} 檔")

    def should_stop(api, query_count: int) -> str | None:
        if time.time() >= deadline:
            return f"達單次時間上限 ({max_minutes:.0f} 分鐘)，安全存檔收工"
        if query_count > 0 and query_count % 25 == 0:
            u = get_usage_mb(api)
            if u and u[2] <= safe_rem_mb:
                return f"剩餘流量僅 {u[2]:.2f} MB (低於安全緩衝 {safe_rem_mb:.0f} MB)，安全存檔收工"
        return None

    api = sj.Shioaji(simulation=True)
    fetched_sd = 0
    total_ticks = 0
    updated_files = 0
    stop_reason = None

    try:
        api.login(api_key=api_key, secret_key=secret_key)
        u_before = get_usage_mb(api)
        if u_before:
            print(f"[用量-開始] 已用 {u_before[0]:.2f} MB / 上限 {u_before[1]:.0f} MB / 剩餘 {u_before[2]:.2f} MB")
            if u_before[2] <= safe_rem_mb:
                print(f"[流量不足跳過] 剩餘流量 {u_before[2]:.2f} MB <= 安全緩衝 {safe_rem_mb:.0f} MB，直接結束不發送任何查詢。")
                return

        if mode == "codes":
            codes = []
            for raw in env_codes.replace(" ", ",").split(","):
                c = raw.strip()
                if c and c not in codes:
                    codes.append(c)
            start_date_env = (os.getenv("SHIOAJI_START_DATE") or "").strip()
            save_min_flow = (os.getenv("SHIOAJI_SAVE_MIN_FLOW") or "1").strip() == "1"
            range_desc = f"自 {start_date_env} 起" if start_date_env else f"近 {days} 交易日"
            print(f"[Shioaji codes 模式] 檔數: {len(codes)} | 回補範圍: {range_desc} | 存10格分流(20d 5分+30分): {save_min_flow} | 代號: {','.join(codes)}")

            for code in codes:
                stop_reason = should_stop(api, fetched_sd)
                if stop_reason:
                    print(f"[停止] {stop_reason}")
                    break
                contract = resolve_contract(api, code)
                if not contract:
                    print(f"  - {code}: 找不到合約，略過")
                    continue
                sp, sdata, bars = load_stock(stocks_dir, code)
                if not bars:
                    print(f"  - {code}: 無日 K 檔，略過")
                    continue
                if start_date_env:
                    target_bars = [b for b in bars if str(b.get("date") or "") >= start_date_env]
                else:
                    target_bars = bars[-days:]
                if not target_bars:
                    print(f"  - {code}: 指定區間無日 K，略過")
                    continue
                latest_dt = target_bars[-1].get("date", "")
                if latest_dt > latest_date_seen:
                    latest_date_seen = latest_dt
                recent_20_set = {x.get("date") for x in bars[-20:] if x.get("date")}
                recent_5_set = {x.get("date") for x in bars[-5:] if x.get("date")}
                f5_existing = sdata.get("l2Flow5m") if isinstance(sdata.get("l2Flow5m"), dict) else {}
                f30_existing = sdata.get("l2Flow30m") if isinstance(sdata.get("l2Flow30m"), dict) else {}
                modified = False
                ok = skip = 0
                for b in target_bars:
                    dt = b.get("date")
                    if not dt:
                        continue
                    is_latest = (dt == latest_dt)
                    is_recent_20 = dt in recent_20_set
                    is_recent_5 = dt in recent_5_set
                    has_amt = isinstance(b.get("l2Amt"), list) and len(b.get("l2Amt")) == 10
                    has_flow = (dt in f5_existing) if is_recent_20 else (dt in f30_existing)
                    need_fetch = force or (not has_amt) or (save_min_flow and not has_flow) or (is_latest and code not in stocks_of_out)
                    if not need_fetch:
                        skip += 1
                        continue
                    stop_reason = should_stop(api, fetched_sd)
                    if stop_reason:
                        print(f"[停止] {stop_reason}")
                        break
                    try:
                        ticks = api.ticks(contract=contract, date=dt)
                        res = classify_ticks(
                            ticks,
                            include_candles=is_latest,
                            include_flow=(is_recent_5 or save_min_flow),
                            day_close=float(b.get("close") or 0),
                            day_vol_lots=float(b.get("volume") or 0),
                        )
                        if res:
                            write_l2_fields(b, res)
                            if is_recent_5:
                                write_shioaji_intraday_flow(sdata, dt, res, keep_days=5)
                            if save_min_flow:
                                write_l2_minute_flows(sdata, dt, res, is_recent_20=is_recent_20, keep_5m_days=20)
                            modified = True
                            fetched_sd += 1
                            ok += 1
                            total_ticks += res["ticks"]
                            if is_latest:
                                stocks_of_out[code] = {k: v for k, v in res.items() if k not in ("l2Ratio","buyAmt","sellAmt","netAmt","denomAmt","bigNetAmt","l2Amt","l2Vol","l2Orders","l2BuyOrders","l2SellOrders","l2AvgAmt","intradayFlow","l2Flow5m","l2Flow30m")}
                    except Exception as e:
                        print(f"    ! {code} {dt}: {e}")
                    time.sleep(0.22)
                if modified:
                    save_stock(sp, sdata)
                    updated_files += 1
                cnt_amt = sum(1 for b in target_bars if isinstance(b.get("l2Amt"), list) and len(b.get("l2Amt")) == 10)
                n_f5 = len(sdata.get("l2Flow5m") or {})
                n_f30 = len(sdata.get("l2Flow30m") or {})
                print(f"  + {code}: 新增 {ok} 天 / 略過 {skip} 天 | 有效l2Amt: {cnt_amt}/{len(target_bars)} | 5分10格:{n_f5}日 | 30分10格:{n_f30}日")
                if stop_reason:
                    break

        else:
            # daily_progressive: Step 0 (all latest day) -> Step 1 (市/櫃 60d) -> Step 2 (ETF 60d) -> Step 3 (history target)
            universe = load_universe(data_dir)
            common_codes_raw = [s["code"] for s in universe if s.get("market") in ("市", "櫃")]
            etf_codes_raw = [s["code"] for s in universe if s.get("market") == "ETF"]
            common_codes = sort_codes_by_activity(stocks_dir, common_codes_raw, priority_set)
            etf_codes = sort_codes_by_activity(stocks_dir, etf_codes_raw, priority_set)
            all_codes = common_codes + etf_codes
            print(f"[Shioaji daily_progressive] 上市櫃 {len(common_codes)} 檔 | ETF {len(etf_codes)} 檔 | 歷史目標 {hist_target} 日")
            print(f"[熱門活躍排序 Top 15] {', '.join(common_codes[:15])}")

            # Step 0: 全市場當日最新交易日必更新
            print("\n--- Step 0: 全市場最新交易日 l2Ratio ---")
            s0_ok = s0_skip = 0
            for code in all_codes:
                stop_reason = should_stop(api, fetched_sd)
                if stop_reason:
                    print(f"[停止於 Step 0] {stop_reason}")
                    break
                sp, sdata, bars = load_stock(stocks_dir, code)
                if not bars:
                    continue
                last_b = bars[-1]
                dt = last_b.get("date")
                if not dt:
                    continue
                if dt > latest_date_seen:
                    latest_date_seen = dt
                has_amt10 = isinstance(last_b.get("l2Amt"), list) and len(last_b["l2Amt"]) == 10
                f5_s0 = sdata.get("l2Flow5m") if isinstance(sdata.get("l2Flow5m"), dict) else {}
                need_candles = (code in priority_set)
                has_l2 = (has_amt10 and (dt in f5_s0)) if need_candles else has_amt10
                if float(last_b.get("volume") or 0) <= 0:
                    s0_skip += 1
                    continue
                if has_l2 and not force and (not need_candles or code in stocks_of_out):
                    s0_skip += 1
                    continue
                contract = resolve_contract(api, code)
                if not contract:
                    continue
                try:
                    ticks = api.ticks(contract=contract, date=dt)
                    res = classify_ticks(ticks, include_candles=need_candles, include_flow=True, day_close=float(last_b.get("close") or 0), day_vol_lots=float(last_b.get("volume") or 0))
                    if res:
                        write_l2_fields(last_b, res)
                        write_l2_minute_flows(sdata, dt, res, is_recent_20=True)
                        write_shioaji_intraday_flow(sdata, dt, res, keep_days=5)
                        save_stock(sp, sdata)
                        updated_files += 1
                        fetched_sd += 1
                        s0_ok += 1
                        total_ticks += res["ticks"]
                        if need_candles:
                            stocks_of_out[code] = {k: v for k, v in res.items() if k not in ("l2Ratio","buyAmt","sellAmt","netAmt","denomAmt","bigNetAmt","l2Amt","l2Vol","l2Orders","l2BuyOrders","l2SellOrders","l2AvgAmt","intradayFlow")}
                except Exception:
                    pass
                time.sleep(0.21)
            print(f"[Step 0 完成] 新增當日 {s0_ok} 檔 / 已有略過 {s0_skip} 檔 (最新日K={latest_date_seen})")

            # 硬性保護：平日若當日日K尚未寫入 (daily_update 17:30 尚未完成)，回補前強制保留至少 180 MB 給今日全市場 Step 0
            tw_now_guard = datetime.now(TW_TZ)
            tw_today_str = tw_now_guard.strftime("%Y-%m-%d")
            if tw_now_guard.weekday() < 5 and latest_date_seen < tw_today_str and safe_rem_mb < 180.0:
                print(f"[流量鎖保護] 今日({tw_today_str})日K尚未寫入(目前最新={latest_date_seen})，強制將回補安全緩衝由 {safe_rem_mb:.0f} MB 提高至 180 MB，確保留足當日全市場流量！")
                safe_rem_mb = 180.0
            u_mid = get_usage_mb(api)
            if u_mid and u_mid[2] <= safe_rem_mb:
                stop_reason = f"剩餘流量僅 {u_mid[2]:.2f} MB (低於安全緩衝 {safe_rem_mb:.0f} MB)，跳過歷史回補直接存檔"
                print(f"[流量鎖保護] {stop_reason}")

            # Helper for progressive backfill phases
            def run_backfill_phase(label: str, codes_list: list[str], target_days: int):
                nonlocal fetched_sd, total_ticks, updated_files, stop_reason
                if stop_reason:
                    return
                print(f"\n--- {label} (目標 {target_days} 交易日) ---")
                p_ok = p_stocks = 0
                p_codes = []
                for code in codes_list:
                    stop_reason = should_stop(api, fetched_sd)
                    if stop_reason:
                        print(f"[停止於 {label}] {stop_reason}")
                        return
                    sp, sdata, bars = load_stock(stocks_dir, code)
                    if not bars:
                        continue
                    window = bars[-target_days:]
                    recent_20_dates = {x.get("date") for x in bars[-20:] if x.get("date")}
                    f5_ex = sdata.get("l2Flow5m") if isinstance(sdata.get("l2Flow5m"), dict) else {}
                    f30_ex = sdata.get("l2Flow30m") if isinstance(sdata.get("l2Flow30m"), dict) else {}
                    missing_bars = []
                    for b in window:
                        bdt = b.get("date")
                        if not bdt:
                            continue
                        if float(b.get("volume") or 0) <= 0:
                            continue
                        has_a10 = isinstance(b.get("l2Amt"), list) and len(b["l2Amt"]) == 10
                        # 歷史回補只檢核有量日K的 10格 l2Amt 是否齊全（已有則絕對跳過，無量停牌日亦跳過，徹底杜絕無限重抓）
                        if not has_a10:
                            missing_bars.append(b)
                    if not missing_bars:
                        continue
                    contract = resolve_contract(api, code)
                    if not contract:
                        continue
                    modified = False
                    code_added = 0
                    # 由最新往回補，確保近期先滿
                    for b in reversed(missing_bars):
                        stop_reason = should_stop(api, fetched_sd)
                        if stop_reason:
                            if modified:
                                save_stock(sp, sdata)
                                updated_files += 1
                                p_stocks += 1
                                p_codes.append(f"{code}(+{code_added}日)")
                            print(f"[停止於 {label}] {stop_reason}")
                            if p_codes:
                                print(f"[本輪補齊清單] {', '.join(p_codes[:40])}{' ...' if len(p_codes) > 40 else ''}")
                            return
                        dt = b["date"]
                        try:
                            ticks = api.ticks(contract=contract, date=dt)
                            is_recent_20 = dt in recent_20_dates
                            is_recent_5 = dt in {x.get("date") for x in bars[-5:]}
                            res = classify_ticks(ticks, include_candles=False, include_flow=is_recent_5, day_close=float(b.get("close") or 0), day_vol_lots=float(b.get("volume") or 0))
                            if res:
                                write_l2_fields(b, res)
                                write_l2_minute_flows(sdata, dt, res, is_recent_20=is_recent_20)
                                if is_recent_5:
                                    write_shioaji_intraday_flow(sdata, dt, res, keep_days=5)
                                modified = True
                                code_added += 1
                                fetched_sd += 1
                                p_ok += 1
                                total_ticks += res["ticks"]
                        except Exception:
                            pass
                        time.sleep(0.21)
                    if modified:
                        save_stock(sp, sdata)
                        updated_files += 1
                        p_stocks += 1
                        p_codes.append(f"{code}(+{code_added}日)")
                print(f"[{label} 完成] 補寫 {p_stocks} 檔、共 {p_ok} 股日")
                if p_codes:
                    print(f"[本輪補齊清單] {', '.join(p_codes[:40])}{' ...' if len(p_codes) > 40 else ''}")

            # Step 1: 上市/上櫃普通股依熱門/大動作活躍排序，直接單階段補滿 hist_target（預設 200 交易日）
            run_backfill_phase(f"Step 1: 上市櫃熱門優先直補 {hist_target}日", common_codes, hist_target)
            # Step 2: ETF 依熱門活躍排序，直接補滿 hist_target（預設 200 交易日）
            run_backfill_phase(f"Step 2: ETF 熱門優先直補 {hist_target}日", etf_codes, hist_target)

        # 寫出 orderflow.json
        tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        of_payload = {
            "source": "sinopac_shioaji",
            "date": latest_date_seen or last_weekday_tw(),
            "updated_at": tw_now,
            "count": len(stocks_of_out),
            "stocks": stocks_of_out,
        }
        of_path.write_text(json.dumps(of_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        elapsed = time.time() - t_start
        u_after = get_usage_mb(api)
        print("\n========== 執行與流量實測統計 ==========")
        print(f"模式：{mode} | 總耗時：{elapsed:.1f} 秒 | 抓取股日數：{fetched_sd} | 總 ticks：{total_ticks:,}")
        print(f"更新日K檔數：{updated_files} | orderflow.json：{len(stocks_of_out)} 檔 ({of_path.stat().st_size:,} bytes)")
        if u_before and u_after:
            delta_mb = max(0.0, u_after[0] - u_before[0])
            print(f"[用量-結束] 已用 {u_after[0]:.2f} MB / 上限 {u_after[1]:.0f} MB / 剩餘 {u_after[2]:.2f} MB")
            print(f"[本次實耗流量] {delta_mb:.2f} MB")
            if fetched_sd > 0 and delta_mb > 0:
                print(f"[平均每檔每日] {delta_mb / fetched_sd:.4f} MB/stock-day")
        if stop_reason:
            print(f"[優雅停機原因] {stop_reason}")
        print("========================================")
    finally:
        try:
            api.logout()
            print("[Shioaji] 已登出。")
        except Exception:
            pass


if __name__ == "__main__":
    main()
