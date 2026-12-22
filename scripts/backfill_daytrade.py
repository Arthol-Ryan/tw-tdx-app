#!/usr/bin/env python3
"""Backfill official TWSE/TPEx historical day-trade statistics (dayTradeVol, dayTradeAmt, dayTradeRatio)."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

TW_TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def _parse_num(v: Any) -> float:
    if v is None:
        return 0.0
    s = str(v).replace(",", "").replace(" ", "").strip()
    if not s or s in ("-", "--", "N/A"):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def fetch_twse_daytrade(session: requests.Session, iso: str) -> dict[str, tuple[float, int]]:
    ds = iso.replace("-", "")
    url = f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?date={ds}&selectType=All&response=json"
    out: dict[str, tuple[float, int]] = {}
    for attempt in range(2):
        try:
            r = session.get(url, timeout=20)
            if not r.ok:
                time.sleep(0.8)
                continue
            j = r.json()
            if j.get("stat") != "OK":
                return out
            tables = j.get("tables") or []
            rows = (tables[1].get("data") if len(tables) > 1 else None) or []
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                code = str(row[0] or "").strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                shares = _parse_num(row[3])
                buy_amt = _parse_num(row[4])
                sell_amt = _parse_num(row[5])
                dt_lots = round(shares / 1000.0, 2)
                dt_amt = int(round((buy_amt + sell_amt) / 2.0)) if (buy_amt + sell_amt) > 0 else 0
                if dt_lots > 0 or dt_amt > 0:
                    out[code] = (dt_lots, dt_amt)
            return out
        except Exception as exc:
            if attempt == 1:
                print(f"[警告] TWSE 當沖 {iso} 失敗: {exc}")
            time.sleep(1.0)
    return out


def fetch_tpex_daytrade(session: requests.Session, iso: str) -> dict[str, tuple[float, int]]:
    y, m, d = iso.split("-")
    url = f"https://www.tpex.org.tw/www/zh-tw/intraday/stat?date={y}/{m}/{d}&type=Daily&response=json"
    out: dict[str, tuple[float, int]] = {}
    for attempt in range(2):
        try:
            r = session.get(url, timeout=20)
            if not r.ok:
                time.sleep(0.8)
                continue
            j = r.json()
            tables = j.get("tables") or []
            rows = (tables[1].get("data") if len(tables) > 1 else None) or []
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                code = str(row[0] or "").strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                shares = _parse_num(row[3])
                buy_amt = _parse_num(row[4])
                sell_amt = _parse_num(row[5])
                dt_lots = round(shares / 1000.0, 2)
                dt_amt = int(round((buy_amt + sell_amt) / 2.0)) if (buy_amt + sell_amt) > 0 else 0
                if dt_lots > 0 or dt_amt > 0:
                    out[code] = (dt_lots, dt_amt)
            return out
        except Exception as exc:
            if attempt == 1:
                print(f"[警告] TPEx 當沖 {iso} 失敗: {exc}")
            time.sleep(1.0)
    return out


def main() -> None:
    stocks_dir = Path("docs/data/stocks")
    start_date = (os.getenv("DT_START_DATE") or "2026-01-01").strip()
    end_date = (os.getenv("DT_END_DATE") or datetime.now(TW_TZ).strftime("%Y-%m-%d")).strip()
    codes_env = (os.getenv("DT_CODES") or "").strip()
    target_codes = [c.strip() for c in codes_env.split(",") if c.strip()] if codes_env else []
    only_missing = (os.getenv("DT_ONLY_MISSING") or "1").strip() != "0"

    if target_codes:
        files = [stocks_dir / f"{c}.json" for c in target_codes if (stocks_dir / f"{c}.json").exists()]
    else:
        files = sorted(p for p in stocks_dir.glob("*.json") if re.fullmatch(r"\d{4}", p.stem))

    print(f"[當沖回補] 目標檔數: {len(files)} | 區間: {start_date} ~ {end_date} | 僅補缺漏: {only_missing}")
    if not files:
        print("[當沖回補] 無符合檔案，結束。")
        return

    # 載入目標股票資料與缺漏日期集合
    loaded: dict[str, tuple[Path, dict[str, Any], dict[str, dict[str, Any]]]] = {}
    need_dates: set[str] = set()
    for fp in files:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        bars = data.get("dailyBars")
        if not isinstance(bars, list) or not bars:
            continue
        bmap: dict[str, dict[str, Any]] = {}
        for b in bars:
            dt = str(b.get("date") or "")[:10]
            if start_date <= dt <= end_date:
                bmap[dt] = b
                has_dt = isinstance(b.get("dayTradeVol"), (int, float)) and b["dayTradeVol"] > 0
                if not only_missing or not has_dt:
                    need_dates.add(dt)
        if bmap:
            loaded[fp.stem] = (fp, data, bmap)

    dates_sorted = sorted(need_dates)
    print(f"[當沖回補] 需抓取交易日數: {len(dates_sorted)} 日 ({dates_sorted[0]} ~ {dates_sorted[-1]})" if dates_sorted else "[當沖回補] 全部日期皆已有當沖資料。")
    if not dates_sorted:
        return

    session = requests.Session()
    session.headers.update({"User-Agent": UA})

    updated_codes: set[str] = set()
    total_cells = 0
    for idx, iso in enumerate(dates_sorted, 1):
        tw_map = fetch_twse_daytrade(session, iso)
        tp_map = fetch_tpex_daytrade(session, iso)
        merged = {**tw_map, **tp_map}
        day_hits = 0
        for code, (fp, data, bmap) in loaded.items():
            b = bmap.get(iso)
            if b is None:
                continue
            info = merged.get(code)
            if not info:
                continue
            dt_lots, dt_amt = info
            tot_vol = float(b.get("volume") or 0)
            if dt_amt <= 0 and dt_lots > 0 and float(b.get("close") or 0) > 0:
                dt_amt = int(round(dt_lots * float(b["close"]) * 1000.0))
            b["dayTradeVol"] = round(dt_lots, 2)
            b["dayTradeAmt"] = dt_amt
            b["dayTradeRatio"] = round(min(100.0, (dt_lots / tot_vol) * 100.0), 2) if tot_vol > 0 else 0.0
            updated_codes.add(code)
            total_cells += 1
            day_hits += 1
        if idx % 20 == 0 or idx == 1 or idx == len(dates_sorted):
            print(f"  [{idx}/{len(dates_sorted)}] {iso}: TWSE={len(tw_map)} TPEx={len(tp_map)} 寫入={day_hits}")
        time.sleep(0.28)

    for code in sorted(updated_codes):
        fp, data, _ = loaded[code]
        fp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    print(f"[當沖回補完成] 更新檔案數: {len(updated_codes)} | 寫入筆數: {total_cells}")


if __name__ == "__main__":
    main()
