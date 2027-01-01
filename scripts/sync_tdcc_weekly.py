#!/usr/bin/env python3
"""
每週集保股權分散表（TDCC）專屬同步腳本
- 僅於「該週最後交易日的隔天早上」執行一次抓取（正常週為週六 09:00；遇週五休市則為週五 09:00；連假長週自動順推）。
- 支援 FORCE_TDCC=1 手動強制抓取；已有該週期資料則自動跳過不重複寫入。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any

import pandas as pd
import requests

TW_TZ = timezone(timedelta(hours=8))
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
STOCKS_DIR = DATA_DIR / "stocks"
TDCC_CSV_URL = "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5"

# 臺灣證券交易所 2026–2027 國定休市日表（不含例行週六日）
TW_MARKET_HOLIDAYS = {
    # 2026
    "2026-01-01", "2026-02-12", "2026-02-13", "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-02-27", "2026-04-03", "2026-04-06", "2026-05-01", "2026-06-19", "2026-09-25", "2026-09-28",
    "2026-10-09", "2026-10-26", "2026-12-25",
    # 2027
    "2027-01-01", "2027-02-02", "2027-02-03", "2027-02-04", "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10",
    "2027-03-01", "2027-04-05", "2027-04-06", "2027-04-30", "2027-06-09", "2027-09-15", "2027-09-28",
    "2027-10-11", "2027-10-25", "2027-12-24",
}


def is_trading_day(d: datetime) -> bool:
    if d.weekday() >= 5:
        return False
    return d.strftime("%Y-%m-%d") not in TW_MARKET_HOLIDAYS


def is_morning_after_last_trading_day_of_week(today: datetime) -> bool:
    """判斷今天是否正好是『本週最後一個交易日的隔天』：昨天有開盤，且今天至本週日不再有交易日。"""
    yesterday = today - timedelta(days=1)
    if not is_trading_day(yesterday):
        return False
    # 檢查今天到本週日 (weekday 6) 是否皆休市
    days_to_sunday = 6 - today.weekday()
    for offset in range(0, days_to_sunday + 1):
        if is_trading_day(today + timedelta(days=offset)):
            return False
    return True


def fetch_tdcc_csv() -> tuple[dict[str, dict[str, Any]], str]:
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; tw-tdx-app/1.0)"})
    out: dict[str, dict[str, Any]] = {}
    tdcc_date = ""
    for attempt in range(3):
        try:
            chunks = []
            with session.get(TDCC_CSV_URL, timeout=(15, 60), stream=True) as r:
                r.raise_for_status()
                for chunk in r.iter_content(chunk_size=65536):
                    if chunk:
                        chunks.append(chunk)
            raw = b"".join(chunks).decode("utf-8-sig", errors="ignore")
            if "," not in raw:
                continue
            df = pd.read_csv(StringIO(raw))
            if not df.empty:
                d_raw = re.sub(r"\D", "", str(df.iloc[0, 0]))
                if len(d_raw) == 8:
                    tdcc_date = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
            for code, grp in df.groupby(df.columns[1]):
                stk = str(code).strip()
                if not re.fullmatch(r"\d{4,6}[A-Z]?", stk):
                    continue
                levels = [0.0] * 15
                cnts = [0] * 15
                for _, row in grp.iterrows():
                    try:
                        lv = int(row.iloc[2])
                    except Exception:
                        continue
                    if 1 <= lv <= 15:
                        try:
                            levels[lv - 1] = round(float(row.iloc[5]), 2)
                        except Exception:
                            levels[lv - 1] = 0.0
                        try:
                            cnts[lv - 1] = int(float(row.iloc[3]))
                        except Exception:
                            cnts[lv - 1] = 0
                if sum(levels) > 0:
                    out[stk] = {"bins": levels, "cnts": cnts}
            if out:
                print(f"[TDCC 週同步] 成功下載 {len(out)} 檔 15 級距持股分佈（資料日期：{tdcc_date}）。")
                return out, tdcc_date
        except Exception as e:
            print(f"[TDCC 週同步] 第 {attempt + 1} 次下載失敗：{e}")
    return out, tdcc_date


def main() -> None:
    now_tw = datetime.now(TW_TZ)
    force = os.getenv("FORCE_TDCC", "").strip() == "1"
    if not force and not is_morning_after_last_trading_day_of_week(now_tw):
        print(f"[TDCC 週同步] 今日 {now_tw.strftime('%Y-%m-%d')} 非『本週最後交易日之隔天』，跳過不抓取（零浪費）。")
        return

    tdcc_map, tdcc_date = fetch_tdcc_csv()
    if not tdcc_map or not tdcc_date:
        print("[TDCC 週同步] 未取得有效集保資料，略過寫入。")
        return

    updated = 0
    skipped = 0
    for sp in sorted(STOCKS_DIR.glob("*.json")):
        code = sp.stem
        tdcc = tdcc_map.get(code)
        if not tdcc:
            continue
        try:
            payload = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            continue
        bars = payload.get("dailyBars")
        if not isinstance(bars, list) or not bars:
            continue

        hist = payload.get("tdccHistory")
        if not isinstance(hist, list):
            hist = []
        by_d: dict[str, dict[str, Any]] = {}
        for h in hist:
            if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list):
                by_d[str(h["date"])] = h

        tdcc_bins = tdcc["bins"]
        tdcc_cnts = tdcc.get("cnts")
        already_same = (
            tdcc_date in by_d
            and by_d[tdcc_date].get("bins") == tdcc_bins
            and bars[-1].get("tdcc") == tdcc_bins
        )
        if already_same and not force:
            skipped += 1
            continue

        entry: dict[str, Any] = {"date": tdcc_date, "bins": tdcc_bins}
        if tdcc_cnts:
            entry["cnts"] = tdcc_cnts
        by_d[tdcc_date] = entry
        payload["tdccHistory"] = [by_d[d] for d in sorted(by_d.keys())[-52:]]

        # 同步寫入該集保日期（以及其後尚無更新週次的最新日K）
        for b in bars[-10:]:
            if str(b.get("date") or "") >= tdcc_date:
                b["tdcc"] = tdcc_bins
                if tdcc_cnts:
                    b["tdccCnt"] = tdcc_cnts
        bars[-1]["tdcc"] = tdcc_bins
        if tdcc_cnts:
            bars[-1]["tdccCnt"] = tdcc_cnts

        sp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        updated += 1

    print(f"[TDCC 週同步完成] 期別 {tdcc_date}：更新 {updated} 檔 / 已有略過 {skipped} 檔。")


if __name__ == "__main__":
    main()
