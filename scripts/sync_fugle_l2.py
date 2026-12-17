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
