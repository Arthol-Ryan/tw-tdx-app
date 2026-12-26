#!/usr/bin/env python3
"""
全市場普通股近 52 週集保資料（含 15 級距持股%與股東人數）缺漏自動稽核與回補腳本。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

TDCC_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
ROOT_DIR = Path(__file__).resolve().parent.parent
STOCKS_DIR = ROOT_DIR / "docs" / "data" / "stocks"


def init_session() -> tuple[requests.Session, str, str, list[str]]:
    s = requests.Session()
    s.headers.update({"User-Agent": UA})
    r = s.get(TDCC_URL, timeout=25)
    r.raise_for_status()
    tok_m = re.search(r'name="SYNCHRONIZER_TOKEN"\s+value="([^"]+)"', r.text)
    uri_m = re.search(r'name="SYNCHRONIZER_URI"\s+value="([^"]+)"', r.text)
    dates = list(dict.fromkeys(re.findall(r'<option[^>]*value="(202\d{5})"', r.text)))
    return (
        s,
        tok_m.group(1) if tok_m else "",
        uri_m.group(1) if uri_m else "/portal/zh/smWeb/qryStock",
        dates,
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


def main() -> None:
    _, _, _, avail_ymd = init_session()
    avail_iso = sorted(f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in avail_ymd)
    print(f"[TDCC 缺漏稽核] 集保官網近 52 週可查日期：{len(avail_iso)} 週（{avail_iso[0]} ~ {avail_iso[-1]}）", flush=True)

    ordinary = sorted(
        f for f in os.listdir(STOCKS_DIR)
        if re.fullmatch(r"\d{4}\.json", f) and not f.startswith("00")
    )
    tasks: list[tuple[str, list[str]]] = []
    stock_names: dict[str, str] = {}
    for fname in ordinary:
        code = fname[:-5]
        p = STOCKS_DIR / fname
        d = json.loads(p.read_text(encoding="utf-8"))
        stock_names[code] = str(d.get("name") or "")
        bars = d.get("dailyBars") or []
        first_bar = str(bars[0].get("date") or "")[:10] if bars else ""
        have: dict[str, dict[str, Any]] = {}
        for row in (d.get("tdccHistory") or []):
            if isinstance(row, dict) and row.get("date"):
                have[str(row["date"])[:10]] = row
        need: list[str] = []
        for dt in avail_iso:
            if first_bar and dt < first_bar:
                continue
            r = have.get(dt)
            valid_bins = bool(r and isinstance(r.get("bins"), list) and len(r["bins"]) == 15 and sum(r["bins"]) > 0)
            valid_cnts = bool(r and isinstance(r.get("cnts"), list) and len(r["cnts"]) == 15 and sum(r["cnts"]) > 0)
            if not (valid_bins and valid_cnts):
                need.append(dt)
        if need:
            tasks.append((code, need))

    total_pairs = sum(len(n) for _, n in tasks)
    print(f"[TDCC 缺漏稽核] 全市場 {len(ordinary)} 檔普通股中，檢出 {len(tasks)} 檔待補（共 {total_pairs} 筆個股-週次）", flush=True)
    if not tasks:
        print("JSON_REPORT:" + json.dumps({"updated_count": 0, "updated_pairs": 0, "no_data_stocks": {}, "error_stocks": {}}, ensure_ascii=False), flush=True)
        return

    tls = threading.local()

    def get_tls():
        if not hasattr(tls, "session"):
            tls.session, tls.token, tls.uri, _ = init_session()
        return tls

    def fetch_pair(code: str, dt_iso: str) -> tuple[str, Any]:
        ymd = dt_iso.replace("-", "")
        last_err = ""
        for attempt in range(4):
            try:
                st = get_tls()
                payload = {
                    "SYNCHRONIZER_TOKEN": st.token,
                    "SYNCHRONIZER_URI": st.uri,
                    "method": "submit",
                    "firDate": ymd,
                    "scaDate": ymd,
                    "sqlMethod": "StockNo",
                    "stockNo": code,
                    "stockName": "",
                }
                r = st.session.post(TDCC_URL, data=payload, timeout=22)
                r.raise_for_status()
                tok_m = re.search(r'name="SYNCHRONIZER_TOKEN"\s+value="([^"]+)"', r.text)
                if tok_m:
                    st.token = tok_m.group(1)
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
                if sum(levels) > 0 and sum(cnts) > 0:
                    return ("ok", {"date": dt_iso, "bins": levels, "cnts": cnts})
                if "查無此資料" in r.text or "無此資料" in r.text:
                    return ("no_data", "集保官網查無此資料")
                if attempt < 2:
                    tls.session, tls.token, tls.uri, _ = init_session()
                    time.sleep(0.5)
                    continue
                return ("no_data", "集保官網回傳空白資料表")
            except Exception as e:
                last_err = str(e)
                try:
                    tls.session, tls.token, tls.uri, _ = init_session()
                except Exception:
                    pass
                time.sleep(1.0 + attempt * 0.8)
        return ("error", last_err or "timeout")

    def process_stock(code: str, need_dates: list[str]):
        filled: dict[str, dict[str, Any]] = {}
        no_data: dict[str, str] = {}
        errors: dict[str, str] = {}
        for dt in need_dates:
            status, res = fetch_pair(code, dt)
            if status == "ok":
                filled[dt] = res
            elif status == "no_data":
                no_data[dt] = str(res)
            else:
                errors[dt] = str(res)
            time.sleep(0.15)
        return code, filled, no_data, errors

    updated_stocks: dict[str, Any] = {}
    no_data_stocks: dict[str, Any] = {}
    error_stocks: dict[str, Any] = {}
    done_cnt = 0

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(process_stock, code, need): code for code, need in tasks}
        for fut in as_completed(futs):
            code, filled, no_data, errors = fut.result()
            done_cnt += 1
            if filled:
                p = STOCKS_DIR / f"{code}.json"
                d = json.loads(p.read_text(encoding="utf-8"))
                by_d: dict[str, dict[str, Any]] = {}
                for h in (d.get("tdccHistory") or []):
                    if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list):
                        by_d[str(h["date"])[:10]] = h
                for dt, item in filled.items():
                    by_d[dt] = item
                merged = [by_d[k] for k in sorted(by_d.keys())[-52:]]
                d["tdccHistory"] = merged
                sync_tdcc_to_bars(d.get("dailyBars") or [], merged)
                p.write_text(json.dumps(d, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                updated_stocks[code] = {
                    "name": stock_names.get(code, ""),
                    "filled_dates": sorted(filled.keys()),
                    "total_weeks": len(merged),
                }
            if no_data:
                no_data_stocks[code] = {"name": stock_names.get(code, ""), "dates": no_data}
            if errors:
                error_stocks[code] = {"name": stock_names.get(code, ""), "dates": errors}
            if done_cnt % 15 == 0 or done_cnt == len(tasks):
                print(
                    f"  [進度] {done_cnt}/{len(tasks)} | 已更新={len(updated_stocks)} | 官網無資料={len(no_data_stocks)} | 錯誤={len(error_stocks)}",
                    flush=True,
                )

    report = {
        "updated_count": len(updated_stocks),
        "updated_pairs": sum(len(v["filled_dates"]) for v in updated_stocks.values()),
        "no_data_stocks": no_data_stocks,
        "error_stocks": error_stocks,
    }
    print(f"[TDCC 缺漏回補完成] 更新 {report['updated_count']} 檔（{report['updated_pairs']} 筆週次）| 官網無資料 {len(no_data_stocks)} 檔 | 錯誤 {len(error_stocks)} 檔", flush=True)
    print("JSON_REPORT:" + json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
