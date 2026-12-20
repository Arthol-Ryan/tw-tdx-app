#!/usr/bin/env python3
"""
全市場 (2,339 檔) 集保 51 週歷史 + dailyBars.tdcc 同步斷點續傳批次爬蟲
======================================================================
- 自動掃描 docs/data/stocks/*.json，跳過已經有 >= 45 週 tdccHistory 的個股
- 每次執行處理 --batch-size 檔（預設 150 檔，4 執行緒並發，約 10~15 分鐘）
- 同時把 51 週集保寫入 payload["tdccHistory"]，並把每週 bins 精準同步至對應日期的 dailyBars[i]["tdcc"]
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import time
from pathlib import Path
from typing import Any

import requests

TDCC_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def init_tdcc_session(session: requests.Session) -> tuple[str, str, list[str]]:
    r = session.get(TDCC_URL, timeout=20)
    r.raise_for_status()
    tok_m = re.search(r'name="SYNCHRONIZER_TOKEN"\s+value="([^"]+)"', r.text)
    uri_m = re.search(r'name="SYNCHRONIZER_URI"\s+value="([^"]+)"', r.text)
    dates = re.findall(r'<option[^>]*value="(202\d{5})"', r.text)
    return (
        tok_m.group(1) if tok_m else "",
        uri_m.group(1) if uri_m else "/portal/zh/smWeb/qryStock",
        list(dict.fromkeys(dates)),
    )


def sync_tdcc_to_bars(bars: list[dict[str, Any]], hist: list[dict[str, Any]]) -> None:
    if not bars or not hist:
        return
    hi = 0
    for b in bars:
        d = str(b.get("date") or "")[:10]
        if not d:
            continue
        while hi + 1 < len(hist) and hist[hi + 1]["date"] <= d:
            hi += 1
        if hist[hi]["date"] <= d:
            b["tdcc"] = hist[hi]["bins"]


def fetch_one_stock_tdcc(code: str, max_weeks: int = 52, delay: float = 0.22) -> tuple[str, list[dict[str, Any]]]:
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    try:
        token, uri, avail_dates = init_tdcc_session(session)
    except Exception:
        return code, []
    if not avail_dates:
        return code, []

    target_dates = list(reversed(avail_dates[:max_weeks]))
    out: list[dict[str, Any]] = []
    for ymd in target_dates:
        payload = {
            "SYNCHRONIZER_TOKEN": token,
            "SYNCHRONIZER_URI": uri,
            "method": "submit",
            "firDate": ymd,
            "scaDate": ymd,
            "sqlMethod": "StockNo",
            "stockNo": code,
            "stockName": "",
        }
        for attempt in range(3):
            try:
                r = session.post(TDCC_URL, data=payload, timeout=18)
                r.raise_for_status()
                tok_m = re.search(r'name="SYNCHRONIZER_TOKEN"\s+value="([^"]+)"', r.text)
                if tok_m:
                    token = tok_m.group(1)
                matches = re.findall(
                    r"<tr[^>]*>\s*<td[^>]*>(\d{1,2})</td>\s*<td[^>]*>([^<]+)</td>\s*<td[^>]*>([^<]+)</td>\s*<td[^>]*>([^<]+)</td>\s*<td[^>]*>([^<]+)</td>",
                    r.text,
                )
                levels = [0.0] * 15
                for lv_s, _, _, _, pct_s in matches:
                    lv = int(lv_s)
                    if 1 <= lv <= 15:
                        levels[lv - 1] = round(float(pct_s.replace(",", "").strip()), 2)
                if sum(levels) > 0:
                    out.append({"date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}", "bins": levels})
                break
            except Exception:
                time.sleep(1.0)
        time.sleep(delay)
    return code, out


def main() -> None:
    parser = argparse.ArgumentParser(description="全市場集保 51 週斷點續傳批次爬蟲")
    parser.add_argument("--batch-size", type=int, default=150)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--weeks", type=int, default=52)
    parser.add_argument("--data-dir", default="docs/data/stocks")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    all_files = sorted(data_dir.glob("*.json"))

    # 先同步所有已經有 tdccHistory 的檔案，確保 dailyBars.tdcc 100% 一致；並收集尚未滿 45 週的待補清單
    pending: list[Path] = []
    synced_existing = 0
    for spath in all_files:
        code = spath.stem
        if not re.fullmatch(r"\d{4}", code):
            continue
        payload = json.loads(spath.read_text(encoding="utf-8"))
        hist = payload.get("tdccHistory") if isinstance(payload.get("tdccHistory"), list) else []
        valid_hist = sorted(
            [h for h in hist if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list) and len(h["bins"]) == 15],
            key=lambda x: str(x["date"]),
        )
        if len(valid_hist) >= 45:
            bars = payload.get("dailyBars") or []
            if bars and not bars[max(0, len(bars) - 20)].get("tdcc"):
                sync_tdcc_to_bars(bars, valid_hist)
                spath.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                synced_existing += 1
        elif payload.get("tdccBackfillDone"):
            continue
        else:
            pending.append(spath)

    print(f"=== 全市場集保斷點續傳：待補 {len(pending)} 檔 | 本次處理上限 {args.batch_size} 檔 | 已同步舊檔 {synced_existing} 檔 ===")
    if not pending:
        print("🎉 全市場集保已 100% 完成！")
        return

    batch = pending[: args.batch_size]
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one_stock_tdcc, p.stem, args.weeks): p for p in batch}
        for fut in as_completed(futs):
            spath = futs[fut]
            code, new_hist = fut.result()
            payload = json.loads(spath.read_text(encoding="utf-8"))
            bars = payload.get("dailyBars") or []
            if new_hist:
                existing = payload.get("tdccHistory") if isinstance(payload.get("tdccHistory"), list) else []
                by_d = {
                    str(h["date"]): h["bins"]
                    for h in existing
                    if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list)
                }
                for item in new_hist:
                    by_d[item["date"]] = item["bins"]
                merged = [{"date": d, "bins": by_d[d]} for d in sorted(by_d.keys())[-52:]]
                payload["tdccHistory"] = merged
                sync_tdcc_to_bars(bars, merged)
            payload["tdccBackfillDone"] = True
            spath.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            done += 1
            if done % 25 == 0 or done == len(batch):
                print(f"  [TDCC 批次] {done}/{len(batch)}（最新 {code}: {len(new_hist)} 週）", flush=True)

    print(f"\n✅ 本批次完成 {done} 檔，剩餘待補約 {max(0, len(pending) - len(batch))} 檔。")


if __name__ == "__main__":
    main()
