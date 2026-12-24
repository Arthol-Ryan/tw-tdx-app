#!/usr/bin/env python3
"""
Sync monthly TWSE + TPEx MOPS insider/director/major-shareholder lock-up shares (t187ap11).
Outputs compact docs/data/insider_lockup.json (~50 KB) for free-float turnover adjustment
in TIANYAN_CHIP (天眼籌碼).
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone, timedelta

UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
TWSE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap11_L"
TPEX_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O"

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT_DIR, "docs", "data", "insider_lockup.json")


def fetch_json(url, timeout=60):
    out = subprocess.check_output(
        ["curl", "-sS", "-L", "--compressed", "--max-time", str(timeout),
         "-H", "Accept: application/json", "-A", UA, url],
        text=True,
    )
    return json.loads(out)


def parse_int(val):
    if val is None:
        return 0
    s = str(val).replace(",", "").strip()
    if not s or s in ("-", "N/A"):
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def aggregate_market(rows):
    """
    Deduplicate per (company_code, person_name) to avoid double counting
    individuals who hold multiple titles (e.g. 董事本人 + 總經理本人 or 大股東本人).
    """
    per_stock = {}
    ym_latest = ""
    for r in rows:
        code = str(r.get("公司代號") or "").strip()
        if not code:
            continue
        ym = str(r.get("資料年月") or "").strip()
        if ym > ym_latest:
            ym_latest = ym
        name = str(r.get("姓名") or "").strip()
        if not name:
            name = f"__anon_{r.get('職稱', '')}"
        cur = parse_int(r.get("目前持股"))
        rel = parse_int(r.get("內部人關係人目前持股合計"))
        pledge = parse_int(r.get("設質股數")) + parse_int(r.get("內部人關係人設質股數"))

        st = per_stock.setdefault(code, {"names": {}, "ym": ym})
        if ym > st["ym"]:
            st["ym"] = ym
        prev_c, prev_r, prev_p = st["names"].get(name, (0, 0, 0))
        st["names"][name] = (max(prev_c, cur), max(prev_r, rel), max(prev_p, pledge))

    result = {}
    for code, st in per_stock.items():
        tot_shares = sum(c + rel for c, rel, _ in st["names"].values())
        tot_pledge = sum(p for _, _, p in st["names"].values())
        lots = round(tot_shares / 1000.0)
        pledge_lots = round(tot_pledge / 1000.0)
        if lots > 0:
            item = {"lots": lots, "ym": st["ym"]}
            if pledge_lots > 0:
                item["pledgeLots"] = pledge_lots
            result[code] = item
    return result, ym_latest


def main():
    existing = {}
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, "r", encoding="utf-8") as f:
                existing = json.load(f).get("stocks", {})
        except Exception:
            existing = {}

    merged = dict(existing)
    ym_max = ""
    ok_markets = []

    for label, url in [("TWSE", TWSE_URL), ("TPEx", TPEX_URL)]:
        try:
            rows = fetch_json(url, timeout=60)
            if isinstance(rows, list) and len(rows) > 100:
                parsed, ym = aggregate_market(rows)
                merged.update(parsed)
                if ym > ym_max:
                    ym_max = ym
                ok_markets.append(f"{label}:{len(parsed)}")
                print(f"[sync_insider_lockup] {label} ok: {len(parsed)} stocks (ym={ym})")
            else:
                print(f"[sync_insider_lockup] {label} empty/invalid response, keeping existing", file=sys.stderr)
        except Exception as e:
            print(f"[sync_insider_lockup] {label} fetch failed: {e}", file=sys.stderr)

    if not ok_markets:
        print("[sync_insider_lockup] No market fetched successfully; aborting write.", file=sys.stderr)
        sys.exit(0)

    tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "source": "twse_tpex_mops_t187ap11",
        "ym": ym_max,
        "updated_at": tw_now,
        "count": len(merged),
        "markets": ok_markets,
        "stocks": dict(sorted(merged.items())),
    }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"[sync_insider_lockup] Wrote {OUT_PATH} ({len(merged)} stocks, {os.path.getsize(OUT_PATH):,} bytes)")


if __name__ == "__main__":
    main()
