#!/usr/bin/env python3
"""
全市場 (2,344 檔，含股票與 ETF) 歷史籌碼・三大法人買賣超・外資/投信/自營商持股%・資券高速批次建庫
====================================================================================================
Phase 1: 證交所 TWSE + 櫃買中心 TPEx 官方全市場批次 API（1 次請求 = 全市場，0 配額限制）
  - 三大法人買賣超 (T86 / 3itrade_hedge)
  - 外資持股% + 發行股數 (MI_QFIIS / insti/qfii)
  - 融資融券餘額與增減 (MI_MARGN / margin_bal)
  - 現股當沖張數與金額 (TWTB4U / tpex intraday/stat，可用 --skip-daytrade 略過)
Phase 2: 嘉實資訊 MoneyDJ（XQ 同源，可用 --skip-moneydj 略過；歷史分段回補時直接由現有 trustPct/dealerPct 基準往回反推）
支援 --auto-batch N 搭配進度檔（由新往舊分批回補，僅在當日 TWSE 與 TPEx 皆成功取回有效筆數時才標記完成）。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    s = re.sub(r"<.*?>", "", str(val)).replace(",", "").replace("%", "").replace("\xa0", "").strip()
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
    for attempt in range(4):
        try:
            if method == "POST":
                r = session.post(url, data=data, headers=headers, timeout=25, verify=False)
            else:
                r = session.get(url, headers=headers, timeout=25, verify=False)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (403, 429, 502, 503):
                time.sleep(2.5 * (attempt + 1))
                continue
        except Exception:
            pass
        time.sleep(1.5 * (attempt + 1))
    return None


def fetch_twse_t86(session: requests.Session, ymd: str, valid_codes: set[str]) -> dict[str, dict[str, int]]:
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
        if code not in valid_codes:
            continue
        f_v = int(round((to_num(r[4]) + to_num(r[7])) / 1000.0))
        t_v = int(round(to_num(r[10]) / 1000.0))
        d_v = int(round(to_num(r[11]) / 1000.0))
        out[code] = {"foreign": f_v, "trust": t_v, "dealer": d_v, "inst": f_v + t_v + d_v, "mainNet": f_v + t_v + d_v}
    return out


def fetch_tpex_inst(session: requests.Session, roc_d: str, valid_codes: set[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&o=json&se=EW&t=D&d={roc_d}", HEADERS_TPEX)
    if not js:
        return out
    rows = js.get("aaData") or ((js.get("tables") or [{}])[0].get("data") if js.get("tables") else []) or []
    for r in rows:
        if len(r) < 23:
            continue
        code = str(r[0]).strip()
        if code not in valid_codes:
            continue
        f_v = int(round(to_num(r[10]) / 1000.0))
        t_v = int(round(to_num(r[13]) / 1000.0))
        d_v = int(round(to_num(r[22]) / 1000.0))
        out[code] = {"foreign": f_v, "trust": t_v, "dealer": d_v, "inst": f_v + t_v + d_v, "mainNet": f_v + t_v + d_v}
    return out


def fetch_twse_qfiis(session: requests.Session, ymd: str, valid_codes: set[str]) -> dict[str, dict[str, float]]:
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
        if code not in valid_codes:
            continue
        out[code] = {"issued": to_num(r[3]), "foreignPct": round(to_num(r[pct_idx]), 2)}
    return out


def fetch_tpex_qfiis(session: requests.Session, roc_d: str, iso_d: str, valid_codes: set[str]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    # Try new TPEx API with roc_d, then fallback to yyyy/mm/dd
    rows = []
    for d_param in (roc_d, iso_d.replace("-", "/")):
        js = get_json(session, "https://www.tpex.org.tw/www/zh-tw/insti/qfii", HEADERS_TPEX, method="POST", data={"date": d_param, "type": "Daily", "response": "json"})
        if js and isinstance(js.get("tables"), list) and js["tables"]:
            cand = js["tables"][0].get("data") or []
            if len(cand) > 20:
                rows = cand
                break
    for r in rows:
        if len(r) < 8:
            continue
        code = str(r[1]).strip()
        if code not in valid_codes:
            continue
        out[code] = {"issued": to_num(r[3]), "foreignPct": round(to_num(r[7]), 2)}
    return out


def fetch_twse_margin(session: requests.Session, ymd: str, valid_codes: set[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?date={ymd}&selectType=ALL&response=json", HEADERS_TWSE)
    if not js or not isinstance(js.get("tables"), list):
        return out
    rows = next((t.get("data") for t in js["tables"] if "融資" in str(t.get("title", "")) and len(t.get("data") or []) > 50), None) or []
    for r in rows:
        if len(r) < 13:
            continue
        code = str(r[0]).strip()
        if code not in valid_codes:
            continue
        m_bal = int(round(to_num(r[6])))
        m_prev = int(round(to_num(r[5])))
        s_bal = int(round(to_num(r[12])))
        s_prev = int(round(to_num(r[11])))
        out[code] = {"marginBal": m_bal, "marginNet": m_bal - m_prev, "shortBal": s_bal, "shortNet": s_bal - s_prev}
    return out


def fetch_tpex_margin(session: requests.Session, roc_d: str, valid_codes: set[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    js = get_json(session, f"https://www.tpex.org.tw/web/stock/margin_trading/margin_balance/margin_bal_result.php?l=zh-tw&o=json&d={roc_d}&s=0,asc,0", HEADERS_TPEX)
    if not js:
        return out
    rows = js.get("aaData") or ((js.get("tables") or [{}])[0].get("data") if js.get("tables") else []) or []
    for r in rows:
        if len(r) < 15:
            continue
        code = str(r[0]).strip()
        if code not in valid_codes:
            continue
        m_bal = int(round(to_num(r[6])))
        m_net = int(round(to_num(r[3]) - to_num(r[4]) - to_num(r[5])))
        s_bal = int(round(to_num(r[14])))
        s_net = int(round(to_num(r[11]) - to_num(r[12]) - to_num(r[13])))
        out[code] = {"marginBal": m_bal, "marginNet": m_net, "shortBal": s_bal, "shortNet": s_net}
    return out


def fetch_twse_daytrade(session: requests.Session, ymd: str, valid_codes: set[str]) -> dict[str, dict[str, Any]]:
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
        if code not in valid_codes:
            continue
        vol_lots = round(to_num(r[3]) / 1000.0, 2)
        b_amt = to_num(r[4])
        s_amt = to_num(r[5])
        amt = int(round((b_amt + s_amt) / 2.0)) if (b_amt + s_amt) > 0 else 0
        out[code] = {"dayTradeVol": vol_lots, "dayTradeAmt": amt}
    return out


def fetch_tpex_daytrade(session: requests.Session, roc_d: str, valid_codes: set[str]) -> dict[str, dict[str, Any]]:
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
        if code not in valid_codes:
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


def load_state(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"done_dates": [], "updated_at": ""}


def save_state(path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="全市場官方批次籌碼/外資持股%/資券/當沖回補")
    parser.add_argument("--days", type=int, default=62, help="回補最近 N 個交易日（預設 62）")
    parser.add_argument("--data-dir", default="docs/data/stocks")
    parser.add_argument("--start-date", default="", help="指定起日 YYYY-MM-DD")
    parser.add_argument("--end-date", default="", help="指定迄日 YYYY-MM-DD")
    parser.add_argument("--auto-batch", type=int, default=0, help="由新往舊分批回補 N 個尚未完成的交易日（搭配 --state-file）")
    parser.add_argument("--state-file", default="docs/data/inst_bulk_state.json")
    parser.add_argument("--sleep-sec", type=float, default=0.65, help="每組 API 間隔秒數（預設 0.65）")
    parser.add_argument("--skip-moneydj", action="store_true")
    parser.add_argument("--skip-daytrade", action="store_true")
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    stock_files = sorted(data_dir.glob("*.json"))
    valid_codes = {p.stem for p in stock_files}
    print(f"=== 全市場批次建庫啟動：共 {len(stock_files)} 檔（含股票與 ETF） ===", flush=True)

    # 從 2330.json 取得真實台股交易日清單
    ref_path = data_dir / "2330.json"
    ref_bars = json.loads(ref_path.read_text(encoding="utf-8")).get("dailyBars") or []
    all_ref_dates = [str(b["date"])[:10] for b in ref_bars]

    state_path = Path(args.state_file)
    state = load_state(state_path) if args.auto_batch > 0 else {"done_dates": []}
    done_dates = set(state.get("done_dates") or [])

    if args.start_date or args.end_date:
        s_d = (args.start_date or "0000-01-01").strip()
        e_d = (args.end_date or "9999-12-31").strip()
        pool = [d for d in all_ref_dates if s_d <= d <= e_d]
    else:
        pool = all_ref_dates[-args.days:]

    if args.auto_batch > 0:
        todo = [d for d in pool if d not in done_dates]
        # Reverse order (newest -> oldest) so trustPct/dealerPct back-propagation chains seamlessly
        target_dates = list(reversed(todo))[:args.auto_batch]
    else:
        target_dates = pool

    if not target_dates:
        print("目標日期區間已全部完成，無需回補。", flush=True)
        return

    print(
        f"本批目標：{len(target_dates)} 個交易日（範圍 {min(target_dates)} ～ {max(target_dates)}）"
        + (f" | 進度 {len(done_dates)}/{len(pool)}" if args.auto_batch > 0 else ""),
        flush=True,
    )

    session = requests.Session()
    per_stock: dict[str, dict[str, dict[str, Any]]] = {}
    issued_by_code: dict[str, float] = {}
    succeeded_dates: list[str] = []
    failed_dates: list[str] = []

    t_start = time.time()
    for idx, iso_d in enumerate(target_dates, 1):
        ymd = iso_d.replace("-", "")
        roc_d = iso_to_roc(iso_d)

        tw_inst = fetch_twse_t86(session, ymd, valid_codes)
        tp_inst = fetch_tpex_inst(session, roc_d, valid_codes)
        inst_m = {**tw_inst, **tp_inst}
        time.sleep(args.sleep_sec)

        tw_qf = fetch_twse_qfiis(session, ymd, valid_codes)
        tp_qf = fetch_tpex_qfiis(session, roc_d, iso_d, valid_codes)
        qf_m = {**tw_qf, **tp_qf}
        time.sleep(args.sleep_sec)

        tw_mg = fetch_twse_margin(session, ymd, valid_codes)
        tp_mg = fetch_tpex_margin(session, roc_d, valid_codes)
        mg_m = {**tw_mg, **tp_mg}
        time.sleep(args.sleep_sec)

        dt_m: dict[str, dict[str, Any]] = {}
        if not args.skip_daytrade:
            dt_m.update(fetch_twse_daytrade(session, ymd, valid_codes))
            dt_m.update(fetch_tpex_daytrade(session, roc_d, valid_codes))
            time.sleep(args.sleep_sec)

        # Only mark date as completed when both TWSE and TPEx institutional data returned healthy counts
        if len(tw_inst) >= 400 and len(tp_inst) >= 200 and len(tw_qf) >= 400 and len(tw_mg) >= 400:
            succeeded_dates.append(iso_d)
        else:
            failed_dates.append(iso_d)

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

        if idx <= 3 or idx % 10 == 0 or idx == len(target_dates):
            print(
                f"  [Phase 1] {idx:3d}/{len(target_dates)} {iso_d} | "
                f"法人(市{len(tw_inst)}/櫃{len(tp_inst)}) "
                f"外資%(市{len(tw_qf)}/櫃{len(tp_qf)}) "
                f"資券(市{len(tw_mg)}/櫃{len(tp_mg)})",
                flush=True,
            )

    # Phase 2: 嘉實 MoneyDJ（歷史模式通常 --skip-moneydj）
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
                    if b.get(k) != v:
                        b[k] = v
                        changed = True
                dt_vol = float(b.get("dayTradeVol") or 0)
                tot_vol = float(b.get("volume") or 0)
                if dt_vol > 0 and tot_vol > 0:
                    ratio = round(min(100.0, (dt_vol / tot_vol) * 100.0), 2)
                    if b.get("dayTradeRatio") != ratio:
                        b["dayTradeRatio"] = ratio
                        changed = True

        # 套用嘉實基準或沿用既有 trustPct / dealerPct 往回反推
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

    if args.auto_batch > 0 and succeeded_dates:
        done_dates.update(succeeded_dates)
        state["done_dates"] = sorted(done_dates)
        state["last_batch_ok"] = len(succeeded_dates)
        state["last_batch_fail"] = len(failed_dates)
        save_state(state_path, state)

    elapsed = time.time() - t_start
    print(
        f"\n[全市場日籌碼回補完成] 更新 {updated} 檔 | 成功 {len(succeeded_dates)}/{len(target_dates)} 日"
        + (f" (待重試 {len(failed_dates)} 日: {failed_dates[:5]})" if failed_dates else "")
        + f" | 耗時 {elapsed:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
