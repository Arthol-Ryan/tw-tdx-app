#!/usr/bin/env python3
"""
Fetch free official TWSE OpenAPI major announcements (t187ap04_L)
and ex-dividend/ex-rights schedule (TWT48U_ALL). ZERO Fugle quota!
Outputs compact JSON to docs/data/events_news.json.
"""
import datetime
import json
import os
import urllib.request

UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
OUT_PATH = "docs/data/events_news.json"


def roc_to_iso(val):
    s = "".join(ch for ch in str(val or "") if ch.isdigit())
    if len(s) == 7:
        y = int(s[:3]) + 1911
        return f"{y:04d}-{s[3:5]}-{s[5:7]}"
    if len(s) == 6:
        y = int(s[:2]) + 1911
        return f"{y:04d}-{s[2:4]}-{s[4:6]}"
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def main():
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    ann_by_code = {}
    latest_ann = []
    exdiv_by_code = {}

    # 1) TWSE 重大訊息 (t187ap04_L)
    try:
        rows = fetch_json("https://openapi.twse.com.tw/v1/opendata/t187ap04_L")
        for r in rows if isinstance(rows, list) else []:
            code = str(r.get("公司代號") or "").strip()
            name = str(r.get("公司名稱") or code).strip()
            title = str(r.get("主旨 ") or r.get("主旨") or "").strip()
            date_iso = roc_to_iso(r.get("事實發生日") or r.get("發言日期"))
            if not code or not title or not date_iso:
                continue
            item = {
                "code": code,
                "name": name,
                "date": date_iso,
                "title": title[:120],
                "clause": str(r.get("符合條款") or "").strip(),
            }
            ann_by_code.setdefault(code, []).append(item)
            latest_ann.append(item)
    except Exception as e:
        print("WARN t187ap04_L:", e)

    latest_ann.sort(key=lambda x: x["date"], reverse=True)
    for code in ann_by_code:
        ann_by_code[code].sort(key=lambda x: x["date"], reverse=True)
        ann_by_code[code] = ann_by_code[code][:8]

    # 2) TWSE 除權息預告 (TWT48U_ALL)
    try:
        rows = fetch_json("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL")
        for r in rows if isinstance(rows, list) else []:
            code = str(r.get("Code") or "").strip()
            name = str(r.get("Name") or code).strip()
            date_iso = roc_to_iso(r.get("Date"))
            if not code or not date_iso:
                continue
            kind = str(r.get("Exdividend") or "息").strip()
            cash_raw = str(r.get("CashDividend") or "").strip()
            stk_raw = str(r.get("StockDividendRatio") or "").strip()
            try:
                cash = round(float(cash_raw), 4) if cash_raw else 0.0
            except ValueError:
                cash = 0.0
            try:
                stk = round(float(stk_raw), 4) if stk_raw else 0.0
            except ValueError:
                stk = 0.0
            parts = []
            if cash > 0:
                parts.append(f"現股息{cash:g}")
            if stk > 0:
                parts.append(f"股利{stk:g}")
            label = f"除{kind}" + (f" ({'／'.join(parts)})" if parts else "")
            exdiv_by_code.setdefault(code, []).append({
                "code": code,
                "name": name,
                "date": date_iso,
                "kind": kind,
                "cashDividend": cash,
                "stockDividend": stk,
                "title": label,
            })
    except Exception as e:
        print("WARN TWT48U_ALL:", e)

    out = {
        "date": now.strftime("%Y-%m-%d"),
        "updatedAt": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "TWSE OpenAPI",
        "counts": {
            "announcements": len(latest_ann),
            "exDividends": sum(len(v) for v in exdiv_by_code.values()),
        },
        "latestAnnouncements": latest_ann[:50],
        "announcements": ann_by_code,
        "exDividends": exdiv_by_code,
    }
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"EVENTS_NEWS_OK ann={len(latest_ann)} exdiv={out['counts']['exDividends']} -> {OUT_PATH}")


if __name__ == "__main__":
    main()
