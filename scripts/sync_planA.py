"""方案 A 雲端資料同步引擎（GitHub Actions 免費排程用）。

資料來源與架構：
1. 證交所（TWSE）＆櫃買中心（TPEx）ISIN 清單：全市場上市／上櫃 4 碼一般普通股（約 1,800 檔）。
2. 全市場每日收盤行情（TWSE STOCK_DAY_ALL ＋ TPEx daily_close_quotes）：
   - 2 個 API 請求即可一次更新所有已建庫股票的最新日 K，每日排程只需十餘秒完成全市場更新。
3. 歷史日 K 建庫（yfinance period="max"）：
   - 針對尚未建庫的股票分批（BATCH_LIMIT）抓取上市以來完整日 K＋還原權息價（auto_adjust）。
4. 全市場三大法人買賣超（TWSE T86 ＋ TPEx 3itrade）、本益比／淨值比／殖利率（BWIBBU_ALL ＋ TPEx PE）、
   月營收（OpenAPI t187ap05_L / t187ap05_O）、重大訊息新聞（OpenAPI t187ap04_L / t187ap04_O）。
5. 集保結算所（TDCC）每週 15 級距持股分佈（大戶／散戶張數可於手機端自由調整）。
6. 重點自選股近 60 天真實 5 分 K（yfinance 5m，前端自動重採樣為 5/15/20/60/120 分線）。
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any

import pandas as pd
import requests
import yaml
import yfinance as yf

TW_TZ = timezone(timedelta(hours=8))
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "docs" / "data"
STOCKS_DIR = DATA_DIR / "stocks"
CONFIG_PATH = ROOT_DIR / "config.yaml"

TWSE_LIST_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2"
TPEX_LIST_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=4"
TDCC_CSV_URL = "https://smart.tdcc.com.tw/opendata/getOD.ashx?id=1-5"

TWSE_DAY_ALL_URL = "https://www.twse.com.tw/exchangeReport/STOCK_DAY_ALL?response=json"
TPEX_DAY_ALL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"

TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999"
TPEX_3INSTI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"

TWSE_VAL_URL = "https://www.twse.com.tw/exchangeReport/BWIBBU_ALL?response=json"
TPEX_VAL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"

TWSE_REV_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
TPEX_REV_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"

TWSE_NEWS_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
TPEX_NEWS_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (compatible; tw-tdx-planA/2.0)"})
    return s


def load_config() -> dict[str, Any]:
    if CONFIG_PATH.exists():
        return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
    return {}


def to_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    s = str(val).replace(",", "").replace("%", "").strip()
    if s in ("", "-", "--", "---", "N/A", "nan", "None"):
        return default
    try:
        return float(s)
    except Exception:
        return default


def roc_date_to_iso(roc: str) -> str:
    """將 115/12/16 或 1151216 轉為 2026-12-16。"""
    s = str(roc).strip().replace("-", "/")
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    m = re.match(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", s)
    if m:
        y = int(m.group(1)) + 1911
        return f"{y:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    if re.fullmatch(r"\d{7}", s):
        y = int(s[:3]) + 1911
        return f"{y:04d}-{s[3:5]}-{s[5:7]}"
    return datetime.now(TW_TZ).strftime("%Y-%m-%d")


def fetch_common_stock_universe(session: requests.Session) -> list[dict[str, str]]:
    """抓取所有台股上市＋上櫃『4碼一般普通股』（排除權證、ETF、特別股）。"""
    universe: list[dict[str, str]] = []
    for url, market, suffix in [
        (TWSE_LIST_URL, "市", ".TW"),
        (TPEX_LIST_URL, "櫃", ".TWO"),
    ]:
        try:
            resp = session.get(url, timeout=25)
            resp.encoding = "big5"
            tables = pd.read_html(StringIO(resp.text))
            if not tables:
                continue
            df = tables[0]
            in_stock_section = False
            for _, row in df.iterrows():
                c0 = str(row.iloc[0]).strip()
                if "股票" in c0 and len(c0) < 12:
                    in_stock_section = True
                    continue
                if any(k in c0 for k in ("認購", "ETF", "受益證券", "特別股", "臺灣存託憑證")) and len(c0) < 20:
                    in_stock_section = False
                    continue
                if not in_stock_section:
                    continue
                parts = re.split(r"[\s\u3000]+", c0, maxsplit=1)
                if len(parts) != 2:
                    continue
                code, name = parts[0].strip(), parts[1].strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                sector = str(row.iloc[4]).strip() if len(row) > 4 else "台股"
                universe.append(
                    {
                        "code": code,
                        "name": name,
                        "market": market,
                        "sector": sector if sector != "nan" else "台股",
                        "yf_symbol": f"{code}{suffix}",
                    }
                )
        except Exception as exc:
            print(f"[警告] 抓取{market}清單失敗：{exc}")
    return universe


def fetch_bulk_daily_quotes(session: requests.Session) -> dict[str, dict[str, Any]]:
    """一次抓取全市場上市＋上櫃最新交易日收盤 OHLCV。"""
    out: dict[str, dict[str, Any]] = {}
    # TWSE STOCK_DAY_ALL
    try:
        r = session.get(TWSE_DAY_ALL_URL, timeout=25).json()
        iso_date = roc_date_to_iso(r.get("date", ""))
        for row in r.get("data", []):
            code = str(row[0]).strip()
            if not re.fullmatch(r"\d{4}", code):
                continue
            c = to_float(row[7])
            if c <= 0:
                continue
            o = to_float(row[4], c) or c
            h = to_float(row[5], c) or c
            l = to_float(row[6], c) or c
            vol = int(round(to_float(row[2]) / 1000.0))
            out[code] = {
                "date": iso_date,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "rawOpen": o,
                "rawHigh": h,
                "rawLow": l,
                "rawClose": c,
                "volume": vol,
            }
        print(f"[TWSE] 全市場收盤行情：{len(out)} 檔（{iso_date}）")
    except Exception as exc:
        print(f"[警告] TWSE 全市場行情抓取失敗：{exc}")

    # TPEx daily_close_quotes
    tpex_cnt = 0
    try:
        rows = session.get(TPEX_DAY_ALL_URL, timeout=25).json()
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("SecuritiesCompanyCode", "")).strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                c = to_float(row.get("Close"))
                if c <= 0:
                    continue
                iso_date = roc_date_to_iso(row.get("Date", ""))
                o = to_float(row.get("Open"), c) or c
                h = to_float(row.get("High"), c) or c
                l = to_float(row.get("Low"), c) or c
                vol = int(round(to_float(row.get("TradingShares")) / 1000.0))
                out[code] = {
                    "date": iso_date,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "rawOpen": o,
                    "rawHigh": h,
                    "rawLow": l,
                    "rawClose": c,
                    "volume": vol,
                }
                tpex_cnt += 1
        print(f"[TPEx] 全市場收盤行情：{tpex_cnt} 檔")
    except Exception as exc:
        print(f"[警告] TPEx 全市場行情抓取失敗：{exc}")

    return out


def fetch_bulk_institutional(session: requests.Session) -> dict[str, dict[str, int]]:
    """一次抓取全市場上市＋上櫃最新三大法人買賣超（單位：張）。"""
    out: dict[str, dict[str, int]] = {}
    try:
        r = session.get(TWSE_T86_URL, timeout=25).json()
        for row in r.get("data", []):
            code = str(row[0]).strip()
            if not re.fullmatch(r"\d{4}", code):
                continue
            # 外陸資(不含外資自營) + 外資自營買賣超股數
            foreign = int(round((to_float(row[4]) + to_float(row[7])) / 1000.0))
            trust = int(round(to_float(row[10]) / 1000.0))
            dealer = int(round(to_float(row[11]) / 1000.0))
            inst = int(round(to_float(row[-1]) / 1000.0))
            out[code] = {
                "foreign": foreign,
                "trust": trust,
                "dealer": dealer,
                "inst": inst,
                "mainNet": inst,
            }
        print(f"[T86] TWSE 三大法人：{len(out)} 檔")
    except Exception as exc:
        print(f"[警告] TWSE 三大法人抓取失敗：{exc}")

    tpex_cnt = 0
    try:
        rows = session.get(TPEX_3INSTI_URL, timeout=25).json()
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("SecuritiesCompanyCode", "")).strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                f_raw = row.get("ForeignInvestorsInclude MainlandAreaInvestors-Difference") or row.get("Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference")
                foreign = int(round(to_float(f_raw) / 1000.0))
                trust = int(round(to_float(row.get("SecuritiesInvestmentTrustCompanies-Difference")) / 1000.0))
                dealer = int(round(to_float(row.get("Dealers-Difference")) / 1000.0))
                inst = int(round(to_float(row.get("TotalDifference")) / 1000.0))
                out[code] = {
                    "foreign": foreign,
                    "trust": trust,
                    "dealer": dealer,
                    "inst": inst,
                    "mainNet": inst,
                }
                tpex_cnt += 1
        print(f"[TPEx] 三大法人：{tpex_cnt} 檔")
    except Exception as exc:
        print(f"[警告] TPEx 三大法人抓取失敗：{exc}")
    return out


def fetch_bulk_valuation(session: requests.Session) -> dict[str, dict[str, float]]:
    """一次抓取全市場 PE、PB、現金殖利率。"""
    out: dict[str, dict[str, float]] = {}
    try:
        r = session.get(TWSE_VAL_URL, timeout=25).json()
        for row in r.get("data", []):
            code = str(row[0]).strip()
            if not re.fullmatch(r"\d{4}", code):
                continue
            out[code] = {
                "dy": round(to_float(row[2]), 2),
                "pe": round(to_float(row[4]), 2),
                "pb": round(to_float(row[5]), 2),
            }
    except Exception as exc:
        print(f"[警告] TWSE 估值抓取失敗：{exc}")

    try:
        rows = session.get(TPEX_VAL_URL, timeout=25).json()
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("SecuritiesCompanyCode", "")).strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                out[code] = {
                    "pe": round(to_float(row.get("PriceEarningRatio")), 2),
                    "dy": round(to_float(row.get("DividendYield")), 2),
                    "pb": round(to_float(row.get("PriceBookRatio")), 2),
                }
    except Exception as exc:
        print(f"[警告] TPEx 估值抓取失敗：{exc}")
    print(f"[估值] 已載入 {len(out)} 檔 PE/PB/殖利率。")
    return out


def fetch_bulk_revenues(session: requests.Session) -> dict[str, list[dict[str, Any]]]:
    """抓取最新月營收（TWSE + TPEx OpenAPI）。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for url in (TWSE_REV_URL, TPEX_REV_URL):
        try:
            rows = session.get(url, timeout=25).json()
            if not isinstance(rows, list):
                continue
            for row in rows:
                code = str(row.get("公司代號", "")).strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                ym = str(row.get("資料年月", "")).strip()
                if re.fullmatch(r"\d{4,5}", ym):
                    y = int(ym[:-2]) + 1911
                    m_label = f"{y}-{ym[-2:]}"
                else:
                    m_label = ym or "最新"
                rev_k = to_float(row.get("營業收入-當月營收"))
                mom = round(to_float(row.get("營業收入-上月比較增減(%)")), 2)
                yoy = round(to_float(row.get("營業收入-去年同月增減(%)")), 2)
                rev_str = f"{rev_k / 100000.0:.2f} 億" if rev_k >= 100000 else f"{rev_k:,.0f} 千"
                out.setdefault(code, []).append({"m": m_label, "rev": rev_str, "mom": mom, "yoy": yoy})
        except Exception as exc:
            print(f"[警告] 月營收抓取失敗 ({url})：{exc}")
    print(f"[營收] 已載入 {len(out)} 檔最新月營收。")
    return out


def fetch_bulk_news(session: requests.Session) -> dict[str, list[dict[str, Any]]]:
    """抓取公開資訊觀測站最新重大訊息（倒序排列）。"""
    out: dict[str, list[dict[str, Any]]] = {}
    for url, market_src in ((TWSE_NEWS_URL, "證交所重訊"), (TPEX_NEWS_URL, "櫃買重訊")):
        try:
            rows = session.get(url, timeout=25).json()
            if not isinstance(rows, list):
                continue
            for i, row in enumerate(rows):
                code = str(row.get("公司代號", "")).strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                title = str(row.get("主旨", "")).strip()
                body = str(row.get("說明", "")).strip() or title
                d_iso = roc_date_to_iso(row.get("發言日期", ""))
                t_raw = str(row.get("發言時間", "")).strip()
                t_fmt = f"{t_raw[:2]}:{t_raw[2:4]}" if len(t_raw) >= 4 else ""
                senti = "pos" if any(k in title for k in ("營收", "成長", "訂單", "擴廠", "獲利", "庫藏股", "配息")) else (
                    "neg" if any(k in title for k in ("虧損", "減資", "處分", "裁罰", "違約")) else "neu"
                )
                senti_lbl = "利多" if senti == "pos" else ("偏空" if senti == "neg" else "公告")
                out.setdefault(code, []).append(
                    {
                        "id": f"mops_{code}_{d_iso}_{i}",
                        "title": title,
                        "summary": body[:90] + ("..." if len(body) > 90 else ""),
                        "body": body,
                        "source": market_src,
                        "time": f"{d_iso} {t_fmt}".strip(),
                        "senti": senti,
                        "sentiLabel": senti_lbl,
                    }
                )
        except Exception as exc:
            print(f"[警告] 重大訊息抓取失敗 ({url})：{exc}")
    for code in out:
        out[code].sort(key=lambda x: x["time"], reverse=True)
        out[code] = out[code][:15]
    print(f"[重訊] 已載入 {len(out)} 檔公司最新重大訊息。")
    return out


def fetch_tdcc_latest(session: requests.Session) -> dict[str, list[float]]:
    """抓取集保結算所最新一週全市場 15 級距持股比例（%）。"""
    out: dict[str, list[float]] = {}
    try:
        r = session.get(TDCC_CSV_URL, timeout=45)
        r.encoding = "utf-8-sig"
        df = pd.read_csv(StringIO(r.text))
        for code, grp in df.groupby(df.columns[1]):
            stk = str(code).strip()
            if not re.fullmatch(r"\d{4}", stk):
                continue
            levels = [0.0] * 15
            for _, row in grp.iterrows():
                lv = int(row.iloc[2])
                if 1 <= lv <= 15:
                    levels[lv - 1] = round(float(row.iloc[5]), 2)
            out[stk] = levels
        print(f"[TDCC] 已載入 {len(out)} 檔最新集保 15 級距持股分佈。")
    except Exception as exc:
        print(f"[警告] 集保 TDCC 抓取失敗：{exc}")
    return out


def fetch_stock_full_history(yf_symbol: str) -> list[dict[str, Any]]:
    """首次建庫：單次請求抓取上市以來全部歷史日 K，並以 Adj Close 比例計算還原權息價。"""
    df = yf.download(yf_symbol, period="max", interval="1d", auto_adjust=False, progress=False, threads=False)
    if df is None or df.empty:
        return []
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna(subset=["Close"])
    has_adj = "Adj Close" in df.columns
    bars = []
    for ts, row in df.iterrows():
        ro = float(row["Open"])
        rh = float(row["High"])
        rl = float(row["Low"])
        rc = float(row["Close"])
        ac = float(row["Adj Close"]) if has_adj and pd.notna(row["Adj Close"]) and rc > 0 else rc
        ratio = (ac / rc) if rc > 0 else 1.0
        bars.append(
            {
                "date": str(ts)[:10],
                "open": round(ro * ratio, 2),
                "high": round(rh * ratio, 2),
                "low": round(rl * ratio, 2),
                "close": round(ac, 2),
                "rawOpen": round(ro, 2),
                "rawHigh": round(rh, 2),
                "rawLow": round(rl, 2),
                "rawClose": round(rc, 2),
                "volume": int(round(float(row["Volume"]) / 1000.0)),
            }
        )
    return bars


def fetch_intraday_60m(yf_symbol: str) -> list[dict[str, Any]]:
    """抓取近 730 天（2年）真實 60 分 K（供 60/120 分線使用）。"""
    try:
        df = yf.download(yf_symbol, period="730d", interval="60m", auto_adjust=True, progress=False, threads=False)
        if df is None or df.empty:
            return []
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        bars = []
        for ts, row in df.dropna(subset=["Close"]).iterrows():
            bars.append(
                {
                    "date": str(ts)[2:16],
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                    "volume": int(round(float(row["Volume"]) / 1000.0)),
                }
            )
        return bars
    except Exception:
        return []


def fetch_intraday_5m(yf_symbol: str) -> list[dict[str, Any]]:
    """抓取近 60 天真實 5 分 K（供前端重採樣為 15/20/60/120 分線）。"""
    try:
        df = yf.download(yf_symbol, period="60d", interval="5m", auto_adjust=True, progress=False, threads=False)
        if df is None or df.empty:
            return []
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        bars = []
        for ts, row in df.dropna(subset=["Close"]).iterrows():
            bars.append(
                {
                    "date": str(ts)[5:16],
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                    "volume": int(round(float(row["Volume"]) / 1000.0)),
                }
            )
        return bars
    except Exception:
        return []


def upsert_latest_bar(bars: list[dict[str, Any]], latest_quote: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not latest_quote:
        return bars
    if not bars:
        return [dict(latest_quote)]
    if bars[-1]["date"] == latest_quote["date"]:
        bars[-1].update(latest_quote)
    elif latest_quote["date"] > bars[-1]["date"]:
        bars.append(dict(latest_quote))
    return bars


def main() -> None:
    cfg = load_config()
    batch_limit = int(os.getenv("BATCH_LIMIT", cfg.get("batch_limit", 250)))
    intraday_codes = set(str(c) for c in (cfg.get("intraday_watchlist") or ["2330", "2317", "2454", "2382", "5410", "6488"]))

    STOCKS_DIR.mkdir(parents=True, exist_ok=True)
    session = make_session()

    universe = fetch_common_stock_universe(session)
    if not universe:
        print("[錯誤] 無法取得上市櫃清單，結束本次同步。")
        return
    print(f"已取得全市場一般普通股共 {len(universe)} 檔。")

    bulk_quotes = fetch_bulk_daily_quotes(session)
    inst_map = fetch_bulk_institutional(session)
    val_map = fetch_bulk_valuation(session)
    rev_map = fetch_bulk_revenues(session)
    news_map = fetch_bulk_news(session)
    tdcc_map = fetch_tdcc_latest(session)

    index_path = DATA_DIR / "index.json"
    existing_index: dict[str, Any] = {}
    if index_path.exists():
        try:
            old = json.loads(index_path.read_text(encoding="utf-8"))
            for item in old.get("stocks", []):
                existing_index[item["code"]] = item
        except Exception:
            pass

    backfilled = 0
    updated_existing = 0

    # 先把自選股與未建庫股排前面
    ordered = sorted(
        universe,
        key=lambda x: (
            0 if x["code"] in intraday_codes else 1,
            0 if not (STOCKS_DIR / f"{x['code']}.json").exists() else 1,
            x["code"],
        ),
    )

    for meta in ordered:
        code = meta["code"]
        stock_file = STOCKS_DIR / f"{code}.json"
        payload: dict[str, Any] | None = None

        if stock_file.exists():
            # 已建庫：直接用 TWSE/TPEx 全市場 Bulk API 快速增量更新，不限 batch_limit
            try:
                payload = json.loads(stock_file.read_text(encoding="utf-8"))
                bars = payload.get("dailyBars") or []
                bars = upsert_latest_bar(bars, bulk_quotes.get(code))
                payload["dailyBars"] = bars
                updated_existing += 1
            except Exception:
                payload = None

        if payload is None:
            if backfilled >= batch_limit:
                continue
            bars = fetch_stock_full_history(meta["yf_symbol"])
            if not bars:
                q = bulk_quotes.get(code)
                if not q:
                    continue
                bars = [dict(q)]
            else:
                bars = upsert_latest_bar(bars, bulk_quotes.get(code))
            payload = {
                **meta,
                "source": "雲端真實數據",
                "dailyBars": bars,
            }
            backfilled += 1
            if backfilled % 25 == 0:
                print(f"[建庫進度] 已完成歷史建庫 {backfilled}/{batch_limit} 檔...")
            time.sleep(0.15)

        # 合併最新三大法人、集保、估值、營收、新聞
        bars = payload["dailyBars"]
        if bars:
            inst = inst_map.get(code)
            if inst:
                bars[-1].update(inst)
            tdcc = tdcc_map.get(code)
            if tdcc:
                bars[-1]["tdcc"] = tdcc

        val = val_map.get(code)
        if val:
            payload["pe"] = val["pe"]
            payload["pb"] = val["pb"]
            payload["dy"] = val["dy"]

        if code in rev_map:
            old_revs = {r["m"]: r for r in (payload.get("revenues") or [])}
            for nr in rev_map[code]:
                old_revs[nr["m"]] = nr
            payload["revenues"] = sorted(old_revs.values(), key=lambda x: x["m"], reverse=True)[:12]

        if code in news_map:
            payload["news"] = news_map[code]

        if code in intraday_codes:
            b5 = fetch_intraday_5m(meta["yf_symbol"])
            if b5:
                payload["bars5m"] = b5
            b60 = fetch_intraday_60m(meta["yf_symbol"])
            if b60:
                payload["bars60m"] = b60

        payload["source"] = "雲端真實數據"
        stock_file.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

        last = bars[-1]
        prev = bars[-2] if len(bars) > 1 else last
        pct = ((last["close"] - prev["close"]) / prev["close"] * 100.0) if prev["close"] else 0.0
        existing_index[code] = {
            "code": code,
            "name": meta["name"],
            "market": meta["market"],
            "sector": meta["sector"],
            "close": last["close"],
            "change_pct": round(pct, 2),
            "pe": payload.get("pe", 0),
            "pb": payload.get("pb", 0),
            "dy": payload.get("dy", 0),
            "bars_count": len(bars),
            "last_date": last["date"],
        }

    index_payload = {
        "updated_at": datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "total_universe": len(universe),
        "synced_count": len(existing_index),
        "stocks": sorted(existing_index.values(), key=lambda x: x["code"]),
    }
    index_path.write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"同步完成！新增建庫 {backfilled} 檔、全市場快速增量更新 {updated_existing} 檔；累計雲端已建庫 {len(existing_index)}/{len(universe)} 檔。")


if __name__ == "__main__":
    main()
