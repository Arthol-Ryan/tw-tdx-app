import glob
import json
import os
import sys
import time
from collections import defaultdict
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from finmind_pro_pipeline import (
    make_session,
    fetch_v4_data,
    fetch_storage_object_df,
    XXL_AMT_TH,
    XL_AMT_TH,
    L_AMT_TH,
    M_AMT_TH,
)

STOCKS_DIR = os.path.join("docs", "data", "stocks")
KEEP_DAYS = 60

def slot_30m_from_hhmm(hhmm_series: pd.Series) -> pd.Series:
    hh = pd.to_numeric(hhmm_series.str.slice(0, 2), errors="coerce").fillna(-1).astype(np.int32)
    mm = pd.to_numeric(hhmm_series.str.slice(3, 5), errors="coerce").fillna(-1).astype(np.int32)
    tot = hh * 60 + mm
    # Trading hours 09:00 (540) ~ 13:30 (810); fold 13:30 closing auction into 13:00 slot
    valid = (tot >= 540) & (tot <= 815)
    clamped = np.minimum(tot, 809)
    slot_m = ((clamped - 540) // 30) * 30 + 540
    sh = (slot_m // 60).astype(str).str.zfill(2)
    sm = (slot_m % 60).astype(str).str.zfill(2)
    out = sh + ":" + sm
    return out.where(valid, "")

def process_ticks_30m(df: pd.DataFrame, valid_codes: set) -> dict:
    """Return {stock_id: [[hhmm, b_xxl_k, ..., s_s_k], ...]} in thousands of TWD."""
    if df is None or df.empty:
        return {}
    cols = set(df.columns)
    sid_col = "stock_id" if "stock_id" in cols else None
    price_col = "deal_price" if "deal_price" in cols else ("close" if "close" in cols else "price")
    vol_col = "volume" if "volume" in cols else "Volume"
    tt_col = "TickType" if "TickType" in cols else ("tick_type" if "tick_type" in cols else None)
    time_col = "Time" if "Time" in cols else ("time" if "time" in cols else None)
    if not sid_col or not time_col:
        return {}

    sub = df[df[sid_col].astype(str).isin(valid_codes)][
        [c for c in [sid_col, time_col, price_col, vol_col, tt_col] if c is not None]
    ].copy()
    if sub.empty:
        return {}
    sub[sid_col] = sub[sid_col].astype(str)
    sub[price_col] = pd.to_numeric(sub[price_col], errors="coerce").fillna(0.0)
    sub[vol_col] = pd.to_numeric(sub[vol_col], errors="coerce").fillna(0.0)
    if tt_col:
        sub[tt_col] = pd.to_numeric(sub[tt_col], errors="coerce").fillna(0).astype(np.int8)
    else:
        sub["_tt"] = 0
        tt_col = "_tt"

    # Merge same-timestamp parent orders
    grp = sub.groupby([sid_col, time_col, tt_col], sort=False, as_index=False).agg(
        price=(price_col, "last"),
        vol=(vol_col, "sum"),
    )
    grp["slot"] = slot_30m_from_hhmm(grp[time_col].astype(str).str.extract(r"(\d{2}:\d{2})", expand=False).fillna(""))
    grp = grp[grp["slot"] != ""]
    if grp.empty:
        return {}

    grp["amt"] = grp["price"] * grp["vol"] * 1000.0
    a = grp["amt"].values
    b_m = (grp[tt_col].values == 1)
    s_m = (grp[tt_col].values == 2)

    grp["b0"] = np.where(b_m & (a >= XXL_AMT_TH), a, 0.0)
    grp["b1"] = np.where(b_m & (a >= XL_AMT_TH) & (a < XXL_AMT_TH), a, 0.0)
    grp["b2"] = np.where(b_m & (a >= L_AMT_TH) & (a < XL_AMT_TH), a, 0.0)
    grp["b3"] = np.where(b_m & (a >= M_AMT_TH) & (a < L_AMT_TH), a, 0.0)
    grp["b4"] = np.where(b_m & (a < M_AMT_TH), a, 0.0)
    grp["s0"] = np.where(s_m & (a >= XXL_AMT_TH), a, 0.0)
    grp["s1"] = np.where(s_m & (a >= XL_AMT_TH) & (a < XXL_AMT_TH), a, 0.0)
    grp["s2"] = np.where(s_m & (a >= L_AMT_TH) & (a < XL_AMT_TH), a, 0.0)
    grp["s3"] = np.where(s_m & (a >= M_AMT_TH) & (a < L_AMT_TH), a, 0.0)
    grp["s4"] = np.where(s_m & (a < M_AMT_TH), a, 0.0)

    agg = grp.groupby([sid_col, "slot"], sort=True, as_index=False)[
        ["b0", "b1", "b2", "b3", "b4", "s0", "s1", "s2", "s3", "s4"]
    ].sum()

    out = defaultdict(list)
    for row in agg.itertuples(index=False):
        vals = [int(round(float(x) / 1000.0)) for x in row[2:12]]
        if sum(vals) > 0:
            out[row[0]].append([row[1]] + vals)
    return out

def process_kbar_30m(df: pd.DataFrame, date_str: str, valid_codes: set) -> dict:
    """Return {stock_id: [{date:'YY-MM-DD HH:MM', open, high, low, close, volume}, ...]}."""
    if df is None or df.empty:
        return {}
    cols = set(df.columns)
    tcol = "minute" if "minute" in cols else ("Time" if "Time" in cols else "time")
    hcol = "high" if "high" in cols else "max"
    lcol = "low" if "low" in cols else "min"
    if "stock_id" not in cols or tcol not in cols:
        return {}

    sub = df[df["stock_id"].astype(str).isin(valid_codes)].copy()
    if sub.empty:
        return {}
    sub["stock_id"] = sub["stock_id"].astype(str)
    sub["_hhmm"] = sub[tcol].astype(str).str.extract(r"(\d{2}:\d{2})", expand=False).fillna("")
    sub["slot"] = slot_30m_from_hhmm(sub["_hhmm"])
    sub = sub[sub["slot"] != ""].sort_values(["stock_id", "_hhmm"])
    if sub.empty:
        return {}

    for c in ["open", hcol, lcol, "close", "volume"]:
        sub[c] = pd.to_numeric(sub[c], errors="coerce").fillna(0.0)

    agg = sub.groupby(["stock_id", "slot"], sort=True, as_index=False).agg(
        o=("open", "first"),
        h=(hcol, "max"),
        l=(lcol, "min"),
        c=("close", "last"),
        v=("volume", "sum"),
    )
    yy_dt = date_str[2:]  # YY-MM-DD
    out = defaultdict(list)
    for row in agg.itertuples(index=False):
        if row.c <= 0:
            continue
        out[row.stock_id].append({
            "date": f"{yy_dt} {row.slot}",
            "open": round(float(row.o), 2),
            "high": round(float(row.h), 2),
            "low": round(float(row.l), 2),
            "close": round(float(row.c), 2),
            "volume": int(round(float(row.v))),
        })
    return out

def main():
    t0 = time.time()
    token = os.environ.get("FINMIND_TOKEN", "").strip()
    if not token:
        raise RuntimeError("FINMIND_TOKEN missing")
    sess = make_session(token)

    stock_files = sorted(glob.glob(os.path.join(STOCKS_DIR, "*.json")))
    valid_codes = {os.path.splitext(os.path.basename(p))[0] for p in stock_files}
    print(f"[60D-30M] Target web stocks: {len(valid_codes)}", flush=True)

    # Get last 60 trading dates
    td_rows = fetch_v4_data(sess, "TaiwanStockTradingDate", start_date="2026-09-15", end_date="2026-12-31")
    all_dates = sorted({str(r["date"])[:10] for r in td_rows if r.get("date")})
    target_dates = all_dates[-KEEP_DAYS:]
    print(f"[60D-30M] Fetching {len(target_dates)} trading days: {target_dates[0]} ~ {target_dates[-1]}", flush=True)

    l2_30m_by_stock = defaultdict(dict)
    kbar_30m_by_stock = defaultdict(list)

    for idx, dt in enumerate(target_dates, 1):
        t_day = time.time()
        df_tick = fetch_storage_object_df(sess, "TaiwanStockPriceTick", dt)
        day_l2 = process_ticks_30m(df_tick, valid_codes)
        for sid, rows in day_l2.items():
            l2_30m_by_stock[sid][dt] = rows

        df_kb = fetch_storage_object_df(sess, "TaiwanStockKBar", dt)
        day_kb = process_kbar_30m(df_kb, dt, valid_codes)
        for sid, rows in day_kb.items():
            kbar_30m_by_stock[sid].extend(rows)

        if idx % 10 == 0 or idx == len(target_dates):
            print(f"  [{idx}/{len(target_dates)}] {dt} | L2 stocks={len(day_l2)}, Kbar stocks={len(day_kb)} ({time.time()-t_day:.1f}s, total {time.time()-t0:.0f}s)", flush=True)

    print(f"[60D-30M] Writing updates & fixing any 1000x pre-IPO L2 unit anomalies across {len(stock_files)} stocks...", flush=True)
    updated_files = 0
    unit_fixed_total = 0

    for fpath in stock_files:
        code = os.path.splitext(os.path.basename(fpath))[0]
        try:
            data = json.load(open(fpath, "r", encoding="utf-8"))
        except Exception:
            continue
        changed = False

        # 1. Merge l2Flow30m (keep newest 60 days)
        new_l2 = l2_30m_by_stock.get(code)
        if new_l2:
            f30 = data.get("l2Flow30m") if isinstance(data.get("l2Flow30m"), dict) else {}
            f30.update(new_l2)
            if len(f30) > KEEP_DAYS:
                for old_d in sorted(f30.keys())[:-KEEP_DAYS]:
                    f30.pop(old_d, None)
            data["l2Flow30m"] = f30
            changed = True

        # 2. Write bars30m (60 trading days, ~540 bars)
        new_kb = kbar_30m_by_stock.get(code)
        if new_kb:
            new_kb.sort(key=lambda x: x["date"])
            data["bars30m"] = new_kb
            changed = True

        # 3. Fix any 1000x Emerging-Stock (興櫃) L2 unit bug on dailyBars
        for b in data.get("dailyBars", []):
            c = float(b.get("close") or 0)
            v = float(b.get("volume") or 0)
            denom = float(b.get("l2DenomAmt") or 0)
            if c > 0 and v > 0 and denom > 5.0 * (c * v * 1000.0):
                b["l2DenomAmt"] = int(round(denom / 1000.0))
                if b.get("l2NetAmt") is not None:
                    b["l2NetAmt"] = int(round(float(b["l2NetAmt"]) / 1000.0))
                if b.get("l2BigNetAmt") is not None:
                    b["l2BigNetAmt"] = int(round(float(b["l2BigNetAmt"]) / 1000.0))
                if isinstance(b.get("l2Amt"), list):
                    b["l2Amt"] = [int(round(float(x) / 1000.0)) for x in b["l2Amt"]]
                unit_fixed_total += 1
                changed = True

        if changed:
            with open(fpath, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            updated_files += 1

    print(f"[60D-30M] COMPLETE in {time.time()-t0:.1f}s | updated_files={updated_files}, unit_fixed_bars={unit_fixed_total}", flush=True)

if __name__ == "__main__":
    main()
