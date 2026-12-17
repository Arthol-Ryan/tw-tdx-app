#!/usr/bin/env python3
"""使用 Fugle 富果免費行情 API 計算每日真實「內外盤淨流比 (l2Ratio)」。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import requests
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"
STOCKS_DIR = ROOT_DIR / "docs" / "data" / "stocks"
FUGLE_TRADES_URL = "https://api.fugle.tw/marketdata/v1.0/stock/intraday/trades/{symbol}"


def fetch_l2_ratio(session: requests.Session, api_key: str, code: str, max_pages: int = 8) -> tuple[str, float | None]:
    headers = {"X-API-KEY": api_key}
    buy_amt = 0.0
    sell_amt = 0.0
    total_shares = 0.0
    last_price = 0.0
    trade_date = ""
    limit = 500
    offset = 0

    for _ in range(max_pages):
        r = session.get(
            FUGLE_TRADES_URL.format(symbol=code),
            headers=headers,
            params={"limit": limit, "offset": offset},
            timeout=15,
        )
        if r.status_code == 429:
            time.sleep(5)
            continue
        if r.status_code != 200:
            break
        body = r.json()
        trade_date = body.get("date") or trade_date
        rows = body.get("data") or []
        if not rows:
            break

        for t in rows:
            price = float(t.get("price") or 0)
            size = float(t.get("size") or 0)
            if price <= 0 or size <= 0:
                continue
            if last_price <= 0:
                last_price = price
            bid = t.get("bid")
            ask = t.get("ask")
            if bid is None or ask is None:
                continue
            amt = price * size * 1000.0
            total_shares += size * 1000.0
            if price >= float(ask):
                buy_amt += amt
            elif price <= float(bid):
                sell_amt += amt

        if len(rows) < limit:
            break
        offset += limit
        time.sleep(1.05)

    if total_shares <= 0 or last_price <= 0 or not trade_date:
        return trade_date, None
    ratio = (buy_amt - sell_amt) / (last_price * total_shares)
    return trade_date, round(ratio, 5)



def fetch_fugle_intraday_1m(session: requests.Session, code: str, api_key: str) -> tuple[str, list[list]]:
    """透過 Fugle Marketdata v1.0 抓取當日真實 1 分 K（時間、價格、張數），供前端分時圖使用。"""
    url = f"https://api.fugle.tw/marketdata/v1.0/stock/intraday/candles/{code}"
    headers = {"X-API-KEY": api_key}
    try:
        r = session.get(url, params={"timeframe": "1"}, headers=headers, timeout=15)
        if r.status_code != 200:
            return "", []
        payload = r.json()
        trade_date = str(payload.get("date") or "")[:10]
        rows = payload.get("data") or []
        if not rows:
            return "", []
        pts = []
        for row in rows:
            dt_s = str(row.get("date") or "")
            # ISO 格式如 2026-12-17T09:00:00.000+08:00
            if not trade_date and len(dt_s) >= 10:
                trade_date = dt_s[:10]
            t_hm = dt_s[11:16] if "T" in dt_s else dt_s[-5:]
            price = row.get("close")
            if price is None:
                continue
            vol_sh = float(row.get("volume") or 0)
            vol_lots = round(vol_sh / 1000.0, 2) if vol_sh >= 100 else round(vol_sh, 2)
            pts.append([t_hm, round(float(price), 2), vol_lots])
        return trade_date, pts
    except Exception:
        return "", []


def merge_intraday_20d(stock_obj: dict, trade_date: str, pts: list[list], max_days: int = 20) -> bool:
    """將當日 1 分 K 寫入 stock_obj['intraday1m'] 並僅保留最近 max_days (20) 個交易日。"""
    if not trade_date or not pts:
        return False
    store = stock_obj.get("intraday1m")
    if not isinstance(store, dict):
        store = {}
    store[trade_date] = pts
    keys = sorted(store.keys())
    if len(keys) > max_days:
        for old_k in keys[:-max_days]:
            store.pop(old_k, None)
    stock_obj["intraday1m"] = store
    return True


def fetch_fugle_order_flow(session: requests.Session, code: str, api_key: str) -> tuple[str, dict]:
    """透過 Fugle 逐筆成交紀錄依單筆成交金額分類外盤/內盤與特大單(>=300萬)/大單(100-300萬)/中單(30-100萬)/小單(<30萬)。"""
    url = f"https://api.fugle.tw/marketdata/v1.0/stock/intraday/trades/{code}"
    headers = {"X-API-KEY": api_key}
    try:
        r = session.get(url, params={"limit": 500}, headers=headers, timeout=15)
        if r.status_code != 200:
            return "", {}
        payload = r.json()
        trade_date = str(payload.get("date") or "")[:10]
        rows = payload.get("data") or []
        if not rows:
            return "", {}
        of = {"outer": 0.0, "inner": 0.0, "xlBuy": 0.0, "xlSell": 0.0, "lBuy": 0.0, "lSell": 0.0, "mBuy": 0.0, "mSell": 0.0, "sBuy": 0.0, "sSell": 0.0}
        prev_p = None
        last_side = 1
        for row in reversed(rows):
            p = row.get("price")
            sz = float(row.get("size") or row.get("volume") or 0)
            if p is None or sz <= 0:
                continue
            p = float(p)
            bid = row.get("bid")
            ask = row.get("ask")
            if ask is not None and p >= float(ask):
                side = 1
            elif bid is not None and p <= float(bid):
                side = -1
            elif prev_p is not None:
                side = 1 if p > prev_p else (-1 if p < prev_p else last_side)
            else:
                side = last_side
            prev_p = p
            last_side = side
            lots = sz / 1000.0 if sz >= 1000 and row.get("volume") and not row.get("size") else sz
            amt_wan = (p * lots) / 10.0  # 單筆成交金額（萬元台幣）
            if side >= 0:
                of["outer"] += lots
                if amt_wan >= 300.0: of["xlBuy"] += lots
                elif amt_wan >= 100.0: of["lBuy"] += lots
                elif amt_wan >= 30.0: of["mBuy"] += lots
                else: of["sBuy"] += lots
            else:
                of["inner"] += lots
                if amt_wan >= 300.0: of["xlSell"] += lots
                elif amt_wan >= 100.0: of["lSell"] += lots
                elif amt_wan >= 30.0: of["mSell"] += lots
                else: of["sSell"] += lots
        return trade_date, {k: round(v, 1) for k, v in of.items()}
    except Exception:
        return "", {}


def merge_order_flow_20d(stock_obj: dict, trade_date: str, of_dict: dict, max_days: int = 20) -> bool:
    if not trade_date or not of_dict or (of_dict.get("outer", 0) + of_dict.get("inner", 0) <= 0):
        return False
    store = stock_obj.get("orderFlow")
    if not isinstance(store, dict):
        store = {}
    store[trade_date] = of_dict
    keys = sorted(store.keys())
    if len(keys) > max_days:
        for old_k in keys[:-max_days]:
            store.pop(old_k, None)
    stock_obj["orderFlow"] = store
    return True

def main() -> None:
    api_key = os.getenv("FUGLE_API_KEY", "").strip()
    if not api_key:
        print("[Fugle] 未設定 FUGLE_API_KEY，略過內外盤 l2Ratio 計算。")
        return

    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    codes = [str(c).strip() for c in (cfg.get("intraday_codes") or []) if str(c).strip()]
    for core in ("2330", "3006", "5410", "8028"):
        if core not in codes:
            codes.append(core)

    print(f"[Fugle] 開始計算 {len(codes)} 檔重點股今日真實內外盤淨流比 (l2Ratio)...")
    session = requests.Session()
    updated = 0
    for code in codes:
        stock_file = STOCKS_DIR / f"{code}.json"
        if not stock_file.exists():
            continue
        try:
            tdate, ratio = fetch_l2_ratio(session, api_key, code)
            if ratio is None or not tdate:
                continue
            data = json.loads(stock_file.read_text(encoding="utf-8"))
            bars = data.get("dailyBars") or []
            matched = False
            for b in reversed(bars[-5:]):
                if b.get("date") == tdate:
                    b["l2Ratio"] = ratio
                    matched = True
                    break
            if matched:
                try:
                    _fs_dt, _fs_pts = fetch_fugle_intraday_1m(session, code, api_key)
                    merge_intraday_20d(data, _fs_dt, _fs_pts, max_days=20)
                    _of_dt, _of_val = fetch_fugle_order_flow(session, code, api_key)
                    merge_order_flow_20d(data, _of_dt, _of_val, max_days=20)
                except Exception:
                    pass
                stock_file.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                updated += 1
                print(f"  {code} {tdate}: l2Ratio={ratio:+.5f}")
            else:
                print(f"  {code} {tdate}: JSON 尚無該日 K 線")
        except Exception as exc:
            print(f"  [警告] {code} Fugle 抓取失敗：{exc}")
        time.sleep(1.05)

    print(f"[Fugle] 完成！已寫入 {updated}/{len(codes)} 檔今日真實 l2Ratio。")


if __name__ == "__main__":
    main()
