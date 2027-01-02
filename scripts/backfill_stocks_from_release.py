import glob
import json
import os
import time
import pandas as pd

COLD = "cold_parquets"
STOCKS_DIR = os.path.join("docs", "data", "stocks")

t0 = time.time()
l2_cols = [
    "stock_id", "date",
    "b_xxl_amt", "b_xl_amt", "b_l_amt", "b_m_amt", "b_s_amt",
    "s_xxl_amt", "s_xl_amt", "s_l_amt", "s_m_amt", "s_s_amt",
    "l2BuyAmt", "l2SellAmt", "l2NetAmt", "l2BigNetAmt", "l2BigNet", "l2Ratio",
]
l2_dfs = []
for p in sorted(glob.glob(os.path.join(COLD, "finmind_l2_daily_*.parquet"))):
    df = pd.read_parquet(p, columns=l2_cols)
    df["date"] = df["date"].astype(str).str.slice(0, 10)
    l2_dfs.append(df)
l2_all = pd.concat(l2_dfs, ignore_index=True)

kb_cols = ["stock_id", "date", "vwap", "close_vs_vwap_pct", "close30_ret"]
kb_dfs = []
for p in sorted(glob.glob(os.path.join(COLD, "finmind_kbar_daily_*.parquet"))):
    df = pd.read_parquet(p, columns=kb_cols)
    df["date"] = df["date"].astype(str).str.slice(0, 10)
    kb_dfs.append(df)
kb_all = pd.concat(kb_dfs, ignore_index=True)
print(f"Loaded L2={len(l2_all):,}, Kbar={len(kb_all):,} in {time.time()-t0:.1f}s")

l2_groups = {}
for sid, grp in l2_all.groupby("stock_id", sort=False):
    dmap = {}
    for row in grp.itertuples(index=False):
        b_xxl, b_xl, b_l, b_m, b_s = row[2], row[3], row[4], row[5], row[6]
        s_xxl, s_xl, s_l, s_m, s_s = row[7], row[8], row[9], row[10], row[11]
        denom = float(row[12] or 0) + float(row[13] or 0)
        if denom <= 0:
            denom = float(b_xxl + b_xl + b_l + b_m + b_s + s_xxl + s_xl + s_l + s_m + s_s)
        dmap[row[1]] = (
            round(float(row[17] or 0), 5),
            int(round(float(row[14] or 0))),
            int(round(denom)),
            int(round(float(row[15] or 0))),
            int(round(float(row[16] or 0))),
            [
                int(round(float(b_xxl or 0))), int(round(float(b_xl or 0))),
                int(round(float(b_l or 0))), int(round(float(b_m or 0))), int(round(float(b_s or 0))),
                int(round(float(s_xxl or 0))), int(round(float(s_xl or 0))),
                int(round(float(s_l or 0))), int(round(float(s_m or 0))), int(round(float(s_s or 0))),
            ],
        )
    l2_groups[str(sid)] = dmap

kb_groups = {}
for sid, grp in kb_all.groupby("stock_id", sort=False):
    dmap = {}
    for row in grp.itertuples(index=False):
        vw, cv, c30 = row[2], row[3], row[4]
        if pd.notna(vw) and vw > 0:
            dmap[row[1]] = (
                round(float(vw), 2),
                round(float(cv), 2) if pd.notna(cv) else None,
                round(float(c30), 2) if pd.notna(c30) else None,
            )
    kb_groups[str(sid)] = dmap

del l2_all, l2_dfs, kb_all, kb_dfs
updated = 0
for fpath in sorted(glob.glob(os.path.join(STOCKS_DIR, "*.json"))):
    code = os.path.splitext(os.path.basename(fpath))[0]
    l2m = l2_groups.get(code)
    kbm = kb_groups.get(code)
    if not l2m and not kbm:
        continue
    try:
        data = json.load(open(fpath, "r", encoding="utf-8"))
    except Exception:
        continue
    bars = data.get("dailyBars")
    if not isinstance(bars, list) or not bars:
        continue
    changed = False
    for b in bars:
        dt = b.get("date")
        if not dt:
            continue
        if l2m and dt in l2m and not (isinstance(b.get("l2Amt"), list) and len(b["l2Amt"]) == 10):
            lr, lnet, lden, lbna, lbn, lamt = l2m[dt]
            if lden > 0:
                b["l2Ratio"] = lr
                b["l2NetAmt"] = lnet
                b["l2DenomAmt"] = lden
                b["l2BigNetAmt"] = lbna
                b["l2BigNet"] = lbn
                b["l2Amt"] = lamt
                changed = True
        if kbm and dt in kbm and b.get("vwap") is None:
            vw, cv, c30 = kbm[dt]
            b["vwap"] = vw
            if cv is not None: b["closeVsVwapPct"] = cv
            if c30 is not None: b["close30Ret"] = c30
            changed = True
    if changed:
        with open(fpath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        updated += 1

print(f"DONE in {time.time()-t0:.1f}s: updated={updated}")
