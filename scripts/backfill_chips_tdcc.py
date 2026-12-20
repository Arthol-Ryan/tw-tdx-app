#!/usr/bin/env python3
"""
tw-tdx-app 雲端全自動歷史籌碼・三大法人持股%・集保52週回補腳本
==============================================================
直接寫入 docs/data/stocks/{code}.json，與 docs/index.html 及 sync_planA.py 100% 相容：
1. 集保結算所官網 (tdcc.com.tw)：補齊近一年（約 51~52 週）tdccHistory + 最新 tdcc
2. 嘉實資訊 MoneyDJ（XQ 同源，富邦／國泰／元大三鏡像）：補齊近 60 交易日投信持股% (trustPct) 與自營商持股% (dealerPct)
3. FinMind 免費 API：補齊近 60 交易日外資持股% (foreignPct)、三大法人買賣超、融資融券 (marginBal/marginNet/shortBal/shortNet)、現股當沖 (dayTradeVol/dayTradeAmt/dayTradeRatio)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from typing import Any

import requests

DEFAULT_CODES = "3006,8112,5410,2316,8261,2472,2610,8028"
TDCC_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
MONEYDJ_ZCL_MIRRORS = [
    "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zcl/zcl.djhtm",
    "https://djinfo.cathaysec.com.tw/z/zc/zcl/zcl.djhtm",
    "https://jdata.yuanta.com.tw/z/zc/zcl/zcl.djhtm",
]
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _clean_num(val: str) -> float | None:
    s = re.sub(r"[,%\s\xa0]", "", val or "")
    if not s or s in {"--", "-", "N/A", "nan"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_moneydj_zcl_html(html: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
        raw_cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S | re.I)
        if len(raw_cells) < 10:
            continue
        cells = [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip() for c in raw_cells]
        m = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", cells[0])
        if not m:
            continue
        iso_d = f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        t_hold = _clean_num(cells[6])
        d_hold = _clean_num(cells[7])
        f_pct = _clean_num(cells[9])
        if t_hold is None and d_hold is None:
            continue
        out[iso_d] = {
            "trustHoldLots": int(round(t_hold)) if t_hold is not None else 0,
            "dealerHoldLots": int(round(d_hold)) if d_hold is not None else 0,
            "foreignPct": round(f_pct, 2) if f_pct is not None else None,
        }
    return out


def fetch_moneydj_holdings(
    session: requests.Session, code: str, start_date: str, end_date: str
) -> dict[str, dict[str, Any]]:
    sd = dt.date.fromisoformat(start_date)
    ed = dt.date.fromisoformat(end_date)
    c_param = f"{sd.year}-{sd.month}-{sd.day}"
    d_param = f"{ed.year}-{ed.month}-{ed.day}"
    for base_url in MONEYDJ_ZCL_MIRRORS:
        for params in ({"a": code, "c": c_param, "d": d_param}, {"a": code}):
            try:
                r = session.get(base_url, params=params, timeout=18)
                if r.status_code != 200:
                    continue
                parsed = parse_moneydj_zcl_html(r.content.decode("cp950", errors="ignore"))
                if parsed:
                    return parsed
            except Exception:
                continue
        time.sleep(0.25)
    return {}


def fetch_finmind(
    session: requests.Session, dataset: str, code: str, start_date: str, token: str = ""
) -> list[dict[str, Any]]:
    params = {"dataset": dataset, "data_id": code, "start_date": start_date}
    if token:
        params["token"] = token
    for attempt in range(3):
        try:
            r = session.get(FINMIND_URL, params=params, timeout=25)
            if r.status_code in (402, 429):
                print(f"    [FinMind 限流] {dataset} {code}，等待 65 秒後重試...")
                time.sleep(65)
                continue
            r.raise_for_status()
            j = r.json()
            if j.get("status") == 200 and isinstance(j.get("data"), list):
                return j["data"]
            print(f"    [FinMind 警告] {dataset} {code}: {j.get('msg')}")
            return []
        except Exception as exc:
            print(f"    [FinMind 重試 {attempt + 1}/3] {dataset} {code}: {exc}")
            time.sleep(2.5)
    return []


def fetch_daily_map_for_stock(
    session: requests.Session, code: str, start_date: str, token: str = ""
) -> dict[str, dict[str, Any]]:
    by_date: dict[str, dict[str, Any]] = {}

    def ensure(d: str) -> dict[str, Any]:
        return by_date.setdefault(d, {})

    for row in fetch_finmind(session, "TaiwanStockShareholding", code, start_date, token):
        d = str(row.get("date") or "")[:10]
        if not d:
            continue
        rec = ensure(d)
        if row.get("ForeignInvestmentSharesRatio") is not None:
            rec["foreignPct"] = round(float(row["ForeignInvestmentSharesRatio"]), 2)
        if row.get("NumberOfSharesIssued") is not None:
            rec["issuedShares"] = int(round(float(row["NumberOfSharesIssued"])))
    time.sleep(0.2)

    inst_acc: dict[str, list[float]] = {}
    for row in fetch_finmind(session, "TaiwanStockInstitutionalInvestorsBuySell", code, start_date, token):
        d = str(row.get("date") or "")[:10]
        if not d:
            continue
        name = str(row.get("name") or "")
        net_lots = (float(row.get("buy") or 0) - float(row.get("sell") or 0)) / 1000.0
        arr = inst_acc.setdefault(d, [0.0, 0.0, 0.0])
        if "Foreign" in name:
            arr[0] += net_lots
        elif "Investment_Trust" in name:
            arr[1] += net_lots
        elif "Dealer" in name:
            arr[2] += net_lots
    for d, (f_v, t_v, d_v) in inst_acc.items():
        rec = ensure(d)
        rec["foreign"] = int(round(f_v))
        rec["trust"] = int(round(t_v))
        rec["dealer"] = int(round(d_v))
        rec["inst"] = int(round(f_v + t_v + d_v))
    time.sleep(0.2)

    for row in fetch_finmind(session, "TaiwanStockMarginPurchaseShortSale", code, start_date, token):
        d = str(row.get("date") or "")[:10]
        if not d:
            continue
        rec = ensure(d)
        m_bal = int(round(float(row.get("MarginPurchaseTodayBalance") or 0)))
        m_prev = int(round(float(row.get("MarginPurchaseYesterdayBalance") or 0)))
        s_bal = int(round(float(row.get("ShortSaleTodayBalance") or 0)))
        s_prev = int(round(float(row.get("ShortSaleYesterdayBalance") or 0)))
        rec["marginBal"] = m_bal
        rec["marginNet"] = m_bal - m_prev
        rec["shortBal"] = s_bal
        rec["shortNet"] = s_bal - s_prev
    time.sleep(0.2)

    for row in fetch_finmind(session, "TaiwanStockDayTrading", code, start_date, token):
        d = str(row.get("date") or "")[:10]
        if not d:
            continue
        rec = ensure(d)
        shares = float(row.get("Volume") or 0)
        b_amt = float(row.get("BuyAmount") or 0)
        s_amt = float(row.get("SellAmount") or 0)
        rec["dayTradeVol"] = round(shares / 1000.0, 2)
        rec["dayTradeAmt"] = int(round((b_amt + s_amt) / 2.0)) if (b_amt + s_amt) > 0 else 0
    time.sleep(0.2)

    dates_sorted = sorted(by_date.keys())
    if not dates_sorted:
        return by_date

    last_issued = 0
    for d in dates_sorted:
        if by_date[d].get("issuedShares"):
            last_issued = int(by_date[d]["issuedShares"])
        elif last_issued > 0:
            by_date[d]["issuedShares"] = last_issued
    next_issued = 0
    for d in reversed(dates_sorted):
        if by_date[d].get("issuedShares"):
            next_issued = int(by_date[d]["issuedShares"])
        elif next_issued > 0:
            by_date[d]["issuedShares"] = next_issued

    dj_map = fetch_moneydj_holdings(session, code, start_date, dates_sorted[-1])
    print(f"    [嘉實法人持股 {code}] 取得 {len(dj_map)} 日估計持股")

    anchor_idx = -1
    for idx, d in enumerate(dates_sorted):
        if d in dj_map:
            by_date[d]["_tLots"] = dj_map[d]["trustHoldLots"]
            by_date[d]["_dLots"] = dj_map[d]["dealerHoldLots"]
            if "foreignPct" not in by_date[d] and dj_map[d].get("foreignPct") is not None:
                by_date[d]["foreignPct"] = dj_map[d]["foreignPct"]
            anchor_idx = idx

    if anchor_idx >= 0:
        for idx in range(anchor_idx - 1, -1, -1):
            cur = by_date[dates_sorted[idx]]
            if "_tLots" not in cur:
                nxt = by_date[dates_sorted[idx + 1]]
                cur["_tLots"] = max(0, int(round(nxt["_tLots"] - float(nxt.get("trust", 0)))))
                cur["_dLots"] = max(0, int(round(nxt["_dLots"] - float(nxt.get("dealer", 0)))))
        for idx in range(anchor_idx + 1, len(dates_sorted)):
            cur = by_date[dates_sorted[idx]]
            if "_tLots" not in cur:
                prv = by_date[dates_sorted[idx - 1]]
                cur["_tLots"] = max(0, int(round(prv["_tLots"] + float(cur.get("trust", 0)))))
                cur["_dLots"] = max(0, int(round(prv["_dLots"] + float(cur.get("dealer", 0)))))

    for d in dates_sorted:
        rec = by_date[d]
        issued = float(rec.pop("issuedShares", 0) or 0)
        t_lots = rec.pop("_tLots", None)
        d_lots = rec.pop("_dLots", None)
        if issued > 0 and t_lots is not None and d_lots is not None:
            issued_lots = issued / 1000.0
            rec["trustPct"] = round(float(t_lots) / issued_lots * 100.0, 2)
            rec["dealerPct"] = round(float(d_lots) / issued_lots * 100.0, 2)

    return by_date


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


def fetch_tdcc_history(
    session: requests.Session, code: str, max_weeks: int = 52, delay: float = 0.28
) -> list[dict[str, Any]]:
    token, uri, avail_dates = init_tdcc_session(session)
    if not avail_dates:
        print(f"    [TDCC 警告] {code} 無法取得集保週次清單")
        return []
    target_dates = list(reversed(avail_dates[:max_weeks]))
    out: list[dict[str, Any]] = []
    for idx, ymd in enumerate(target_dates, 1):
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
                r = session.post(TDCC_URL, data=payload, timeout=20)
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
            except Exception as exc:
                print(f"    [TDCC 重試 {attempt + 1}/3] {code} {ymd}: {exc}")
                time.sleep(1.5)
        if idx % 15 == 0 or idx == len(target_dates):
            print(f"    [TDCC {code}] {idx}/{len(target_dates)} 週（有效 {len(out)} 週）")
        time.sleep(delay)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="回補歷史籌碼、三大法人持股% 與集保 52 週至 docs/data/stocks")
    parser.add_argument("--codes", default=DEFAULT_CODES)
    parser.add_argument("--days", type=int, default=95)
    parser.add_argument("--weeks", type=int, default=52)
    parser.add_argument("--data-dir", default="docs/data/stocks")
    args = parser.parse_args()

    codes = [c.strip() for c in args.codes.split(",") if re.fullmatch(r"\d{4}", c.strip())]
    token = os.environ.get("FINMIND_TOKEN", "").strip()
    start_date = (dt.date.today() - dt.timedelta(days=max(30, args.days))).isoformat()
    data_dir = Path(args.data_dir)

    session = requests.Session()
    session.headers.update({"User-Agent": UA})

    print(f"=== 開始雲端全自動回補 {len(codes)} 檔：{', '.join(codes)} ===")
    print(f"日籌碼起始日：{start_date} | 集保週數：{args.weeks} 週 | FinMind Token：{'已設定' if token else '免費無Token'}")

    updated_files = 0
    for i, code in enumerate(codes, 1):
        spath = data_dir / f"{code}.json"
        if not spath.exists():
            print(f"[{i}/{len(codes)}] ⚠️ 找不到 {spath}，略過")
            continue

        print(f"\n[{i}/{len(codes)}] 回補 {code} ...")
        payload = json.loads(spath.read_text(encoding="utf-8"))
        bars = payload.get("dailyBars") or []

        daily_map = fetch_daily_map_for_stock(session, code, start_date, token)
        matched_days = 0
        for b in bars:
            d = str(b.get("date") or "")[:10]
            if d in daily_map:
                upd = daily_map[d]
                for k, v in upd.items():
                    b[k] = v
                dt_vol = float(b.get("dayTradeVol") or 0)
                tot_vol = float(b.get("volume") or 0)
                if dt_vol > 0 and tot_vol > 0:
                    b["dayTradeRatio"] = round(min(100.0, (dt_vol / tot_vol) * 100.0), 2)
                matched_days += 1

        tdcc_hist = fetch_tdcc_history(session, code, max_weeks=args.weeks)
        if tdcc_hist:
            existing = payload.get("tdccHistory") if isinstance(payload.get("tdccHistory"), list) else []
            by_d = {
                str(h["date"]): h["bins"]
                for h in existing
                if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list)
            }
            for item in tdcc_hist:
                by_d[item["date"]] = item["bins"]
            merged_hist = [{"date": d, "bins": by_d[d]} for d in sorted(by_d.keys())[-52:]]
            payload["tdccHistory"] = merged_hist
            if bars:
                bars[-1]["tdcc"] = merged_hist[-1]["bins"]

        spath.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        updated_files += 1
        last_bar = bars[-1] if bars else {}
        print(
            f"  ✅ {code} 寫入完成：更新 {matched_days} 個交易日 | "
            f"最新外資={last_bar.get('foreignPct')}% 投信={last_bar.get('trustPct')}% 自營={last_bar.get('dealerPct')}% | "
            f"集保={len(payload.get('tdccHistory') or [])} 週"
        )

    print(f"\n🎉 全自動回補完成！共更新 {updated_files}/{len(codes)} 檔個股資料庫。")


if __name__ == "__main__":
    main()
