#!/usr/bin/env python3
"""
全市場 (2,339 檔) 60 交易日籌碼・外資/投信/自營商持股%・資券・現股當沖高速批次建庫
====================================================================================
Phase 1: 證交所 TWSE + 櫃買中心 TPEx 官方全市場批次 API（1 次請求 = 全市場，0 配額限制）
  - 三大法人買賣超 (T86 / 3itrade_hedge)
  - 外資持股% + 發行股數 (MI_QFIIS / insti/qfii)
  - 融資融券餘額與增減 (MI_MARGN / margin_bal)
  - 現股當沖張數與金額 (TWTB4U / tpex intraday/stat)
Phase 2: 嘉實資訊 MoneyDJ（XQ 同源，富邦／國泰／元大三鏡像 6 執行緒）
  - 抓取每檔最新投信／自營商估計持股張數基準點，搭配 Phase 1 的 60 日買賣超與發行股數反推 60 日 trustPct / dealerPct
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import json
import re
import time
import urllib3
from pathlib import Path
from typing import Any

import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS_TWSE = {"User-Agent": UA}
HEADERS_TPEX = {
    "User-Agent": UA,
    "Origin": "https://www.tpex.org.tw",
    "Referer": "https://www.tpex.org.tw/zh-tw/mainboard/trading/major-institutional/stock-ocfi.html",
}
MONEYDJ_ZCL_MIRRORS = [
    "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zcl/zcl.djhtm",
    "https://djinfo.cathaysec.com.tw/z/zc/zcl/zcl.djhtm",
    "https://jdata.yuanta.com.tw/z/zc/zcl/zcl.djhtm",
]


def to_num(val: Any) -> float:
    if val is None:
        return 0.0
    s = re.sub(r"[,%\s\xa0<][^>]*>|[,%\s\xa0]", "", str(val))
    s = str(val).replace(",", "").replace("%", "").strip()
    s = re.sub(r"<.*?>", "", s).strip()
    if not s or s in {"--", "-", "N/A", "nan", "null"}:
        return 0.0
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        return float(s)
    except ValueError:
        return 0.0


def iso_to_roc(iso_d: str) -> str:
    y, m, d = iso_d.split("-")
    return f"{int(y) - 1911}/{m}/{d}"


def get_json(session: requests.Session, url: str, headers: dict, method: str = "GET", data: dict | None = None) -> dict | None:
    for attempt in range(3):
        try:
            if method == "POST":
                r = session.post(url, data=data, headers=headers, timeout=20, verify=False)
            else:
                r = session.get(url, headers=headers, timeout=20, verify=False)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        time.sleep(1.2 * (attempt + 1))
    return None


def fetch_twse_t86(session: requests.Session, ymd: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ymd}&selectType=ALLBUT0999&response=json", HEADERS_TWSE)
    if not js:
        return out
    rows = js.get("data") or []
    if not rows and isinstance(js.get("tables"), list):
        for t in js["tables"]:
            if "外陸資" in str(t.get("fields", "")):
                rows = t.get("data") or []
                break
    for r in rows:
        if len(r) < 12:
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        f_v = int(round((to_num(r[4]) + to_num(r[7])) / 1000.0))
        t_v = int(round(to_num(r[10]) / 1000.0))
        d_v = int(round(to_num(r[11]) / 1000.0))
        out[code] = {"foreign": f_v, "trust": t_v, "dealer": d_v, "inst": f_v + t_v + d_v, "mainNet": f_v + t_v + d_v}
    return out


def fetch_tpex_inst(session: requests.Session, roc_d: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&o=json&se=EW&t=D&d={roc_d}", HEADERS_TPEX)
    if not js:
        return out
    rows = js.get("aaData") or ((js.get("tables") or [{}])[0].get("data") if js.get("tables") else []) or []
    for r in rows:
        if len(r) < 23:
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        f_v = int(round(to_num(r[10]) / 1000.0))
        t_v = int(round(to_num(r[13]) / 1000.0))
        d_v = int(round(to_num(r[22]) / 1000.0))
        out[code] = {"foreign": f_v, "trust": t_v, "dealer": d_v, "inst": f_v + t_v + d_v, "mainNet": f_v + t_v + d_v}
    return out


def fetch_twse_qfiis(session: requests.Session, ymd: str) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    js = get_json(session, f"https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS?date={ymd}&selectType=ALLBUT0999&response=json", HEADERS_TWSE)
    if not js:
        return out
    fields = js.get("fields") or []
    rows = js.get("data") or []
    if not rows and isinstance(js.get("tables"), list):
        for t in js["tables"]:
            if t.get("data"):
                fields = t.get("fields") or []
                rows = t["data"]
                break
    pct_idx = next((i for i, c in enumerate(fields) if "全體" in str(c) and "持股比率" in str(c)), 7)
    for r in rows:
        if len(r) <= max(3, pct_idx):
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        out[code] = {"issued": to_num(r[3]), "foreignPct": round(to_num(r[pct_idx]), 2)}
    return out


def fetch_tpex_qfiis(session: requests.Session, roc_d: str) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    js = get_json(session, "https://www.tpex.org.tw/www/zh-tw/insti/qfii", HEADERS_TPEX, method="POST", data={"date": roc_d, "type": "Daily", "response": "json"})
    if not js or not js.get("tables"):
        return out
    rows = js["tables"][0].get("data") or []
    for r in rows:
        if len(r) < 8:
            continue
        code = str(r[1]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        out[code] = {"issued": to_num(r[3]), "foreignPct": round(to_num(r[7]), 2)}
    return out


def fetch_twse_margin(session: requests.Session, ymd: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ymd}&selectType=ALL&response=json", HEADERS_TWSE)
    if not js or not isinstance(js.get("tables"), list):
        return out
    rows = next((t.get("data") for t in js["tables"] if "融資" in str(t.get("title", "")) and len(t.get("data") or []) > 50), None) or []
    for r in rows:
        if len(r) < 13:
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        m_bal = int(round(to_num(r[6])))
        m_prev = int(round(to_num(r[5])))
        s_bal = int(round(to_num(r[12])))
        s_prev = int(round(to_num(r[11])))
        out[code] = {"marginBal": m_bal, "marginNet": m_bal - m_prev, "shortBal": s_bal, "shortNet": s_bal - s_prev}
    return out


def fetch_tpex_margin(session: requests.Session, roc_d: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/margin_bal_result.php?l=zh-tw&o=json&d={roc_d}&s=0,asc,0", HEADERS_TPEX)
    if not js:
        return out
    rows = js.get("aaData") or ((js.get("tables") or [{}])[0].get("data") if js.get("tables") else []) or []
    for r in rows:
        if len(r) < 15:
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        m_bal = int(round(to_num(r[6])))
        m_net = int(round(to_num(r[3]) - to_num(r[4]) - to_num(r[5])))
        s_bal = int(round(to_num(r[14])))
        s_net = int(round(to_num(r[11]) - to_num(r[12]) - to_num(r[13])))
        out[code] = {"marginBal": m_bal, "marginNet": m_net, "shortBal": s_bal, "shortNet": s_net}
    return out


def fetch_twse_daytrade(session: requests.Session, ymd: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    js = get_json(session, f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?date={ymd}&response=json", HEADERS_TWSE)
    if not js or not isinstance(js.get("tables"), list):
        return out
    rows = []
    for t in js["tables"]:
        if len(t.get("data") or []) > 50:
            rows = t["data"]
            break
    for r in rows:
        if len(r) < 6:
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        vol_lots = round(to_num(r[3]) / 1000.0, 2)
        b_amt = to_num(r[4])
        s_amt = to_num(r[5])
        amt = int(round((b_amt + s_amt) / 2.0)) if (b_amt + s_amt) > 0 else 0
        out[code] = {"dayTradeVol": vol_lots, "dayTradeAmt": amt}
    return out


def fetch_tpex_daytrade(session: requests.Session, roc_d: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    js = get_json(session, "https://www.tpex.org.tw/www/zh-tw/intraday/stat", HEADERS_TPEX, method="POST", data={"date": roc_d, "response": "json"})
    rows = []
    if js and isinstance(js.get("tables"), list):
        for t in js["tables"]:
            if len(t.get("data") or []) > 20:
                rows = t["data"]
                break
    if not rows:
        js2 = get_json(session, f"https://www.tpex.org.tw/web/stock/trading/intraday_stat/intraday_trading_stat_result.php?l=zh-tw&o=json&d={roc_d}", HEADERS_TPEX)
        if js2:
            rows = js2.get("aaData") or ((js2.get("tables") or [{}])[0].get("data") if js2.get("tables") else []) or []
    for r in rows:
        if len(r) < 6:
            continue
        code = str(r[0]).strip()
        if not re.fullmatch(r"\d{4}", code):
            continue
        vol_lots = round(to_num(r[3]) / 1000.0, 2)
        b_amt = to_num(r[4])
        s_amt = to_num(r[5])
        amt = int(round((b_amt + s_amt) / 2.0)) if (b_amt + s_amt) > 0 else 0
        out[code] = {"dayTradeVol": vol_lots, "dayTradeAmt": amt}
    return out


def fetch_moneydj_anchor(code: str, mirror_idx: int) -> tuple[str, dict[str, tuple[int, int]]]:
    """回傳 (code, {YYYY-MM-DD: (trustHoldLots, dealerHoldLots)})，僅抓最新 5 日當基準點（極速）。"""
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA})
    order = [MONEYDJ_ZCL_MIRRORS[(mirror_idx + k) % len(MONEYDJ_ZCL_MIRRORS)] for k in range(len(MONEYDJ_ZCL_MIRRORS))]
    for base_url in order:
        try:
            r = sess.get(base_url, params={"a": code}, timeout=12)
            if r.status_code != 200:
                continue
            html = r.content.decode("cp950", errors="ignore")
            res: dict[str, tuple[int, int]] = {}
            for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
                raw_cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.S | re.I)
                if len(raw_cells) < 10:
                    continue
                cells = [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip() for c in raw_cells]
                m = re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$", cells[0])
                if not m:
                    continue
                iso_d = f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
                res[iso_d] = (int(round(to_num(cells[6]))), int(round(to_num(cells[7]))))
            if res:
                return code, res
        except Exception:
            continue
    return code, {}


def main() -> None:
    parser = argparse.ArgumentParser(description="全市場 60 日官方批次籌碼/資券/當沖 + 嘉實投信自營持股% 回補")
    parser.add_argument("--days", type=int, default=62, help="回補最近 N 個交易日（預設 62）")
    parser.add_argument("--data-dir", default="docs/data/stocks")
    parser.add_argument("--start-date", default="", help="指定起日 YYYY-MM-DD（可搭配 --end-date 分段回補）")
    parser.add_argument("--end-date", default="", help="指定迄日 YYYY-MM-DD（可搭配 --start-date 分段回補）")
    parser.add_argument("--skip-moneydj", action="store_true")
    parser.add_argument("--skip-daytrade", action="store_true")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    stock_files = sorted(data_dir.glob("*.json"))
    print(f"=== 全市場批次建庫啟動：共 {len(stock_files)} 檔個股 ===")

    # 從 2330.json 取得最近 N 個真實台股交易日清單
    ref_path = data_dir / "2330.json"
    ref_bars = json.loads(ref_path.read_text(encoding="utf-8")).get("dailyBars") or []
    all_ref_dates = [str(b["date"])[:10] for b in ref_bars]
    if args.start_date or args.end_date:
        s_d = (args.start_date or "0000-01-01").strip()
        e_d = (args.end_date or "9999-12-31").strip()
        target_dates = [d for d in all_ref_dates if s_d <= d <= e_d]
    else:
        target_dates = all_ref_dates[-args.days:]
    if not target_dates:
        print("目標日期區間無交易日，結束。")
        return
    print(f"目標交易日：{target_dates[0]} ～ {target_dates[-1]}（共 {len(target_dates)} 日）")

    session = requests.Session()
    # per_stock[code][date] = {fields...}
    per_stock: dict[str, dict[str, dict[str, Any]]] = {}
    issued_by_code: dict[str, float] = {}

    for idx, iso_d in enumerate(target_dates, 1):
        ymd = iso_d.replace("-", "")
        roc_d = iso_to_roc(iso_d)

        inst_m = {}
        inst_m.update(fetch_twse_t86(session, ymd))
        inst_m.update(fetch_tpex_inst(session, roc_d))
        time.sleep(0.35)

        qf_m = {}
        qf_m.update(fetch_twse_qfiis(session, ymd))
        qf_m.update(fetch_tpex_qfiis(session, roc_d))
        time.sleep(0.35)

        mg_m = {}
        mg_m.update(fetch_twse_margin(session, ymd))
        mg_m.update(fetch_tpex_margin(session, roc_d))
        time.sleep(0.35)

        dt_m = {}
        if not args.skip_daytrade:
            dt_m.update(fetch_twse_daytrade(session, ymd))
            dt_m.update(fetch_tpex_daytrade(session, roc_d))
            time.sleep(0.35)

        all_codes_day = set(inst_m) | set(qf_m) | set(mg_m) | set(dt_m)
        for c in all_codes_day:
            rec = per_stock.setdefault(c, {}).setdefault(iso_d, {})
            if c in inst_m:
                rec.update(inst_m[c])
            if c in qf_m:
                rec["foreignPct"] = qf_m[c]["foreignPct"]
                if qf_m[c]["issued"] > 0:
                    issued_by_code[c] = qf_m[c]["issued"]
            if c in mg_m:
                rec.update(mg_m[c])
            if c in dt_m:
                rec.update(dt_m[c])

        if idx % 10 == 0 or idx == len(target_dates):
            print(
                f"  [Phase 1] {idx}/{len(target_dates)} {iso_d} | "
                f"法人={len(inst_m)} 外資%={len(qf_m)} 資券={len(mg_m)} 當沖={len(dt_m)}",
                flush=True,
            )

    # Phase 2: 嘉實 MoneyDJ 三鏡像抓取所有 4 碼股票最新投信/自營商估計持股張數
    dj_anchors: dict[str, dict[str, tuple[int, int]]] = {}
    if not args.skip_moneydj:
        codes_4 = [p.stem for p in stock_files if re.fullmatch(r"\d{4}", p.stem) and not p.stem.startswith("00")]
        print(f"\n=== Phase 2：抓取 {len(codes_4)} 檔嘉實投信／自營商持股基準（6 執行緒三鏡像） ===", flush=True)
        done = 0
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(fetch_moneydj_anchor, c, i): c for i, c in enumerate(codes_4)}
            for fut in as_completed(futs):
                c, res = fut.result()
                if res:
                    dj_anchors[c] = res
                done += 1
                if done % 300 == 0 or done == len(codes_4):
                    print(f"  [Phase 2] {done}/{len(codes_4)}（已取得基準 {len(dj_anchors)} 檔）", flush=True)

    # Phase 3: 合併寫入所有 docs/data/stocks/*.json
    updated = 0
    for spath in stock_files:
        code = spath.stem
        c_days = per_stock.get(code)
        c_dj = dj_anchors.get(code)
        if not c_days and not c_dj:
            continue

        payload = json.loads(spath.read_text(encoding="utf-8"))
        bars = payload.get("dailyBars") or []
        if not bars:
            continue

        changed = False
        if c_days:
            for b in bars:
                d = str(b.get("date") or "")[:10]
                upd = c_days.get(d)
                if not upd:
                    continue
                for k, v in upd.items():
                    b[k] = v
                dt_vol = float(b.get("dayTradeVol") or 0)
                tot_vol = float(b.get("volume") or 0)
                if dt_vol > 0 and tot_vol > 0:
                    b["dayTradeRatio"] = round(min(100.0, (dt_vol / tot_vol) * 100.0), 2)
                changed = True

        # 套用嘉實投信／自營商持股基準並反推近 62 日 trustPct / dealerPct
        issued = issued_by_code.get(code, 0.0)
        if c_dj and issued > 0:
            issued_lots = issued / 1000.0
            tail = bars[-args.days:]
            anchor_i = -1
            for i, b in enumerate(tail):
                d = str(b.get("date") or "")[:10]
                if d in c_dj:
                    t_lots, d_lots = c_dj[d]
                    b["_tL"] = t_lots
                    b["_dL"] = d_lots
                    anchor_i = i
            if anchor_i >= 0:
                for i in range(anchor_i - 1, -1, -1):
                    if "_tL" not in tail[i]:
                        nxt = tail[i + 1]
                        tail[i]["_tL"] = max(0, int(round(nxt["_tL"] - float(nxt.get("trust", 0)))))
                        tail[i]["_dL"] = max(0, int(round(nxt["_dL"] - float(nxt.get("dealer", 0)))))
                for i in range(anchor_i + 1, len(tail)):
                    if "_tL" not in tail[i]:
                        prv = tail[i - 1]
                        tail[i]["_tL"] = max(0, int(round(prv["_tL"] + float(tail[i].get("trust", 0)))))
                        tail[i]["_dL"] = max(0, int(round(prv["_dL"] + float(tail[i].get("dealer", 0)))))
                for b in tail:
                    t_l = b.pop("_tL", None)
                    d_l = b.pop("_dL", None)
                    if t_l is not None and d_l is not None:
                        b["trustPct"] = round(t_l / issued_lots * 100.0, 2)
                        b["dealerPct"] = round(d_l / issued_lots * 100.0, 2)
                        changed = True
        elif issued > 0 and c_days:
            # Back-propagate trustPct/dealerPct backward from existing anchor bar (e.g. 2026-09-16)
            issued_lots = issued / 1000.0
            first_idx = -1
            for i, b in enumerate(bars):
                if b.get("trustPct") is not None and b.get("dealerPct") is not None:
                    first_idx = i
                    break
            if first_idx > 0:
                cur_t = float(bars[first_idx]["trustPct"]) / 100.0 * issued_lots
                cur_d = float(bars[first_idx]["dealerPct"]) / 100.0 * issued_lots
                for i in range(first_idx - 1, -1, -1):
                    nxt = bars[i + 1]
                    b = bars[i]
                    d_str = str(b.get("date") or "")[:10]
                    if d_str not in c_days and b.get("trust") is None and b.get("dealer") is None:
                        break
                    cur_t = max(0.0, cur_t - float(nxt.get("trust") or 0.0))
                    cur_d = max(0.0, cur_d - float(nxt.get("dealer") or 0.0))
                    if b.get("trustPct") is None:
                        b["trustPct"] = round(cur_t / issued_lots * 100.0, 2)
                        changed = True
                    if b.get("dealerPct") is None:
                        b["dealerPct"] = round(cur_d / issued_lots * 100.0, 2)
                        changed = True

        if changed:
            spath.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            updated += 1

    print(f"\n🎉 全市場日籌碼／當沖／資券／投信自營持股% 回補完成！共更新 {updated} 檔個股。")


if __name__ == "__main__":
    main()
