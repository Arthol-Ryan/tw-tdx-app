#!/usr/bin/env python3
"""
低頻禮貌型集保歷史回補腳本（來源：神秘金字塔 norway.twsthr.info）
- 使用標準 HTMLParser（支援巢狀 <table>、&nbsp; 與未閉合 <td>/<tr>）精準擷取歷週大戶持股資料列。
- 優先順序：自選股 -> 4 碼普通股 (1101~9962) -> ETF (00xxx)。
- 確認頁面正常回傳但無資料的標的會寫入 state['no_data']，避免反覆重試無資料債券 ETF。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from html.parser import HTMLParser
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

DATE_RE = re.compile(r"^(20[12]\d)[/\-]?([01]\d)[/\-]?([0-3]\d)$")


class TableRowParser(HTMLParser):
    """Stack-based HTML table row extractor that survives nested ASP.NET tables."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[tuple[str, str]]] = []
        self._row_stack: list[list[tuple[str, str]]] = []
        self._cur_cell: list[str] | None = None
        self._cur_tag: str = ""

    def _flush_cell(self) -> None:
        if self._cur_cell is not None:
            raw = "".join(self._cur_cell).replace("\xa0", " ")
            txt = re.sub(r"\s+", " ", raw).strip()
            if self._row_stack:
                self._row_stack[-1].append((self._cur_tag, txt))
            self._cur_cell = None
            self._cur_tag = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._flush_cell()
            self._row_stack.append([])
        elif t in ("td", "th"):
            self._flush_cell()
            if not self._row_stack:
                self._row_stack.append([])
            self._cur_cell = []
            self._cur_tag = t

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th"):
            self._flush_cell()
        elif t == "tr":
            self._flush_cell()
            if self._row_stack:
                row = self._row_stack.pop()
                if row:
                    self.rows.append(row)

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)

    def close(self) -> None:
        self._flush_cell()
        while self._row_stack:
            row = self._row_stack.pop()
            if row:
                self.rows.append(row)
        super().close()


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        try:
            st = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            st.setdefault("done", [])
            st.setdefault("no_data", [])
            return st
        except Exception:
            pass
    return {"done": [], "no_data": [], "updated_at": "", "last_batch_added": 0}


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


def parse_norway_html(html: str, code: str = "", debug: bool = False) -> list[dict[str, Any]]:
    parser = TableRowParser()
    parser.feed(html)
    parser.close()

    out: list[dict[str, Any]] = []
    seen_dates: set[str] = set()

    for row in parser.rows:
        td_cells = [txt for tag, txt in row if tag == "td"]
        if len(td_cells) < 10:
            continue

        date_idx = -1
        d_iso = ""
        for idx in range(min(4, len(td_cells))):
            m = DATE_RE.match(td_cells[idx])
            if m:
                date_idx = idx
                d_iso = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
                break
        if date_idx < 0 or d_iso in seen_dates:
            continue

        vals = [c for c in td_cells[date_idx:] if c != ""]
        if len(vals) < 12:
            continue
        if DATE_RE.match(vals[2]):
            continue

        total_cnt = parse_int(vals[2])
        big400_pct = parse_float(vals[5])
        big1000_pct = parse_float(vals[11])
        if total_cnt <= 0:
            continue
        if not (0.0 <= big400_pct <= 100.5) or not (0.0 <= big1000_pct <= 100.5):
            continue
        if big400_pct == 0.0 and big1000_pct == 0.0 and parse_int(vals[6]) == 0:
            if parse_int(vals[1]) <= 0:
                continue

        big400_cnt = parse_int(vals[6])
        c400_600 = parse_int(vals[7])
        c600_800 = parse_int(vals[8])
        c800_1000 = parse_int(vals[9])
        c1000_plus = parse_int(vals[10])

        seen_dates.add(d_iso)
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


def fetch_norway_history(code: str, debug: bool = False) -> tuple[list[dict[str, Any]], int]:
    url = f"https://norway.twsthr.info/StockHolders.aspx?STOCK={code}"
    res = subprocess.run(
        ["curl", "-sSL", "--compressed", "--max-time", "25", "-A", UA, url],
        capture_output=True,
    )
    if res.returncode != 0 or not res.stdout:
        return [], 0
    html = res.stdout.decode("utf-8", errors="replace")
    return parse_norway_html(html, code=code, debug=debug), len(html)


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
    batch_size = int(os.environ.get("BATCH_SIZE", "220"))
    delay_sec = float(os.environ.get("DELAY_SEC", "2.5"))
    priority = os.environ.get("PRIORITY", "auto").strip().lower()
    codes_env = os.environ.get("CODES", "").strip()
    reset_state = os.environ.get("RESET_STATE", "0") == "1"

    state = {"done": [], "no_data": [], "updated_at": "", "last_batch_added": 0} if reset_state else load_state()
    done_set = set(state.get("done") or [])
    no_data_set = set(state.get("no_data") or [])
    skip_set = done_set | no_data_set

    all_codes = sorted(
        f[:-5] for f in os.listdir(STOCKS_DIR)
        if f.endswith(".json") and re.fullmatch(r"\d{4,6}[A-Z]?", f[:-5])
    )

    if codes_env:
        targets = [c.strip() for c in codes_env.split(",") if c.strip() and (STOCKS_DIR / f"{c.strip()}.json").exists()]
    elif priority == "watchlist":
        targets = [c for c in DEFAULT_WATCHLIST if (STOCKS_DIR / f"{c}.json").exists()]
    else:
        wl_todo = [c for c in DEFAULT_WATCHLIST if c not in skip_set and (STOCKS_DIR / f"{c}.json").exists()]
        wl_set = set(DEFAULT_WATCHLIST)
        # Priority: 4-digit ordinary stocks (1101~9962) first, then ETFs (00xxx) last
        ordinary_todo = [c for c in all_codes if c not in skip_set and c not in wl_set and not c.startswith("00")]
        etf_todo = [c for c in all_codes if c not in skip_set and c not in wl_set and c.startswith("00")]
        targets = (wl_todo + ordinary_todo + etf_todo)[:batch_size]

    if not targets:
        print("[TDCC Norway] 所有股票皆已完成回補！")
        return

    print(
        f"[TDCC Norway] 本批目標 {len(targets)} 檔（優先普通股），間隔 {delay_sec:.1f}s，"
        f"已完成 {len(done_set)} / 無資料略過 {len(no_data_set)} / 總計 {len(all_codes)}",
        flush=True,
    )
    t_start = time.time()
    total_added_weeks = 0
    updated_files = 0

    for idx, code in enumerate(targets, 1):
        t0 = time.time()
        try:
            rows, html_len = fetch_norway_history(code, debug=(idx <= 2))
            added = merge_into_stock(code, rows)
            total_added_weeks += added
            if added > 0:
                updated_files += 1
            if len(rows) > 0:
                done_set.add(code)
            elif html_len >= 5000:
                # Valid page returned with 0 rows (e.g. bond/new ETF not tracked by site) -> skip next time
                no_data_set.add(code)
            dt = time.time() - t0
            rng = f" ({rows[0]['date']}~{rows[-1]['date']})" if rows else (" [無資料略過]" if html_len >= 5000 else " [連線異常重試]")
            print(
                f"  [{idx:3d}/{len(targets)}] {code}: 抓到 {len(rows):3d} 週，新補 {added:3d} 週{rng} ({dt:.2f}s)",
                flush=True,
            )
        except Exception as exc:
            print(f"  [{idx:3d}/{len(targets)}] {code}: 錯誤 {exc}", flush=True)

        if idx < len(targets):
            time.sleep(delay_sec)

    elapsed = time.time() - t_start
    state["done"] = sorted(done_set)
    state["no_data"] = sorted(no_data_set)
    state["last_batch_added"] = total_added_weeks
    state["last_batch_elapsed_sec"] = round(elapsed, 1)
    save_state(state)

    remaining = max(0, len(all_codes) - len(done_set | no_data_set))
    avg_per = elapsed / max(1, len(targets))
    eta_hr = (remaining * avg_per) / 3600.0
    print(
        f"[TDCC Norway 完成] 更新 {updated_files} 檔 / 新增 {total_added_weeks} 週 | 耗時 {elapsed:.1f}s (均 {avg_per:.2f}s/檔) | 剩餘 {remaining} 檔 (預估還需 {eta_hr:.2f} 小時)",
        flush=True,
    )


if __name__ == "__main__":
    main()
