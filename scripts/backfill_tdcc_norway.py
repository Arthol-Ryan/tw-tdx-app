#!/usr/bin/env python3
"""
低頻禮貌型集保歷史回補腳本（來源：神秘金字塔 norway.twsthr.info）
- 不覆蓋集保官網原有的完整 15 級距資料（僅補齊 tdccHistory 中缺漏的更早期週次，通常可回溯至 2023-09）。
- 支援自選清單優先（WATCHLIST_CODES），再分批回補資料庫其餘個股，並將進度紀錄於 docs/data/tdcc_norway_state.json。
- 每檔請求間隔預設 4.0 秒（低頻單執行緒，避免觸發網站限流）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
STOCKS_DIR = ROOT_DIR / "docs" / "data" / "stocks"
STATE_FILE = ROOT_DIR / "docs" / "data" / "tdcc_norway_state.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
DEFAULT_WATCHLIST = [
    "00850", "5410", "3006", "8112", "4770", "3264", "6239",
    "3036", "2316", "6640", "8358", "2472", "1773"
]


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"done": [], "updated_at": "", "last_batch_added": 0}


def save_state(state: dict[str, Any]) -> None:
    state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_float(txt: str) -> float:
    cleaned = re.sub(r"[^0-9.\-]", "", txt or "")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def parse_int(txt: str) -> int:
    cleaned = re.sub(r"[^0-9]", "", txt or "")
    try:
        return int(cleaned)
    except ValueError:
        return 0


def fetch_norway_history(code: str) -> list[dict[str, Any]]:
    url = f"https://norway.twsthr.info/StockHolders.aspx?STOCK={code}"
    res = subprocess.run(
        ["curl", "-sSL", "--compressed", "--max-time", "25", "-A", UA, url],
        capture_output=True,
    )
    if res.returncode != 0 or not res.stdout:
        return []
    html = res.stdout.decode("utf-8", errors="replace")

    rows = re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html)
    out: list[dict[str, Any]] = []
    seen_dates: set[str] = set()

    for row in rows:
        raw_cells = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", row)
        cells = [re.sub(r"<[^>]+>|&nbsp;|\s+", " ", c).strip() for c in raw_cells]
        cells = [c for c in cells if c]
        if len(cells) < 12:
            continue
        date_idx = -1
        for i in range(min(3, len(cells))):
            if re.fullmatch(r"202\d{5}", cells[i]):
                date_idx = i
                break
        if date_idx == -1 or len(cells) < date_idx + 12:
            continue

        d_raw = cells[date_idx]
        d_iso = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
        if d_iso in seen_dates:
            continue
        seen_dates.add(d_iso)

        # Columns after date:
        # +1 集保總張數, +2 總股東人數, +3 平均張數/人, +4 >400張張數, +5 >400張%, +6 >400張人數,
        # +7 400-600人, +8 600-800人, +9 800-1000人, +10 >1000人, +11 >1000張%
        total_cnt = parse_int(cells[date_idx + 2])
        big400_pct = parse_float(cells[date_idx + 5])
        big400_cnt = parse_int(cells[date_idx + 6])
        c400_600 = parse_int(cells[date_idx + 7])
        c600_800 = parse_int(cells[date_idx + 8])
        c800_1000 = parse_int(cells[date_idx + 9])
        c1000_plus = parse_int(cells[date_idx + 10])
        big1000_pct = parse_float(cells[date_idx + 11])

        if big400_pct <= 0 and big1000_pct <= 0:
            continue

        # Store in compatible 15-bin format so frontend big-holder line (sum(bins[11:])) works seamlessly.
        # bins[11] holds (400-1000 lots %), bins[14] holds (>1000 lots %), bins[0..10] remain 0 with src='norway'.
        b_400_1000 = max(0.0, round(big400_pct - big1000_pct, 2))
        bins = [0.0] * 15
        bins[11] = b_400_1000
        bins[14] = round(big1000_pct, 2)

        cnts = [0] * 15
        cnts[0] = max(0, total_cnt - big400_cnt)
        cnts[11] = c400_600
        cnts[12] = c600_800
        cnts[13] = c800_1000
        cnts[14] = c1000_plus

        out.append({
            "date": d_iso,
            "bins": bins,
            "cnts": cnts,
            "src": "norway",
        })

    out.sort(key=lambda x: x["date"])
    return out


def merge_into_stock(code: str, norway_rows: list[dict[str, Any]]) -> int:
    path = STOCKS_DIR / f"{code}.json"
    if not path.exists() or not norway_rows:
        return 0
    data = json.loads(path.read_text(encoding="utf-8"))
    hist: list[dict[str, Any]] = list(data.get("tdccHistory") or [])
    existing_dates = {str(h.get("date") or "")[:10] for h in hist}

    added = 0
    for row in norway_rows:
        if row["date"] not in existing_dates:
            hist.append(row)
            existing_dates.add(row["date"])
            added += 1

    if added > 0:
        hist.sort(key=lambda x: str(x.get("date") or ""))
        data["tdccHistory"] = hist
        path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return added


def main() -> None:
    batch_size = int(os.environ.get("BATCH_SIZE", "180"))
    delay_sec = float(os.environ.get("DELAY_SEC", "4.0"))
    priority = os.environ.get("PRIORITY", "auto").strip().lower()
    codes_env = os.environ.get("CODES", "").strip()

    state = load_state()
    done_set = set(state.get("done") or [])

    all_codes = sorted(
        f[:-5] for f in os.listdir(STOCKS_DIR)
        if f.endswith(".json") and re.fullmatch(r"\d{4,6}[A-Z]?", f[:-5])
    )

    if codes_env:
        targets = [c.strip() for c in codes_env.split(",") if c.strip() and (STOCKS_DIR / f"{c.strip()}.json").exists()]
    elif priority == "watchlist":
        targets = [c for c in DEFAULT_WATCHLIST if (STOCKS_DIR / f"{c}.json").exists()]
    else:
        wl_todo = [c for c in DEFAULT_WATCHLIST if c not in done_set and (STOCKS_DIR / f"{c}.json").exists()]
        rest_todo = [c for c in all_codes if c not in done_set and c not in DEFAULT_WATCHLIST]
        targets = (wl_todo + rest_todo)[:batch_size]

    if not targets:
        print("[TDCC Norway] 所有股票皆已完成回補！")
        return

    print(f"[TDCC Norway] 本批目標 {len(targets)} 檔，間隔 {delay_sec:.1f}s，已完成進度 {len(done_set)}/{len(all_codes)}", flush=True)
    t_start = time.time()
    total_added_weeks = 0
    updated_files = 0

    for idx, code in enumerate(targets, 1):
        t0 = time.time()
        try:
            rows = fetch_norway_history(code)
            added = merge_into_stock(code, rows)
            total_added_weeks += added
            if added > 0:
                updated_files += 1
            done_set.add(code)
            dt = time.time() - t0
            print(
                f"  [{idx:3d}/{len(targets)}] {code}: 抓到 {len(rows):3d} 週，新補 {added:3d} 週 ({dt:.2f}s)",
                flush=True,
            )
        except Exception as exc:
            print(f"  [{idx:3d}/{len(targets)}] {code}: 錯誤 {exc}", flush=True)

        if idx < len(targets):
            time.sleep(delay_sec)

    elapsed = time.time() - t_start
    state["done"] = sorted(done_set)
    state["last_batch_added"] = total_added_weeks
    state["last_batch_elapsed_sec"] = round(elapsed, 1)
    save_state(state)

    remaining = max(0, len(all_codes) - len(done_set))
    avg_per = elapsed / max(1, len(targets))
    eta_hr = (remaining * avg_per) / 3600.0
    print(
        f"[TDCC Norway 完成] 更新 {updated_files} 檔 / 新增 {total_added_weeks} 週 | 耗時 {elapsed:.1f}s (均 {avg_per:.2f}s/檔) | 剩餘 {remaining} 檔 (預估還需 {eta_hr:.2f} 小時)",
        flush=True,
    )


if __name__ == "__main__":
    main()
