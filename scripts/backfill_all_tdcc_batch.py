#!/usr/bin/env python3
"""
全市場 (2,339 檔) 集保 51 週歷史（含 15 級距持股% + 人數）與 dailyBars 同步斷點續傳批次爬蟲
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
PRIORITY_CODES = ["3006", "8112", "5410", "2316", "8261", "2472", "2610", "8028"]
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
            if isinstance(hist[hi].get("cnts"), list) and len(hist[hi]["cnts"]) == 15:
                b["tdccCnt"] = hist[hi]["cnts"]


def fetch_one_stock_tdcc(code: str, max_weeks: int = 52, delay: float = 0.20) -> tuple[str, list[dict[str, Any]]]:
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
        for _ in range(3):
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
                cnts = [0] * 15
                for lv_s, _, cnt_s, _, pct_s in matches:
                    lv = int(lv_s)
                    if 1 <= lv <= 15:
                        cnts[lv - 1] = int(round(float(cnt_s.replace(",", "").strip() or 0)))
                        levels[lv - 1] = round(float(pct_s.replace(",", "").strip() or 0), 2)
                if sum(levels) > 0:
                    out.append({"date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}", "bins": levels, "cnts": cnts})
                break
            except Exception:
                time.sleep(1.0)
        time.sleep(delay)
    return code, out


def main() -> None:
    parser = argparse.ArgumentParser(description="全市場集保 51 週（含人數）斷點續傳批次爬蟲")
    parser.add_argument("--batch-size", type=int, default=150)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--weeks", type=int, default=52)
    parser.add_argument("--data-dir", default="docs/data/stocks")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    all_files = sorted(data_dir.glob("*.json"))

    prio_pending: list[Path] = []
    other_pending: list[Path] = []
    for spath in all_files:
        code = spath.stem
        if not re.fullmatch(r"\d{4}", code):
            continue
        payload = json.loads(spath.read_text(encoding="utf-8"))
        hist = payload.get("tdccHistory") if isinstance(payload.get("tdccHistory"), list) else []
        with_cnts = [h for h in hist if isinstance(h, dict) and isinstance(h.get("cnts"), list) and len(h["cnts"]) == 15]
        if len(with_cnts) >= 45 or payload.get("tdccCntBackfillDone"):
            continue
        if code in PRIORITY_CODES:
            prio_pending.append(spath)
        else:
            other_pending.append(spath)

    pending = prio_pending + other_pending
    print(f"=== 全市場集保（含大戶/散戶/總人數）斷點續傳：待補 {len(pending)} 檔（優先自選 {len(prio_pending)} 檔）| 本次上限 {args.batch_size} 檔 ===")
    if not pending:
        print("🎉 全市場集保（含人數）已 100% 完成！")
        Path("/tmp/tdcc_all_done").write_text("done\n", encoding="utf-8")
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
                by_d: dict[str, dict[str, Any]] = {}
                for h in existing:
                    if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list):
                        by_d[str(h["date"])] = h
                for item in new_hist:
                    by_d[item["date"]] = item
                merged = [by_d[d] for d in sorted(by_d.keys())[-52:]]
                payload["tdccHistory"] = merged
                sync_tdcc_to_bars(bars, merged)
            payload["tdccCntBackfillDone"] = True
            spath.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            done += 1
            if done % 25 == 0 or done == len(batch):
                print(f"  [TDCC 批次] {done}/{len(batch)}（最新 {code}: {len(new_hist)} 週含人數）", flush=True)

    rem = max(0, len(pending) - len(batch))
    print(f"\n✅ 本批次完成 {done} 檔，剩餘待補約 {rem} 檔。")
    if rem == 0:
        print("🎉 最後一批集保回補完成，將自動停用 30 分鐘批次排程！")
        Path("/tmp/tdcc_all_done").write_text("done\n", encoding="utf-8")


if __name__ == "__main__":
    main()
