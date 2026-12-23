#!/usr/bin/env python3
"""
Lightweight Intraday Market Snapshot (ZERO Fugle quota!)
Polls free TWSE/TPEx MIS batch endpoint (`mis.twse.com.tw`) to compute:
- updatedAt (UTC+8)
- market breadth (up / down / flat / limitUp / limitDown)
- clickable limit-up & limit-down lists
- sector average change % for the Home heatmap

Writes compact JSON to `docs/data/intraday_snapshot.json`.
"""
import argparse
import datetime
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import urllib.parse
import urllib.request

INDEX_PATH = "docs/data/index.json"
OUT_PATH = "docs/data/intraday_snapshot.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
BATCH_SIZE = 80


def tw_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def is_trading_window(dt):
    if dt.weekday() >= 5:
        return False
    mins = dt.hour * 60 + dt.minute
    return 540 <= mins <= 815  # 09:00 ~ 13:35 TST


def load_universe():
    if not os.path.exists(INDEX_PATH):
        return []
    with open(INDEX_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("stocks") or data.get("items") or list(data.values())
    else:
        items = []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code") or it.get("symbol") or "").strip()
        if not code or len(code) < 4 or not code[0].isdigit():
            continue
        mkt = str(it.get("market") or "").upper()
        ex = "otc" if ("櫃" in mkt or "TPEX" in mkt or "OTC" in mkt) else "tse"
        out.append({
            "code": code,
            "name": str(it.get("name") or code).strip(),
            "sector": str(it.get("sector") or it.get("industry") or "其他").strip(),
            "ex": ex,
        })
    return out


def fetch_batch(batch):
    ex_ch = "|".join(f"{x['ex']}_{x['code']}.tw" for x in batch)
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={urllib.parse.quote(ex_ch)}&json=1&delay=0"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        return payload.get("msgArray") or []
    except Exception:
        return []


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="Run even outside trading hours")
    args = parser.parse_args()

    now = tw_now()
    if not args.force and not is_trading_window(now):
        print(f"Outside TW trading hours ({now.strftime('%Y-%m-%d %H:%M')} TST). Skipping.")
        return

    universe = load_universe()
    if not universe:
        print("No stocks found in docs/data/index.json. Exiting.")
        return
    meta = {x["code"]: x for x in universe}

    up = down = flat = limit_up = limit_down = total = 0
    limit_up_list = []
    limit_down_list = []
    sec_acc = {}
    bucket_defs = [
        {"lbl": "漲停", "type": "u", "cnt": 0},
        {"lbl": ">7%",  "type": "u", "cnt": 0},
        {"lbl": "5-7",  "type": "u", "cnt": 0},
        {"lbl": "3-5",  "type": "u", "cnt": 0},
        {"lbl": "0-3",  "type": "u", "cnt": 0},
        {"lbl": "平",   "type": "f", "cnt": 0},
        {"lbl": "0-3",  "type": "d", "cnt": 0},
        {"lbl": "3-5",  "type": "d", "cnt": 0},
        {"lbl": "5-7",  "type": "d", "cnt": 0},
        {"lbl": ">7%",  "type": "d", "cnt": 0},
        {"lbl": "跌停", "type": "d", "cnt": 0},
    ]

    batches = [universe[i : i + BATCH_SIZE] for i in range(0, len(universe), BATCH_SIZE)]
    all_rows = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(fetch_batch, b) for b in batches]
        for fut in as_completed(futs):
            try:
                all_rows.extend(fut.result() or [])
            except Exception:
                pass
    for _dummy in [0]:
        for row in all_rows:
            code = str(row.get("c") or "").strip()
            if not code or code not in meta:
                continue
            try:
                prev = float(row.get("y") or 0)
            except ValueError:
                prev = 0.0
            z_raw = str(row.get("z") or "").strip()
            try:
                last = float(z_raw) if z_raw and z_raw != "-" else prev
            except ValueError:
                last = prev
            if last <= 0 or prev <= 0:
                continue
            try:
                vol = int(float(row.get("v") or 0))
            except ValueError:
                vol = 0
            pct = (last - prev) / prev * 100.0
            m = meta[code]
            total += 1
            if pct > 0.001:
                up += 1
            elif pct < -0.001:
                down += 1
            else:
                flat += 1

            rec = {
                "code": code,
                "name": m["name"],
                "price": round(last, 2),
                "changePercent": round(pct, 2),
                "volume": vol,
                "sector": m["sector"],
            }
            # TWSE/TPEx limit threshold approximation (>= 9.5% / <= -9.5% or matching u/w fields)
            try:
                u_px = float(row.get("u") or 0)
                w_px = float(row.get("w") or 0)
            except ValueError:
                u_px = w_px = 0.0
            is_lu = (u_px > 0 and last >= u_px - 0.001) or pct >= 9.6
            is_ld = (w_px > 0 and last <= w_px + 0.001) or pct <= -9.6
            if is_lu:
                limit_up += 1
                limit_up_list.append(rec)
                bucket_defs[0]["cnt"] += 1
            elif is_ld:
                limit_down += 1
                limit_down_list.append(rec)
                bucket_defs[10]["cnt"] += 1
            elif pct >= 7.0:
                bucket_defs[1]["cnt"] += 1
            elif pct >= 5.0:
                bucket_defs[2]["cnt"] += 1
            elif pct >= 3.0:
                bucket_defs[3]["cnt"] += 1
            elif pct > 0.001:
                bucket_defs[4]["cnt"] += 1
            elif pct <= -7.0:
                bucket_defs[9]["cnt"] += 1
            elif pct <= -5.0:
                bucket_defs[8]["cnt"] += 1
            elif pct <= -3.0:
                bucket_defs[7]["cnt"] += 1
            elif pct < -0.001:
                bucket_defs[6]["cnt"] += 1
            else:
                bucket_defs[5]["cnt"] += 1

            sec = m["sector"] or "其他"
            if sec not in sec_acc:
                sec_acc[sec] = {"sum": 0.0, "cnt": 0, "up": 0, "down": 0, "top": None}
            sa = sec_acc[sec]
            sa["sum"] += pct
            sa["cnt"] += 1
            if pct > 0.001:
                sa["up"] += 1
            elif pct < -0.001:
                sa["down"] += 1
            if sa["top"] is None or pct > sa["top"]["changePercent"]:
                sa["top"] = {"code": code, "name": m["name"], "changePercent": round(pct, 2)}

        pass

    limit_up_list.sort(key=lambda x: (-x["volume"], x["code"]))
    limit_down_list.sort(key=lambda x: (-x["volume"], x["code"]))

    sectors = {}
    for sec, sa in sec_acc.items():
        if sa["cnt"] <= 0:
            continue
        sectors[sec] = {
            "avgPct": round(sa["sum"] / sa["cnt"], 2),
            "count": sa["cnt"],
            "up": sa["up"],
            "down": sa["down"],
            "top": sa["top"],
        }

    out = {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M"),
        "updatedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "twse_mis_snapshot",
        "breadth": {
            "total": total,
            "up": up,
            "down": down,
            "flat": flat,
            "limitUp": limit_up,
            "limitDown": limit_down,
        },
        "buckets": bucket_defs,
        "limitUpList": limit_up_list[:60],
        "limitDownList": limit_down_list[:60],
        "sectors": sectors,
    }
    if (up + down + flat) == 0:
        print("[warn] fetched 0 stocks from TWSE MIS; preserving previous intraday_snapshot.json")
        return
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"SNAPSHOT_OK total={total} up={up} down={down} lu={limit_up} ld={limit_down} sectors={len(sectors)}")


if __name__ == "__main__":
    main()
