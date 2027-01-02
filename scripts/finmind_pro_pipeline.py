#!/usr/bin/env python3
"""
FinMind Sponsor Pro 全市場歷史資料搬家與冷熱分離聚合管線
- 使用 Header `Authorization: Bearer <FINMIND_TOKEN>`
- 冷資料一律輸出 ZSTD Parquet 供上傳至 GitHub Release `finmind-cold-data-v1`（不佔 Git 倉庫容量）
- 熱資料僅將輕量 `industry_chain.json` 與 6 年集保 `tdccHistory` 合併進 `docs/data/`
"""
from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests

API_DATA_URL = "https://api.finmindtrade.com/api/v4/data"
API_OBJ_URL = "https://api.finmindtrade.com/api/v4/storage_objects"

# 集保 15 級距對應順序（與 docs/data/stocks/*.json tdccHistory 100% 一致）
TDCC_LEVEL_MAP = {
    "1-999": 0,
    "1,000-5,000": 1,
    "5,001-10,000": 2,
    "10,001-15,000": 3,
    "15,001-20,000": 4,
    "20,001-30,000": 5,
    "30,001-40,000": 6,
    "40,001-50,000": 7,
    "50,001-100,000": 8,
    "100,001-200,000": 9,
    "200,001-400,000": 10,
    "400,001-600,000": 11,
    "600,001-800,000": 12,
    "800,001-1,000,000": 13,
    "more than 1,000,001": 14,
}

# 台灣知名隔日沖主力分點代號（常見代表分點）
DAYTRADE_BROKERS = {
    "9268",  # 凱基-台北
    "9216",  # 凱基-信義
    "9217",  # 凱基-松山
    "9658",  # 富邦-建國
    "9654",  # 富邦-嘉義
    "989j", "989J",  # 元大-土城永寧
    "9875",  # 元大-文心
    "8888",  # 國泰-敦南
    "9131",  # 群益-大安
    "9A95", "9a95",  # 永豐金-敦南
    "585M", "585m",  # 統一-敦南
    "1470",  # 台灣摩根士丹利（高頻外資）
    "1590",  # 美林
    "8440",  # 摩根大通
}

# L2 金額門檻（與 sync_shioaji_ticks.py 完全一致）
XXL_AMT_TH = 5_000_000.0
XL_AMT_TH = 3_000_000.0
L_AMT_TH = 1_000_000.0
M_AMT_TH = 300_000.0


def get_token() -> str:
    tok = os.environ.get("FINMIND_TOKEN", "").strip()
    if not tok:
        raise RuntimeError("Missing FINMIND_TOKEN environment variable")
    return tok


def make_session(token: str) -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "Authorization": f"Bearer {token}",
        "User-Agent": "tw-tdx-app-finmind-pro/1.0",
    })
    return s


def fetch_v4_data(
    session: requests.Session,
    dataset: str,
    start_date: str | None = None,
    end_date: str | None = None,
    data_id: str | None = None,
    retries: int = 4,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"dataset": dataset}
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    if data_id:
        params["data_id"] = data_id
    for attempt in range(retries):
        try:
            r = session.get(API_DATA_URL, params=params, timeout=60)
            if r.status_code == 402:
                raise RuntimeError(f"402 Quota/Tier error on {dataset}: {r.text[:200]}")
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.0 * (attempt + 1))
                continue
            r.raise_for_status()
            js = r.json()
            if js.get("status") != 200:
                msg = js.get("msg", "")
                if "upper limit" in str(msg).lower() or "402" in str(js.get("status")):
                    time.sleep(15.0)
                    continue
                raise RuntimeError(f"API error {js.get('status')} on {dataset}: {msg}")
            return js.get("data", []) or []
        except requests.RequestException as e:
            if attempt == retries - 1:
                raise
            time.sleep(2.0 * (attempt + 1))
    return []


def fetch_storage_object_df(
    session: requests.Session,
    dataset: str,
    date_str: str,
    retries: int = 4,
) -> pd.DataFrame | None:
    params = {"dataset": dataset, "date": date_str}
    for attempt in range(retries):
        try:
            r = session.get(API_OBJ_URL, params=params, timeout=60)
            if r.status_code == 404:
                return None
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.0 * (attempt + 1))
                continue
            r.raise_for_status()
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "application/json" in ctype:
                js = r.json()
                if js.get("status") and js.get("status") != 200:
                    msg = str(js.get("msg", ""))
                    if "not found" in msg.lower() or "no data" in msg.lower():
                        return None
                    raise RuntimeError(f"storage_objects error {js.get('status')}: {msg}")
                data_obj = js.get("data")
                signed_url = None
                if isinstance(data_obj, str) and data_obj.startswith("http"):
                    signed_url = data_obj
                elif isinstance(data_obj, dict):
                    signed_url = data_obj.get("url") or data_obj.get("signed_url") or data_obj.get("download_url")
                elif isinstance(data_obj, list) and data_obj:
                    first = data_obj[0]
                    if isinstance(first, str) and first.startswith("http"):
                        signed_url = first
                    elif isinstance(first, dict):
                        signed_url = first.get("url") or first.get("signed_url")
                if not signed_url:
                    signed_url = js.get("url") or js.get("signed_url")
                if not signed_url:
                    raise RuntimeError(f"Unexpected storage_objects JSON keys: {list(js.keys())} sample={str(js)[:300]}")
                r2 = requests.get(signed_url, timeout=180)
                r2.raise_for_status()
                raw = r2.content
            else:
                raw = r.content
            if not raw:
                return None
            return pd.read_parquet(io.BytesIO(raw))
        except Exception as e:
            if attempt == retries - 1:
                print(f"[WARN] storage_objects failed {dataset} {date_str}: {e}", flush=True)
                return None
            time.sleep(2.5 * (attempt + 1))
    return None


def get_valid_stock_codes(repo_dir: Path) -> list[str]:
    stocks_dir = repo_dir / "docs" / "data" / "stocks"
    return sorted(p.stem for p in stocks_dir.glob("*.json"))


def mode_probe(session: requests.Session, out_dir: Path) -> None:
    print("=== 1. Probing FinMind API v4 Auth & Sponsor Pro storage_objects ===", flush=True)
    # Test simple v4 data call
    td = fetch_v4_data(session, "TaiwanStockTradingDate", start_date="2026-12-20", end_date="2026-12-31")
    print(f"TaiwanStockTradingDate (Dec 2026): {len(td)} rows -> {td[-3:] if td else td}", flush=True)
    test_date = td[-1]["date"] if td else "2026-12-31"

    for ds in ["TaiwanStockPriceTick", "TaiwanStockTradingDailyReport", "TaiwanStockKBar"]:
        t0 = time.time()
        r = session.get(API_OBJ_URL, params={"dataset": ds, "date": test_date}, timeout=60)
        print(f"\n[PROBE] {ds} @ {test_date} -> HTTP {r.status_code}, Content-Type={r.headers.get('Content-Type')}", flush=True)
        if r.status_code == 200:
            if "json" in (r.headers.get("Content-Type") or "").lower():
                js = r.json()
                safe_preview = {k: (str(v)[:120] + "..." if len(str(v)) > 120 else v) for k, v in js.items()}
                print(f"  JSON keys & preview: {safe_preview}", flush=True)
            df = fetch_storage_object_df(session, ds, test_date)
            dt = time.time() - t0
            if df is not None:
                print(f"  Loaded DataFrame: shape={df.shape}, elapsed={dt:.2f}s", flush=True)
                print(f"  Columns: {list(df.columns)}", flush=True)
                print(f"  Dtypes: {df.dtypes.to_dict()}", flush=True)
                print(f"  Head(2):\n{df.head(2).to_string()}", flush=True)
            else:
                print(f"  DataFrame is None (elapsed={dt:.2f}s)", flush=True)
        else:
            print(f"  Body: {r.text[:300]}", flush=True)


def mode_phase1_static_macro(session: requests.Session, repo_dir: Path, out_dir: Path) -> None:
    print("=== Phase 1A: Static Industry Chain + Macro + CB + Futures + TradingDates ===", flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Industry Chain -> save both Parquet (cold) and JSON (hot for tw-tdx-app)
    ic = fetch_v4_data(session, "TaiwanStockIndustryChain")
    print(f"TaiwanStockIndustryChain: {len(ic)} rows", flush=True)
    if ic:
        df_ic = pd.DataFrame(ic)
        df_ic.to_parquet(out_dir / "finmind_industry_chain.parquet", compression="zstd", index=False)
        # Compact mapping: stock_id -> list of {industry, sub_industry}
        by_code: dict[str, list[dict[str, str]]] = {}
        for row in ic:
            sid = str(row.get("stock_id", "")).strip()
            if not sid:
                continue
            by_code.setdefault(sid, []).append({
                "industry": str(row.get("industry", "")).strip(),
                "sub_industry": str(row.get("sub_industry", "")).strip(),
            })
        hot_path = repo_dir / "docs" / "data" / "industry_chain.json"
        hot_path.write_text(json.dumps({"updated_at": time.strftime("%Y-%m-%d"), "count": len(by_code), "stocks": by_code}, ensure_ascii=False), encoding="utf-8")
        print(f"  Saved hot {hot_path} ({hot_path.stat().st_size / 1024:.1f} KB, {len(by_code)} stocks)", flush=True)

    # 2. Trading Dates (2016-2026)
    td = fetch_v4_data(session, "TaiwanStockTradingDate", start_date="2016-01-01", end_date="2026-12-31")
    print(f"TaiwanStockTradingDate: {len(td)} rows", flush=True)
    if td:
        pd.DataFrame(td).to_parquet(out_dir / "finmind_trading_dates_2016_2026.parquet", compression="zstd", index=False)

    # 3. Business Indicator (1982-2026)
    bi = fetch_v4_data(session, "TaiwanBusinessIndicator", start_date="1982-01-01", end_date="2026-12-31")
    print(f"TaiwanBusinessIndicator: {len(bi)} rows", flush=True)
    if bi:
        pd.DataFrame(bi).to_parquet(out_dir / "finmind_business_indicator.parquet", compression="zstd", index=False)

    # 4. Total Return Index (2016-2026) - requires data_id="TAIEX"
    try:
        tri = fetch_v4_data(session, "TaiwanStockTotalReturnIndex", data_id="TAIEX", start_date="2016-01-01", end_date="2026-12-31")
        print(f"TaiwanStockTotalReturnIndex (TAIEX): {len(tri)} rows", flush=True)
        if tri:
            pd.DataFrame(tri).to_parquet(out_dir / "finmind_total_return_index_2016_2026.parquet", compression="zstd", index=False)
    except Exception as e:
        print(f"[WARN] TaiwanStockTotalReturnIndex failed: {e}", flush=True)

    # 5. Convertible Bond Info
    try:
        cb = fetch_v4_data(session, "TaiwanStockConvertibleBondInfo", start_date="2018-01-01", end_date="2026-12-31")
        print(f"TaiwanStockConvertibleBondInfo: {len(cb)} rows", flush=True)
        if cb:
            pd.DataFrame(cb).to_parquet(out_dir / "finmind_cb_info_2018_2026.parquet", compression="zstd", index=False)
    except Exception as e:
        print(f"[WARN] TaiwanStockConvertibleBondInfo failed: {e}", flush=True)

    # 6. Taiwan Futures Daily (TX / MTX 2016-2026)
    try:
        fut_rows = []
        for fid in ["TX", "MTX"]:
            rows = fetch_v4_data(session, "TaiwanFuturesDaily", data_id=fid, start_date="2016-01-01", end_date="2026-12-31")
            print(f"TaiwanFuturesDaily ({fid}): {len(rows)} rows", flush=True)
            fut_rows.extend(rows)
        if fut_rows:
            pd.DataFrame(fut_rows).to_parquet(out_dir / "finmind_futures_tx_2016_2026.parquet", compression="zstd", index=False)
    except Exception as e:
        print(f"[WARN] TaiwanFuturesDaily failed: {e}", flush=True)


def mode_phase1_tdcc(session: requests.Session, repo_dir: Path, out_dir: Path, start_date: str, end_date: str, update_hot: bool) -> None:
    print(f"=== Phase 1B: Full-Market TDCC ({start_date} ~ {end_date}) ===", flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    codes = get_valid_stock_codes(repo_dir)
    print(f"Target stocks: {len(codes)}", flush=True)

    token = get_token()

    def fetch_one(code: str) -> tuple[str, list[dict[str, Any]]]:
        s = make_session(token)
        rows = fetch_v4_data(s, "TaiwanStockHoldingSharesPer", data_id=code, start_date=start_date, end_date=end_date)
        return code, rows

    all_rows: list[dict[str, Any]] = []
    updated_hot_cnt = 0
    stocks_dir = repo_dir / "docs" / "data" / "stocks"

    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_one, c) for c in codes]
        for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            code, rows = fut.result()
            if rows:
                all_rows.extend(rows)
                if update_hot:
                    # Group by date -> 15 bins & cnts
                    by_dt: dict[str, tuple[list[float], list[int]]] = {}
                    for r in rows:
                        lvl = str(r.get("HoldingSharesLevel", "")).strip()
                        bidx = TDCC_LEVEL_MAP.get(lvl)
                        if bidx is None:
                            continue
                        dt = str(r.get("date", ""))[:10]
                        if dt not in by_dt:
                            by_dt[dt] = ([0.0] * 15, [0] * 15)
                        by_dt[dt][0][bidx] = round(float(r.get("percent") or 0.0), 2)
                        by_dt[dt][1][bidx] = int(r.get("people") or 0)
                    if by_dt:
                        fp = stocks_dir / f"{code}.json"
                        if fp.exists():
                            sdata = json.loads(fp.read_text(encoding="utf-8"))
                            existing = {item["date"]: item for item in (sdata.get("tdccHistory") or []) if isinstance(item, dict) and item.get("date")}
                            for dt, (bins, cnts) in by_dt.items():
                                if dt not in existing or not existing[dt].get("cnts") or sum(existing[dt].get("bins", [])) == 0:
                                    existing[dt] = {"date": dt, "bins": bins, "cnts": cnts}
                            sdata["tdccHistory"] = [existing[k] for k in sorted(existing.keys())]
                            sdata["tdccCntBackfillDone"] = True
                            fp.write_text(json.dumps(sdata, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                            updated_hot_cnt += 1
            if idx % 250 == 0 or idx == len(codes):
                print(f"  Progress: {idx}/{len(codes)} stocks | total_rows={len(all_rows):,} | hot_updated={updated_hot_cnt} | {time.time()-t0:.1f}s", flush=True)

    if all_rows:
        df = pd.DataFrame(all_rows)
        out_p = out_dir / "finmind_tdcc_2020_2026.parquet"
        df.to_parquet(out_p, compression="zstd", index=False)
        print(f"Saved {out_p} ({out_p.stat().st_size / (1024*1024):.2f} MB, {len(df):,} rows)", flush=True)


def mode_phase1_daily_chips(session: requests.Session, repo_dir: Path, out_dir: Path, start_date: str, end_date: str, update_hot: bool = False) -> None:
    import gc
    print(f"=== Phase 1C: Full-Market Daily Chips (Low-RAM {start_date}~{end_date}, update_hot={update_hot}) ===", flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    td = fetch_v4_data(session, "TaiwanStockTradingDate", start_date=start_date, end_date=end_date)
    dates = sorted({r["date"] for r in td})
    print(f"Trading dates: {len(dates)}", flush=True)
    token = get_token()

    valid_ids = {fp.stem for fp in (repo_dir / "docs" / "data" / "stocks").glob("*.json")} if update_hot else set()

    datasets = [
        ("TaiwanStockInstitutionalInvestorsBuySell", "finmind_inst_2020_2026.parquet"),
        ("TaiwanStockShareholding", "finmind_shareholding_2020_2026.parquet"),
        ("TaiwanStockMarginPurchaseShortSale", "finmind_margin_2020_2026.parquet"),
        ("TaiwanStockDayTrading", "finmind_daytrading_2020_2026.parquet"),
        ("TaiwanStockSecuritiesLending", "finmind_lending_2020_2026.parquet"),
    ]

    for ds, fname in datasets:
        t0 = time.time()
        all_dfs: list[pd.DataFrame] = []
        ds_hot: dict[str, dict[str, Any]] = {}
        ok_days = 0
        fail_days = 0

        def fetch_day(dt: str) -> tuple[str, list[dict[str, Any]], str | None]:
            s = make_session(token)
            try:
                return dt, fetch_v4_data(s, ds, start_date=dt, end_date=dt), None
            except Exception as exc:
                return dt, [], str(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(fetch_day, d) for d in dates]
            for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                dt, rows, err = fut.result()
                if err:
                    fail_days += 1
                    if fail_days <= 5:
                        print(f"  [WARN] {ds} {dt}: {err[:140]}", flush=True)
                    continue
                if rows:
                    ok_days += 1
                    all_dfs.append(pd.DataFrame(rows))
                    if update_hot and ds != "TaiwanStockSecuritiesLending":
                        if ds == "TaiwanStockInstitutionalInvestorsBuySell":
                            day_agg: dict[str, list[float]] = {}
                            for r in rows:
                                sid = str(r.get("stock_id") or "").strip()
                                if sid not in valid_ids:
                                    continue
                                nm = str(r.get("name") or "")
                                net_sh = float(r.get("buy") or 0) - float(r.get("sell") or 0)
                                arr = day_agg.get(sid)
                                if arr is None:
                                    arr = [0.0, 0.0, 0.0]
                                    day_agg[sid] = arr
                                if nm in ("Foreign_Investor", "Foreign_Dealer_Self"):
                                    arr[0] += net_sh
                                elif nm == "Investment_Trust":
                                    arr[1] += net_sh
                                elif nm in ("Dealer_self", "Dealer_Hedging"):
                                    arr[2] += net_sh
                            for sid, arr in day_agg.items():
                                ds_hot.setdefault(sid, {})[dt] = (
                                    int(round(arr[0] / 1000.0)),
                                    int(round(arr[1] / 1000.0)),
                                    int(round(arr[2] / 1000.0)),
                                )
                        elif ds == "TaiwanStockShareholding":
                            for r in rows:
                                sid = str(r.get("stock_id") or "").strip()
                                if sid not in valid_ids:
                                    continue
                                ratio = r.get("ForeignInvestmentSharesRatio")
                                if ratio is not None:
                                    ds_hot.setdefault(sid, {})[dt] = round(float(ratio), 2)
                        elif ds == "TaiwanStockMarginPurchaseShortSale":
                            for r in rows:
                                sid = str(r.get("stock_id") or "").strip()
                                if sid not in valid_ids:
                                    continue
                                mb = int(r.get("MarginPurchaseTodayBalance") or 0)
                                mp = int(r.get("MarginPurchaseYesterdayBalance") or 0)
                                sb = int(r.get("ShortSaleTodayBalance") or 0)
                                sp = int(r.get("ShortSaleYesterdayBalance") or 0)
                                ds_hot.setdefault(sid, {})[dt] = (mb, mb - mp, sb, sb - sp)
                        elif ds == "TaiwanStockDayTrading":
                            for r in rows:
                                sid = str(r.get("stock_id") or "").strip()
                                if sid not in valid_ids:
                                    continue
                                vol_sh = float(r.get("Volume") or 0)
                                buy_amt = int(r.get("BuyAmount") or 0)
                                ds_hot.setdefault(sid, {})[dt] = (round(vol_sh / 1000.0, 1), buy_amt)
                if idx % 200 == 0 or idx == len(dates):
                    print(f"  [{ds}] {idx}/{len(dates)} days (ok={ok_days}, fail={fail_days}) | {time.time()-t0:.1f}s", flush=True)

        if all_dfs:
            df = pd.concat(all_dfs, ignore_index=True)
            out_p = out_dir / fname
            df.to_parquet(out_p, compression="zstd", index=False)
            print(f"Saved {out_p} ({out_p.stat().st_size / (1024*1024):.2f} MB, {len(df):,} rows)", flush=True)
            del all_dfs, df
            gc.collect()

        if update_hot and ds_hot:
            t_m = time.time()
            stocks_dir = repo_dir / "docs" / "data" / "stocks"
            updated_files = 0
            for sid, by_dt in ds_hot.items():
                fp = stocks_dir / f"{sid}.json"
                if not fp.exists():
                    continue
                try:
                    payload = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                bars = payload.get("dailyBars")
                if not isinstance(bars, list) or not bars:
                    continue
                changed = False
                for b in bars:
                    if not isinstance(b, dict):
                        continue
                    dt = str(b.get("date") or "")[:10]
                    val = by_dt.get(dt)
                    if val is None:
                        continue
                    if ds == "TaiwanStockInstitutionalInvestorsBuySell" and b.get("foreign") is None:
                        f_l, t_l, d_l = val
                        b["foreign"] = f_l
                        b["trust"] = t_l
                        b["dealer"] = d_l
                        b["inst"] = f_l + t_l + d_l
                        if b.get("mainNet") is None:
                            b["mainNet"] = f_l + t_l + d_l
                        changed = True
                    elif ds == "TaiwanStockShareholding" and b.get("foreignPct") is None:
                        b["foreignPct"] = val
                        changed = True
                    elif ds == "TaiwanStockMarginPurchaseShortSale" and b.get("marginBal") is None:
                        mb, mn, sb, sn = val
                        b["marginBal"] = mb
                        b["marginNet"] = mn
                        b["shortBal"] = sb
                        b["shortNet"] = sn
                        changed = True
                    elif ds == "TaiwanStockDayTrading":
                        dt_vol, dt_amt = val
                        if b.get("dayTradeVol") is None:
                            b["dayTradeVol"] = dt_vol
                            changed = True
                        if dt_amt > 0 and b.get("dayTradeAmt") is None:
                            b["dayTradeAmt"] = dt_amt
                            changed = True
                        if b.get("dayTradeRatio") is None:
                            v_tot = float(b.get("volume") or 0)
                            if v_tot > 0:
                                b["dayTradeRatio"] = round(dt_vol / v_tot * 100.0, 2)
                                changed = True
                if changed:
                    fp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                    updated_files += 1
            print(f"Merged [{ds}] into {updated_files} web JSONs in {time.time()-t_m:.1f}s", flush=True)
            del ds_hot
            gc.collect()



def mode_phase1_fundamentals(session: requests.Session, repo_dir: Path, out_dir: Path, start_date: str, end_date: str) -> None:
    print(f"=== Phase 1D: 10-Year Fundamentals + MonthRevenue + PriceAdj ({start_date}~{end_date}) ===", flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    codes = get_valid_stock_codes(repo_dir)
    token = get_token()

    for ds, fname in [
        ("TaiwanStockMonthRevenue", "finmind_month_revenue_2016_2026.parquet"),
        ("TaiwanStockFinancialStatements", "finmind_financial_statements_2016_2026.parquet"),
        ("TaiwanStockPriceAdj", "finmind_price_adj_2016_2026.parquet"),
    ]:
        t0 = time.time()
        all_rows: list[dict[str, Any]] = []

        def fetch_one(code: str) -> list[dict[str, Any]]:
            s = make_session(token)
            return fetch_v4_data(s, ds, data_id=code, start_date=start_date, end_date=end_date)

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            futs = [ex.submit(fetch_one, c) for c in codes]
            for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                rows = fut.result()
                if rows:
                    all_rows.extend(rows)
                if idx % 400 == 0 or idx == len(codes):
                    print(f"  [{ds}] {idx}/{len(codes)} stocks | rows={len(all_rows):,} | {time.time()-t0:.1f}s", flush=True)

        if all_rows:
            df = pd.DataFrame(all_rows)
            out_p = out_dir / fname
            df.to_parquet(out_p, compression="zstd", index=False)
            print(f"Saved {out_p} ({out_p.stat().st_size / (1024*1024):.2f} MB, {len(df):,} rows)", flush=True)


def aggregate_l2_day(df: pd.DataFrame, date_str: str) -> pd.DataFrame:
    """將整日全市場 TaiwanStockPriceTick 聚合成與 sync_shioaji_ticks.py 完全對齊的日頻 L2 特徵"""
    if df is None or df.empty:
        return pd.DataFrame()
    cols = set(df.columns)
    sid_col = "stock_id"
    price_col = "deal_price" if "deal_price" in cols else ("close" if "close" in cols else "price")
    vol_col = "volume"
    tt_col = "TickType" if "TickType" in cols else ("tick_type" if "tick_type" in cols else None)
    time_col = "Time" if "Time" in cols else ("time" if "time" in cols else None)

    sub = df[[c for c in [sid_col, time_col, price_col, vol_col, tt_col] if c is not None]].copy()
    sub[price_col] = pd.to_numeric(sub[price_col], errors="coerce").fillna(0.0)
    sub[vol_col] = pd.to_numeric(sub[vol_col], errors="coerce").fillna(0.0)
    if tt_col:
        sub[tt_col] = pd.to_numeric(sub[tt_col], errors="coerce").fillna(0).astype(np.int8)
    else:
        sub["_tt"] = 0
        tt_col = "_tt"

    # 同股票、同時間戳、同方向母單歸併（與 sync_shioaji_ticks.py 一致）
    if time_col:
        grp = sub.groupby([sid_col, time_col, tt_col], sort=False, as_index=False).agg(
            price=(price_col, "last"),
            vol=(vol_col, "sum"),
            ticks=(vol_col, "size"),
        )
    else:
        grp = sub.rename(columns={price_col: "price", vol_col: "vol"})
        grp["ticks"] = 1

    # FinMind volume in TaiwanStockPriceTick is in lots (張) or shares? Check median/typical; usually lots (張) -> *1000 TWD.
    # We compute amt = price * vol * 1000 (lots -> TWD). Note: probe output will verify exact unit!
    grp["amt"] = grp["price"] * grp["vol"] * 1000.0
    is_buy = grp[tt_col] == 1
    is_sell = grp[tt_col] == 2

    a = grp["amt"].values
    v = grp["vol"].values
    b_mask = is_buy.values
    s_mask = is_sell.values

    grp["b_xxl_amt"] = np.where(b_mask & (a >= XXL_AMT_TH), a, 0.0)
    grp["b_xl_amt"] = np.where(b_mask & (a >= XL_AMT_TH) & (a < XXL_AMT_TH), a, 0.0)
    grp["b_l_amt"] = np.where(b_mask & (a >= L_AMT_TH) & (a < XL_AMT_TH), a, 0.0)
    grp["b_m_amt"] = np.where(b_mask & (a >= M_AMT_TH) & (a < L_AMT_TH), a, 0.0)
    grp["b_s_amt"] = np.where(b_mask & (a < M_AMT_TH), a, 0.0)

    grp["s_xxl_amt"] = np.where(s_mask & (a >= XXL_AMT_TH), a, 0.0)
    grp["s_xl_amt"] = np.where(s_mask & (a >= XL_AMT_TH) & (a < XXL_AMT_TH), a, 0.0)
    grp["s_l_amt"] = np.where(s_mask & (a >= L_AMT_TH) & (a < XL_AMT_TH), a, 0.0)
    grp["s_m_amt"] = np.where(s_mask & (a >= M_AMT_TH) & (a < L_AMT_TH), a, 0.0)
    grp["s_s_amt"] = np.where(s_mask & (a < M_AMT_TH), a, 0.0)

    grp["outer_vol"] = np.where(b_mask, v, 0.0)
    grp["inner_vol"] = np.where(s_mask, v, 0.0)
    grp["big_b_vol"] = np.where(b_mask & (a >= L_AMT_TH), v, 0.0)
    grp["big_s_vol"] = np.where(s_mask & (a >= L_AMT_TH), v, 0.0)
    grp["b_ord"] = b_mask.astype(np.int32)
    grp["s_ord"] = s_mask.astype(np.int32)

    agg = grp.groupby(sid_col, sort=False).agg(
        b_xxl_amt=("b_xxl_amt", "sum"),
        b_xl_amt=("b_xl_amt", "sum"),
        b_l_amt=("b_l_amt", "sum"),
        b_m_amt=("b_m_amt", "sum"),
        b_s_amt=("b_s_amt", "sum"),
        s_xxl_amt=("s_xxl_amt", "sum"),
        s_xl_amt=("s_xl_amt", "sum"),
        s_l_amt=("s_l_amt", "sum"),
        s_m_amt=("s_m_amt", "sum"),
        s_s_amt=("s_s_amt", "sum"),
        l2Outer=("outer_vol", "sum"),
        l2Inner=("inner_vol", "sum"),
        big_b_vol=("big_b_vol", "sum"),
        big_s_vol=("big_s_vol", "sum"),
        l2BuyOrders=("b_ord", "sum"),
        l2SellOrders=("s_ord", "sum"),
        ticks=("ticks", "sum"),
    ).reset_index()

    agg["date"] = date_str
    agg["l2BuyAmt"] = agg["b_xxl_amt"] + agg["b_xl_amt"] + agg["b_l_amt"] + agg["b_m_amt"] + agg["b_s_amt"]
    agg["l2SellAmt"] = agg["s_xxl_amt"] + agg["s_xl_amt"] + agg["s_l_amt"] + agg["s_m_amt"] + agg["s_s_amt"]
    agg["l2NetAmt"] = agg["l2BuyAmt"] - agg["l2SellAmt"]
    agg["l2BigNetAmt"] = (agg["b_xxl_amt"] + agg["b_xl_amt"] + agg["b_l_amt"]) - (agg["s_xxl_amt"] + agg["s_xl_amt"] + agg["s_l_amt"])
    agg["l2BigNet"] = agg["big_b_vol"] - agg["big_s_vol"]
    denom = agg["l2BuyAmt"] + agg["l2SellAmt"]
    agg["l2Ratio"] = np.where(denom > 0, agg["l2NetAmt"] / denom, 0.0)
    return agg


def aggregate_broker_day(df: pd.DataFrame, date_str: str) -> pd.DataFrame:
    """將整日全市場券商分點聚合成主力集中度、買賣家數差與隔日沖分點淨買超"""
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.copy()
    df["buy"] = pd.to_numeric(df["buy"], errors="coerce").fillna(0.0)
    df["sell"] = pd.to_numeric(df["sell"], errors="coerce").fillna(0.0)
    # 先按 stock_id + securities_trader_id 合併不同價位
    bcol = "securities_trader_id" if "securities_trader_id" in df.columns else "securities_trader"
    g = df.groupby(["stock_id", bcol], sort=False, as_index=False).agg(buy=("buy", "sum"), sell=("sell", "sum"))
    g["net"] = g["buy"] - g["sell"]
    g["is_dt_broker"] = g[bcol].astype(str).isin(DAYTRADE_BROKERS)

    rows = []
    for sid, sub in g.groupby("stock_id", sort=False):
        nets = np.sort(sub["net"].values)
        tot_vol = float(sub["buy"].sum())
        buy_cnt = int((sub["net"] > 0).sum())
        sell_cnt = int((sub["net"] < 0).sum())
        top5_buy = float(nets[-5:].clip(min=0).sum()) if len(nets) else 0.0
        top5_sell = float((-nets[:5]).clip(min=0).sum()) if len(nets) else 0.0
        top15_buy = float(nets[-15:].clip(min=0).sum()) if len(nets) else 0.0
        top15_sell = float((-nets[:15]).clip(min=0).sum()) if len(nets) else 0.0
        dt_net = float(sub.loc[sub["is_dt_broker"], "net"].sum())
        dt_buy = float(sub.loc[sub["is_dt_broker"], "buy"].sum())
        rows.append({
            "date": date_str,
            "stock_id": sid,
            "broker_tot_buy": tot_vol,
            "broker_buy_cnt": buy_cnt,
            "broker_sell_cnt": sell_cnt,
            "broker_diff": buy_cnt - sell_cnt,
            "top5_net": top5_buy - top5_sell,
            "top15_net": top15_buy - top15_sell,
            "top5_conc_pct": round((top5_buy - top5_sell) / tot_vol * 100.0, 2) if tot_vol > 0 else 0.0,
            "top15_conc_pct": round((top15_buy - top15_sell) / tot_vol * 100.0, 2) if tot_vol > 0 else 0.0,
            "dt_broker_net": dt_net,
            "dt_broker_buy_pct": round(dt_buy / tot_vol * 100.0, 2) if tot_vol > 0 else 0.0,
        })
    return pd.DataFrame(rows)


def aggregate_kbar_day(df: pd.DataFrame, date_str: str) -> pd.DataFrame:
    """將整日 1 分 K 聚合成早盤 30 分鐘與尾盤 30 分鐘結構特徵"""
    if df is None or df.empty:
        return pd.DataFrame()
    df = df.copy()
    tcol = "minute" if "minute" in df.columns else ("Time" if "Time" in df.columns else "time")
    df["_hhmm"] = df[tcol].astype(str).str.slice(0, 5)
    for c in ["open", "high", "low", "max", "min", "close", "volume"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    rows = []
    for sid, sub in df.groupby("stock_id", sort=False):
        sub = sub.sort_values("_hhmm")
        tot_vol = float(sub["volume"].sum())
        if tot_vol <= 0:
            continue
        day_open = float(sub["open"].iloc[0])
        day_close = float(sub["close"].iloc[-1])
        o30 = sub[sub["_hhmm"] <= "09:30"]
        c30 = sub[sub["_hhmm"] >= "13:00"]
        o30_close = float(o30["close"].iloc[-1]) if not o30.empty else day_open
        c30_open = float(c30["open"].iloc[0]) if not c30.empty else day_close
        vwap = float((sub["close"] * sub["volume"]).sum() / tot_vol)
        rows.append({
            "date": date_str,
            "stock_id": sid,
            "open30_ret": round((o30_close / day_open - 1.0) * 100.0, 3) if day_open > 0 else 0.0,
            "open30_vol_pct": round(float(o30["volume"].sum()) / tot_vol * 100.0, 2),
            "close30_ret": round((day_close / c30_open - 1.0) * 100.0, 3) if c30_open > 0 else 0.0,
            "close30_vol_pct": round(float(c30["volume"].sum()) / tot_vol * 100.0, 2),
            "vwap": round(vwap, 3),
            "close_vs_vwap_pct": round((day_close / vwap - 1.0) * 100.0, 3) if vwap > 0 else 0.0,
        })
    return pd.DataFrame(rows)


def mode_phase2_whole_day(session: requests.Session, out_dir: Path, kind: str, year: int) -> None:
    ds_map = {
        "l2": ("TaiwanStockPriceTick", aggregate_l2_day),
        "broker": ("TaiwanStockTradingDailyReport", aggregate_broker_day),
        "kbar": ("TaiwanStockKBar", aggregate_kbar_day),
    }
    ds, agg_fn = ds_map[kind]
    start_date = f"{year}-09-01" if year == 2020 else f"{year}-01-01"
    end_date = f"{year}-12-31"
    print(f"=== Phase 2 Whole-Day Parquet: {kind} ({ds}) {start_date} ~ {end_date} ===", flush=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    td = fetch_v4_data(session, "TaiwanStockTradingDate", start_date=start_date, end_date=end_date)
    dates = sorted({r["date"] for r in td})
    print(f"Trading dates in {year}: {len(dates)}", flush=True)

    frames: list[pd.DataFrame] = []
    t0 = time.time()
    ok_days = 0
    for idx, dt in enumerate(dates, 1):
        raw_df = fetch_storage_object_df(session, ds, dt)
        if raw_df is not None and not raw_df.empty:
            daily_agg = agg_fn(raw_df, dt)
            if daily_agg is not None and not daily_agg.empty:
                frames.append(daily_agg)
                ok_days += 1
        del raw_df
        if idx % 20 == 0 or idx == len(dates):
            print(f"  [{kind}-{year}] {idx}/{len(dates)} days (ok={ok_days}) | {time.time()-t0:.1f}s", flush=True)

    if frames:
        full_df = pd.concat(frames, ignore_index=True)
        out_p = out_dir / f"finmind_{kind}_daily_{year}.parquet"
        full_df.to_parquet(out_p, compression="zstd", index=False)
        print(f"Saved {out_p} ({out_p.stat().st_size / (1024*1024):.2f} MB, {len(full_df):,} rows, {ok_days} days)", flush=True)
    else:
        print(f"[WARN] No data produced for {kind}-{year}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["probe", "phase1_static_macro", "phase1_tdcc", "phase1_daily_chips", "phase1_fundamentals", "phase2_whole_day"])
    ap.add_argument("--repo-dir", default=".")
    ap.add_argument("--out-dir", default="/tmp/finmind_out")
    ap.add_argument("--start-date", default="2020-09-01")
    ap.add_argument("--end-date", default="2026-12-31")
    ap.add_argument("--update-hot", action="store_true")
    ap.add_argument("--kind", choices=["l2", "broker", "kbar"], default="l2")
    ap.add_argument("--year", type=int, default=2026)
    args = ap.parse_args()

    token = get_token()
    session = make_session(token)
    repo_dir = Path(args.repo_dir).resolve()
    out_dir = Path(args.out_dir).resolve()

    if args.mode == "probe":
        mode_probe(session, out_dir)
    elif args.mode == "phase1_static_macro":
        mode_phase1_static_macro(session, repo_dir, out_dir)
    elif args.mode == "phase1_tdcc":
        mode_phase1_tdcc(session, repo_dir, out_dir, args.start_date, args.end_date, args.update_hot)
    elif args.mode == "phase1_daily_chips":
        mode_phase1_daily_chips(session, repo_dir, out_dir, args.start_date, args.end_date, args.update_hot)
    elif args.mode == "phase1_fundamentals":
        mode_phase1_fundamentals(session, repo_dir, out_dir, args.start_date, args.end_date)
    elif args.mode == "phase2_whole_day":
        mode_phase2_whole_day(session, out_dir, args.kind, args.year)


if __name__ == "__main__":
    main()
