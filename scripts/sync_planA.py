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

import html
import urllib.parse
import xml.etree.ElementTree as ET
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
TDCC_CSV_URL = "https://opendata.tdcc.com.tw/getOD.ashx?id=1-5"

TWSE_DAY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TWSE_QFII_URL = "https://www.twse.com.tw/rwd/zh/fund/MI_QFIIS?response=json&selectType=ALLBUT0999"
TPEX_QFII_URL = "https://www.tpex.org.tw/web/stock/3insti/qfii/qfii_result.php?l=zh-tw&o=json"
TPEX_DAY_ALL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"

TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999"
TPEX_3INSTI_URL = "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading"

TWSE_VAL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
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
    """抓取所有台股上市＋上櫃『4碼一般普通股』與『ETF』（排除權證、特別股、興櫃）。"""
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
            section_mode = None
            for _, row in df.iterrows():
                c0 = str(row.iloc[0]).strip()
                if len(c0) < 22 and not re.match(r"^\d{4}", c0):
                    if "ETF" in c0 and "認購" not in c0 and "認售" not in c0:
                        section_mode = "etf"
                        continue
                    if "股票" in c0 and len(c0) < 12:
                        section_mode = "stock"
                        continue
                    if any(k in c0 for k in ("認購", "認售", "受益證券", "特別股", "臺灣存託憑證", "ETN", "創新板")):
                        section_mode = None
                        continue
                if not section_mode:
                    continue
                parts = re.split(r"[\s\u3000]+", c0, maxsplit=1)
                if len(parts) != 2:
                    continue
                code, name = parts[0].strip(), parts[1].strip()
                if section_mode == "stock":
                    if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                        continue
                    sector = str(row.iloc[4]).strip() if len(row) > 4 else "台股"
                    mkt_label = market
                    sec_label = sector if sector != "nan" else "台股"
                else:
                    if not re.fullmatch(r"00\d{2,4}[A-Z]?", code):
                        continue
                    mkt_label = "ETF"
                    sec_label = "ETF"
                universe.append(
                    {
                        "code": code,
                        "name": name,
                        "market": mkt_label,
                        "sector": sec_label,
                        "yf_symbol": f"{code}{suffix}",
                    }
                )
        except Exception as exc:
            print(f"[警告] 抓取{market}清單失敗：{exc}")
    return universe


def fetch_bulk_daily_quotes(session: requests.Session) -> dict[str, dict[str, Any]]:
    """一次抓取全市場上市＋上櫃最新交易日收盤 OHLCV。"""
    out: dict[str, dict[str, Any]] = {}
    # TWSE MI_INDEX RWD（當日盤後即時更新，比 OpenAPI STOCK_DAY_ALL 早發布）
    twse_ok = False
    try:
        r = session.get(
            "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALLBUT0999",
            timeout=25,
        ).json()
        raw_d = str(r.get("date", "")).strip()
        iso_date = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}" if len(raw_d) == 8 else ""
        tbl = next((t for t in (r.get("tables") or []) if "每日收盤行情" in str(t.get("title", ""))), None)
        if tbl and iso_date:
            for row in tbl.get("data") or []:
                code = str(row[0]).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                    continue
                c = to_float(row[8])
                if c <= 0:
                    continue
                o = to_float(row[5], c) or c
                h = to_float(row[6], c) or c
                l = to_float(row[7], c) or c
                vol = int(round(to_float(row[2]) / 1000.0))
                out[code] = {
                    "date": iso_date,
                    "open": o, "high": h, "low": l, "close": c,
                    "rawOpen": o, "rawHigh": h, "rawLow": l, "rawClose": c,
                    "volume": vol,
                }
            if out:
                twse_ok = True
                print(f"[TWSE MI_INDEX] 全市場收盤行情：{len(out)} 檔（{iso_date}）")
    except Exception as exc:
        print(f"[警告] TWSE MI_INDEX 抓取失敗，改用 OpenAPI：{exc}")

    # TWSE STOCK_DAY_ALL (OpenAPI JSON 備援)
    if not twse_ok:
        try:
            rows = session.get(TWSE_DAY_ALL_URL, timeout=25).json()
            iso_date = ""
            if isinstance(rows, list):
                for row in rows:
                    code = str(row.get("Code", "")).strip()
                    if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                        continue
                    c = to_float(row.get("ClosingPrice"))
                    if c <= 0:
                        continue
                    iso_date = roc_date_to_iso(row.get("Date", ""))
                    o = to_float(row.get("OpeningPrice"), c) or c
                    h = to_float(row.get("HighestPrice"), c) or c
                    l = to_float(row.get("LowestPrice"), c) or c
                    vol = int(round(to_float(row.get("TradeVolume")) / 1000.0))
                    out[code] = {
                        "date": iso_date,
                        "open": o, "high": h, "low": l, "close": c,
                        "rawOpen": o, "rawHigh": h, "rawLow": l, "rawClose": c,
                        "volume": vol,
                    }
            print(f"[TWSE OpenAPI] 全市場收盤行情：{len(out)} 檔（{iso_date}）")
        except Exception as exc:
            print(f"[警告] TWSE 全市場行情抓取失敗：{exc}")

    # TPEx daily_close_quotes
    tpex_cnt = 0
    try:
        rows = session.get(TPEX_DAY_ALL_URL, timeout=25).json()
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("SecuritiesCompanyCode", "")).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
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

    # TPEx RWD fallback（當 OpenAPI 異常或回傳空資料時補抓最新收盤行情）
    if tpex_cnt == 0:
        try:
            r_tp = session.get(
                "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?response=json",
                timeout=25,
            ).json()
            raw_d = str(r_tp.get("date", "")).strip()
            iso_date = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}" if len(raw_d) == 8 else ""
            tbl = (r_tp.get("tables") or [{}])[0]
            if iso_date and tbl:
                fields = [str(f) for f in (tbl.get("fields") or [])]
                vol_idx = next((i for i, f in enumerate(fields) if "成交股數" in f), 8)
                for row in tbl.get("data") or []:
                    if not isinstance(row, list) or len(row) <= vol_idx:
                        continue
                    code = str(row[0]).strip()
                    if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                        continue
                    c = to_float(row[2])
                    if c <= 0:
                        continue
                    o = to_float(row[4], c) or c
                    h = to_float(row[5], c) or c
                    l = to_float(row[6], c) or c
                    vol = int(round(to_float(row[vol_idx]) / 1000.0))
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
                print(f"[TPEx RWD] 全市場收盤行情：{tpex_cnt} 檔（{iso_date}）")
        except Exception as exc:
            print(f"[警告] TPEx RWD 備援抓取失敗：{exc}")

    return out


def fetch_bulk_institutional(session: requests.Session) -> dict[str, dict[str, int]]:
    """一次抓取全市場上市＋上櫃最新三大法人買賣超（單位：張）。"""
    out: dict[str, dict[str, int]] = {}
    try:
        r = session.get(TWSE_T86_URL, timeout=25).json()
        for row in r.get("data", []):
            code = str(row[0]).strip()
            if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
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
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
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


def fetch_google_news_rss(session: requests.Session, code: str, name: str, limit: int = 6) -> list[dict[str, Any]]:
    """抓取該檔股票最新 Google 繁體中文財經新聞 RSS。"""
    out: list[dict[str, Any]] = []
    try:
        q = urllib.parse.quote(f"{code} {name}")
        url = f"https://news.google.com/rss/search?q={q}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        r = session.get(url, timeout=12)
        if r.status_code != 200:
            return out
        root = ET.fromstring(r.content)
        for idx_n, item in enumerate(root.findall(".//item")[:limit]):
            title = html.unescape((item.findtext("title") or "").strip())
            link = (item.findtext("link") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            src = (item.findtext("source") or "財經新聞").strip()
            if not title:
                continue
            # 轉成 YYYY-MM-DD 格式方便排序
            t_str = pub[:16]
            try:
                from email.utils import parsedate_to_datetime
                t_str = parsedate_to_datetime(pub).astimezone(TW_TZ).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass
            out.append({
                "id": f"gn_{code}_{idx_n}",
                "time": t_str,
                "source": src,
                "senti": "neu",
                "sentiLabel": "新聞",
                "title": title,
                "summary": f"來源：{src}（點擊下方連結查看原文）",
                "url": link,
            })
    except Exception:
        pass
    return out


def fetch_company_business(session: requests.Session, name: str, yf_symbol: str) -> str:
    """從 Yahoo Finance 取得公司主營業務，並自動翻譯為繁體中文（不使用維基百科以免同名誤判）。"""
    try:
        info = yf.Ticker(yf_symbol).info or {}
        summary = str(info.get("longBusinessSummary") or "").strip()
        if len(summary) < 25:
            return ""
        eng = summary[:480]
        try:
            q = urllib.parse.quote(eng)
            url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-TW&dt=t&q={q}"
            r = session.get(url, timeout=12)
            if r.status_code == 200:
                data = r.json()
                zh = "".join(seg[0] for seg in (data[0] or []) if seg and seg[0]).strip()
                if zh:
                    return zh[:280] + ("…" if len(zh) > 280 else "")
        except Exception:
            pass
        return ""
    except Exception:
        return ""


def fetch_bulk_company_info(session: requests.Session) -> dict[str, dict[str, str]]:
    """一次抓取全市場上市＋上櫃公司基本資料（全名、實收資本額、董總、成立／上市櫃日、官網）。"""
    out: dict[str, dict[str, str]] = {}
    def fmt_date(d: str) -> str:
        s = re.sub(r"\D", "", str(d or ""))
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else ""
    def fmt_cap(val: Any) -> str:
        num = to_float(val)
        return f"{num / 1e8:.2f} 億" if num > 0 else "-"

    try:
        rows = session.get("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", timeout=35).json()
        if isinstance(rows, list):
            for r in rows:
                code = str(r.get("公司代號", "")).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                    continue
                nm = html.unescape(str(r.get("公司名稱", "")).strip())
                ch = html.unescape(str(r.get("董事長", "")).strip())
                gm = html.unescape(str(r.get("總經理", "")).strip())
                inc = fmt_date(r.get("成立日期", ""))
                lst = fmt_date(r.get("上市日期", ""))
                web = str(r.get("網址", "")).strip()
                parts = [p for p in [
                    nm,
                    f"董事長：{ch}" if ch else "",
                    f"總經理：{gm}" if gm else "",
                    f"成立：{inc}" if inc else "",
                    f"上市：{lst}" if lst else "",
                    f"官網：{web}" if web and web not in ("-", "無") else "",
                ] if p]
                out[code] = {"capital": fmt_cap(r.get("實收資本額")), "intro": "｜".join(parts)}
    except Exception as exc:
        print(f"[警告] TWSE 公司基本資料抓取失敗：{exc}")

    try:
        rows = session.get("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O", timeout=35).json()
        if isinstance(rows, list):
            for r in rows:
                code = str(r.get("SecuritiesCompanyCode", "")).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                    continue
                nm = html.unescape(str(r.get("CompanyName", "")).strip())
                ch = html.unescape(str(r.get("Chairman", "")).strip())
                gm = html.unescape(str(r.get("GeneralManager", "")).strip())
                inc = fmt_date(r.get("DateOfIncorporation", ""))
                lst = fmt_date(r.get("DateOfListing", ""))
                web = str(r.get("WebAddress", "")).strip()
                parts = [p for p in [
                    nm,
                    f"董事長：{ch}" if ch else "",
                    f"總經理：{gm}" if gm else "",
                    f"成立：{inc}" if inc else "",
                    f"上櫃：{lst}" if lst else "",
                    f"官網：{web}" if web and web not in ("-", "無") else "",
                ] if p]
                out[code] = {"capital": fmt_cap(r.get("Paidin.Capital.NTDollars")), "intro": "｜".join(parts)}
    except Exception as exc:
        print(f"[警告] TPEx 公司基本資料抓取失敗：{exc}")
    print(f"[基本資料] 已載入 {len(out)} 檔公司股本與簡介。")
    return out


def fetch_bulk_valuation(session: requests.Session) -> dict[str, dict[str, float]]:
    """一次抓取全市場 PE、PB、現金殖利率。"""
    out: dict[str, dict[str, float]] = {}
    try:
        rows = session.get(TWSE_VAL_URL, timeout=25).json()
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("Code", "")).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                    continue
                out[code] = {
                    "pe": round(to_float(row.get("PEratio")), 2),
                    "dy": round(to_float(row.get("DividendYield")), 2),
                    "pb": round(to_float(row.get("PBratio")), 2),
                }
    except Exception as exc:
        print(f"[警告] TWSE 估值抓取失敗：{exc}")

    try:
        rows = session.get(TPEX_VAL_URL, timeout=25).json()
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("SecuritiesCompanyCode", "")).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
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
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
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
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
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



def fetch_bulk_qfii(session: requests.Session) -> dict[str, dict[str, float]]:
    """抓取全市場發行股數與外資持股比例%。"""
    out: dict[str, dict[str, float]] = {}
    try:
        r = session.get(TWSE_QFII_URL, timeout=25).json()
        for row in r.get("data", []):
            code = str(row[0]).strip()
            if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                continue
            out[code] = {"issued": to_float(row[3]), "foreignPct": round(to_float(row[7]), 2)}
    except Exception as exc:
        print(f"[警告] TWSE 外資持股比例抓取失敗：{exc}")
    try:
        r = session.get(TPEX_QFII_URL, timeout=25).json()
        for row in (r.get("tables") or [{}])[0].get("data", []):
            code = str(row[1]).strip()
            if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                continue
            out[code] = {"issued": to_float(row[3]), "foreignPct": round(to_float(row[7]), 2)}
    except Exception as exc:
        print(f"[警告] TPEx 外資持股比例抓取失敗：{exc}")
    print(f"[QFII] 已載入 {len(out)} 檔外資持股比例與發行股數。")
    return out


def fetch_hist_institutional(session: requests.Session, dates_iso: list[str]) -> dict[str, dict[str, dict[str, int]]]:
    """抓取近 20 個交易日全市場三大法人買賣超（依日期對應）。"""
    by_code: dict[str, dict[str, dict[str, int]]] = {}
    for d_iso in dates_iso[-20:]:
        ymd = d_iso.replace("-", "")
        y, m, d = d_iso.split("-")
        roc_d = f"{int(y)-1911}/{m}/{d}"
        try:
            r = session.get(f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999", timeout=15).json()
            for row in r.get("data", []):
                code = str(row[0]).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                    continue
                foreign = int(round((to_float(row[4]) + to_float(row[7])) / 1000.0))
                trust = int(round(to_float(row[10]) / 1000.0))
                dealer = int(round(to_float(row[11]) / 1000.0))
                inst = int(round(to_float(row[-1]) / 1000.0))
                by_code.setdefault(code, {})[d_iso] = {"foreign": foreign, "trust": trust, "dealer": dealer, "inst": inst, "mainNet": inst}
        except Exception:
            pass
        try:
            r2 = session.get(f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&o=json&se=EW&t=D&d={roc_d}", timeout=15).json()
            for row in (r2.get("tables") or [{}])[0].get("data", []):
                code = str(row[0]).strip()
                if not re.fullmatch(r"(?:\d{4}|00\d{2,4}[A-Z]?)", code):
                    continue
                foreign = int(round(to_float(row[10]) / 1000.0))
                trust = int(round(to_float(row[13]) / 1000.0))
                dealer = int(round(to_float(row[22]) / 1000.0)) if len(row) > 22 else 0
                inst = int(round(to_float(row[-1]) / 1000.0))
                by_code.setdefault(code, {})[d_iso] = {"foreign": foreign, "trust": trust, "dealer": dealer, "inst": inst, "mainNet": inst}
        except Exception:
            pass
        time.sleep(0.15)
    print(f"[歷史籌碼] 已回補 {len(by_code)} 檔近 20 日三大法人資料。")
    return by_code


def fetch_finmind_5y(session: requests.Session, code: str, token: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    tok = f"&token={token}" if token else ""
    """透過 FinMind 免費公開端點取得近 5 年月營收、季度 EPS、毛利率%、營益率%、ROE%。"""
    revs: list[dict[str, Any]] = []
    qtrs: list[dict[str, Any]] = []
    try:
        r = session.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockMonthRevenue&data_id={code}&start_date=2021-01-01{tok}",
            timeout=18,
        ).json()
        rows = r.get("data") or []
        by_ym: dict[str, float] = {}
        for row in rows:
            ym = f"{int(row['revenue_year']):04d}-{int(row['revenue_month']):02d}"
            by_ym[ym] = float(row["revenue"])
        sorted_yms = sorted(by_ym.keys())
        for idx_y, ym in enumerate(sorted_yms):
            rv = by_ym[ym]
            prev_rv = by_ym.get(sorted_yms[idx_y - 1]) if idx_y > 0 else None
            y, m = ym.split("-")
            yoy_rv = by_ym.get(f"{int(y)-1:04d}-{m}")
            mom = round((rv - prev_rv) / prev_rv * 100.0, 2) if prev_rv else 0.0
            yoy = round((rv - yoy_rv) / yoy_rv * 100.0, 2) if yoy_rv else 0.0
            revs.append({"m": ym, "rev": f"{rv / 1e8:.2f} 億", "revNum": round(rv / 1e8, 3), "mom": mom, "yoy": yoy})
        revs.sort(key=lambda x: x["m"], reverse=True)
    except Exception:
        pass

    q_data: dict[str, dict[str, float]] = {}
    try:
        r2 = session.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockFinancialStatements&data_id={code}&start_date=2021-01-01{tok}",
            timeout=18,
        ).json()
        for row in (r2.get("data") or []):
            t = row.get("type")
            if t not in ("EPS", "Revenue", "GrossProfit", "OperatingIncome", "IncomeAfterTaxes"):
                continue
            d = str(row.get("date", ""))
            if len(d) < 7:
                continue
            y, mo = d[:4], int(d[5:7])
            q = f"{y}Q{(mo - 1)//3 + 1}"
            q_data.setdefault(q, {})[t] = float(row["value"])
    except Exception:
        pass

    q_equity: dict[str, float] = {}
    try:
        r3 = session.get(
            f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockBalanceSheet&data_id={code}&start_date=2021-01-01{tok}",
            timeout=18,
        ).json()
        for row in (r3.get("data") or []):
            t = row.get("type")
            if t not in ("EquityAttributableToOwnersOfParent", "Equity"):
                continue
            d = str(row.get("date", ""))
            if len(d) < 7:
                continue
            y, mo = d[:4], int(d[5:7])
            q = f"{y}Q{(mo - 1)//3 + 1}"
            if t == "EquityAttributableToOwnersOfParent" or q not in q_equity:
                q_equity[q] = float(row["value"])
    except Exception:
        pass

    for q in sorted(q_data.keys(), reverse=True)[:20]:
        qd = q_data[q]
        eps = round(qd["EPS"], 2) if "EPS" in qd else None
        if eps is None:
            continue
        rev = qd.get("Revenue")
        gp = qd.get("GrossProfit")
        oi = qd.get("OperatingIncome")
        ni = qd.get("IncomeAfterTaxes")
        eq = q_equity.get(q)
        gm = round(gp / rev * 100.0, 2) if (rev and gp is not None and rev != 0) else None
        om = round(oi / rev * 100.0, 2) if (rev and oi is not None and rev != 0) else None
        roe = round(ni / eq * 100.0, 2) if (eq and ni is not None and eq > 0) else None
        qtrs.append({"q": q, "eps": eps, "gm": gm, "om": om, "roe": roe})
    return revs[:60], qtrs

def fetch_tdcc_latest(session: requests.Session) -> tuple[dict[str, dict[str, Any]], str]:
    """抓取集保結算所最新一週全市場 15 級距持股比例（%）與資料日期。"""
    out: dict[str, dict[str, Any]] = {}
    tdcc_date = ""
    for attempt in range(3):
        try:
            chunks = []
            with session.get(TDCC_CSV_URL, timeout=(15, 60), stream=True) as r:
                r.raise_for_status()
                for chunk in r.iter_content(chunk_size=65536):
                    if chunk:
                        chunks.append(chunk)
            raw = b"".join(chunks).decode("utf-8-sig", errors="replace")
            if len(raw) < 10000:
                continue
            df = pd.read_csv(StringIO(raw))
            if not df.empty:
                d_raw = re.sub(r"\D", "", str(df.iloc[0, 0]))
                if len(d_raw) == 8:
                    tdcc_date = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
            for code, grp in df.groupby(df.columns[1]):
                stk = str(code).strip()
                if not re.fullmatch(r"\d{4}", stk):
                    continue
                levels = [0.0] * 15
                cnts = [0] * 15
                for _, row in grp.iterrows():
                    lv = int(row.iloc[2])
                    if 1 <= lv <= 15:
                        levels[lv - 1] = round(float(row.iloc[5]), 2)
                        try:
                            cnts[lv - 1] = int(float(str(row.iloc[3]).replace(",", "")))
                        except Exception:
                            cnts[lv - 1] = 0
                if sum(levels) > 0:
                    out[stk] = {"bins": levels, "cnts": cnts}
            if out:
                print(f"[TDCC] 已載入 {len(out)} 檔最新集保 15 級距持股分佈（{tdcc_date or '未知日期'}）。")
                return out, tdcc_date
        except Exception as exc:
            print(f"[警告] 集保 TDCC 第 {attempt+1} 次抓取失敗：{exc}")
            time.sleep(2)
    return out, tdcc_date


def _parse_num(val: Any) -> float:
    s = str(val or "").replace(",", "").replace("%", "").strip()
    if not s or s in ("-", "--", "N/A", "nan"):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def _roc_to_iso(s: str) -> str:
    """把民國日期字串 (例如 1151221 或 115/12/21) 轉成 YYYY-MM-DD。"""
    s = str(s or "").strip().replace("/", "").replace("-", "")
    if re.fullmatch(r"\d{7}", s):
        y = int(s[:3]) + 1911
        return f"{y:04d}-{s[3:5]}-{s[5:7]}"
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_bulk_margin(session: requests.Session, lookback_days: int = 2) -> dict[str, dict[str, dict[str, int]]]:
    """抓取全市場最近 lookback_days 個交易日融資／融券餘額與日增減（張），回傳 {code: {YYYY-MM-DD: {...}}}。"""
    out: dict[str, dict[str, dict[str, int]]] = {}
    today_tw = datetime.now(TW_TZ).date()
    cand_dates = [today_tw - timedelta(days=i) for i in range(10)]

    # 1. TWSE 上市：帶日期的 rwd MI_MARGN（更新即時且有明確日期）
    twse_dates: list[str] = []
    for d in cand_dates:
        if len(twse_dates) >= lookback_days:
            break
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        try:
            r = session.get(
                f"https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN?response=json&date={ymd}&selectType=ALL",
                timeout=20,
            )
            if not r.ok:
                continue
            payload = r.json()
            if str(payload.get("stat") or "").upper() != "OK":
                continue
            tables = payload.get("tables") or []
            if len(tables) < 2:
                continue
            rows = tables[1].get("data") or []
            if not rows:
                continue
            resp_date = _roc_to_iso(str(payload.get("date") or ymd))
            if not resp_date or resp_date in twse_dates:
                continue
            cnt = 0
            for row in rows:
                if not isinstance(row, list) or len(row) < 13:
                    continue
                code = str(row[0] or "").strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                m_prev = _parse_num(row[5])
                m_bal = _parse_num(row[6])
                s_prev = _parse_num(row[11])
                s_bal = _parse_num(row[12])
                out.setdefault(code, {})[resp_date] = {
                    "marginBal": int(round(m_bal)),
                    "marginNet": int(round(m_bal - m_prev)),
                    "shortBal": int(round(s_bal)),
                    "shortNet": int(round(s_bal - s_prev)),
                }
                cnt += 1
            if cnt > 0:
                twse_dates.append(resp_date)
        except Exception as exc:
            print(f"[警告] TWSE 融資融券 {ymd} 抓取失敗：{exc}")

    # 2. TPEx 上櫃：帶日期的 margin/balance，失敗則 fallback 至欄位正確的 OpenAPI
    tpex_dates: list[str] = []
    for d in cand_dates:
        if len(tpex_dates) >= lookback_days:
            break
        if d.weekday() >= 5:
            continue
        ymd_slash = d.strftime("%Y/%m/%d")
        try:
            r = None
            for _att in range(3):
                try:
                    r = session.get(
                        f"https://www.tpex.org.tw/www/zh-tw/margin/balance?date={ymd_slash}&response=json",
                        timeout=40,
                    )
                    if r.ok:
                        break
                except Exception as _e:
                    if _att == 2:
                        raise _e
                    time.sleep(2 * (_att + 1))
            if not r or not r.ok:
                continue
            payload = r.json()
            tables = payload.get("tables") or []
            if not tables:
                continue
            t0 = tables[0]
            rows = t0.get("data") or []
            if not rows:
                continue
            resp_date = _roc_to_iso(str(t0.get("date") or payload.get("date") or d.isoformat()))
            if not resp_date or resp_date in tpex_dates:
                continue
            cnt = 0
            for row in rows:
                if not isinstance(row, list) or len(row) < 15:
                    continue
                code = str(row[0] or "").strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                m_prev = _parse_num(row[2])
                m_bal = _parse_num(row[6])
                s_prev = _parse_num(row[10])
                s_bal = _parse_num(row[14])
                out.setdefault(code, {})[resp_date] = {
                    "marginBal": int(round(m_bal)),
                    "marginNet": int(round(m_bal - m_prev)),
                    "shortBal": int(round(s_bal)),
                    "shortNet": int(round(s_bal - s_prev)),
                }
                cnt += 1
            if cnt > 0:
                tpex_dates.append(resp_date)
        except Exception as exc:
            print(f"[警告] TPEx 融資融券 {ymd_slash} 抓取失敗：{exc}")

    if not tpex_dates or (twse_dates and twse_dates[0] not in tpex_dates):
        try:
            r = None
            for _att in range(3):
                try:
                    r = session.get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance", timeout=40)
                    if r.ok:
                        break
                except Exception as _e:
                    if _att == 2:
                        raise _e
                    time.sleep(2 * (_att + 1))
            if r.ok:
                rows = r.json()
                for row in (rows if isinstance(rows, list) else []):
                    code = str(row.get("SecuritiesCompanyCode") or row.get("代號") or "").strip()
                    if not re.fullmatch(r"\d{4}", code):
                        continue
                    resp_date = _roc_to_iso(str(row.get("Date") or ""))
                    if not resp_date:
                        continue
                    m_prev = _parse_num(row.get("MarginPurchaseBalancePreviousDay") or row.get("PreviousDayBalanceOfMarginTrading") or row.get("前資餘額"))
                    m_bal = _parse_num(row.get("MarginPurchaseBalance") or row.get("BalanceOfMarginTrading") or row.get("資餘額"))
                    s_prev = _parse_num(row.get("ShortSaleBalancePreviousDay") or row.get("PreviousDayBalanceOfShortSelling") or row.get("前券餘額"))
                    s_bal = _parse_num(row.get("ShortSaleBalance") or row.get("BalanceOfShortSelling") or row.get("券餘額"))
                    out.setdefault(code, {})[resp_date] = {
                        "marginBal": int(round(m_bal)),
                        "marginNet": int(round(m_bal - m_prev)),
                        "shortBal": int(round(s_bal)),
                        "shortNet": int(round(s_bal - s_prev)),
                    }
                    if resp_date not in tpex_dates:
                        tpex_dates.append(resp_date)
        except Exception as exc:
            print(f"[警告] TPEx OpenAPI 融資融券抓取失敗：{exc}")

    if out:
        print(f"[資券] 已載入 {len(out)} 檔融資融券（TWSE: {twse_dates}、TPEx: {tpex_dates}）。")
    return out

def fetch_bulk_daytrade(session: requests.Session) -> dict[str, dict[str, dict[str, Any]]]:
    """以指定日期 RWD 介面抓取近 3 個交易日全市場現股當沖，精準對應 dailyBars[].date。"""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    today = datetime.now(TW_TZ).date()
    cand_dates = []
    cur = today
    while len(cand_dates) < 5:
        if cur.weekday() < 5:
            cand_dates.append(cur)
        cur -= timedelta(days=1)

    twse_dates = []
    for d in cand_dates:
        if len(twse_dates) >= 3:
            break
        ds = d.strftime("%Y%m%d")
        iso = d.strftime("%Y-%m-%d")
        try:
            r = session.get(
                f"https://www.twse.com.tw/rwd/zh/dayTrading/TWTB4U?date={ds}&selectType=All&response=json",
                timeout=20,
            )
            if not r.ok:
                continue
            j = r.json()
            if j.get("stat") != "OK":
                continue
            tables = j.get("tables") or []
            rows = (tables[1].get("data") if len(tables) > 1 else None) or []
            if not rows:
                continue
            twse_dates.append(iso)
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                code = str(row[0] or "").strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                shares = _parse_num(row[3])
                buy_amt = _parse_num(row[4])
                sell_amt = _parse_num(row[5])
                dt_lots = round(shares / 1000.0, 2)
                dt_amt = int(round((buy_amt + sell_amt) / 2.0)) if (buy_amt + sell_amt) > 0 else 0
                if dt_lots > 0 or dt_amt > 0:
                    out.setdefault(code, {})[iso] = {"dayTradeVol": dt_lots, "dayTradeAmt": dt_amt}
        except Exception as exc:
            print(f"[警告] TWSE 當沖 ({iso}) 抓取失敗：{exc}")

    tpex_dates = []
    for d in cand_dates:
        if len(tpex_dates) >= 3:
            break
        ds = d.strftime("%Y/%m/%d")
        iso = d.strftime("%Y-%m-%d")
        try:
            r = session.get(
                f"https://www.tpex.org.tw/www/zh-tw/intraday/stat?date={ds}&type=Daily&response=json",
                timeout=20,
            )
            if not r.ok:
                continue
            j = r.json()
            tables = j.get("tables") or []
            rows = (tables[1].get("data") if len(tables) > 1 else None) or []
            if not rows:
                continue
            tpex_dates.append(iso)
            for row in rows:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                code = str(row[0] or "").strip()
                if not re.fullmatch(r"\d{4}", code):
                    continue
                shares = _parse_num(row[3])
                buy_amt = _parse_num(row[4])
                sell_amt = _parse_num(row[5])
                dt_lots = round(shares / 1000.0, 2)
                dt_amt = int(round((buy_amt + sell_amt) / 2.0)) if (buy_amt + sell_amt) > 0 else 0
                if dt_lots > 0 or dt_amt > 0:
                    out.setdefault(code, {})[iso] = {"dayTradeVol": dt_lots, "dayTradeAmt": dt_amt}
        except Exception as exc:
            print(f"[警告] TPEx 當沖 ({iso}) 抓取失敗：{exc}")

    if out:
        print(f"[當沖] 已載入 {len(out)} 檔現股當沖（TWSE: {twse_dates}、TPEx: {tpex_dates}）。")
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
    qfii_map = fetch_bulk_qfii(session)
    ref_dates = sorted({v["date"] for v in bulk_quotes.values()})
    # 嘗試從現有 2330 或任意檔取得最近 20 個交易日
    sample_dates = []
    for spath in STOCKS_DIR.glob("*.json"):
        try:
            sd = json.loads(spath.read_text(encoding="utf-8")).get("dailyBars") or []
            if len(sd) >= 20:
                sample_dates = [b["date"] for b in sd[-20:]]
                break
        except Exception:
            pass
    for d in ref_dates:
        if d not in sample_dates:
            sample_dates.append(d)
    hist_inst_map = fetch_hist_institutional(session, sorted(sample_dates)[-20:])
    finmind_token = os.getenv("FINMIND_TOKEN", "").strip()
    finmind_budget = int(os.getenv("FINMIND_BUDGET", "180" if finmind_token else "80"))
    profile_budget = int(os.getenv("PROFILE_BUDGET", "80"))
    val_map = fetch_bulk_valuation(session)
    info_map = fetch_bulk_company_info(session)
    rev_map = fetch_bulk_revenues(session)
    news_map = fetch_bulk_news(session)
    tdcc_map, tdcc_date = fetch_tdcc_latest(session) if os.getenv("SYNC_TDCC", "").strip() == "1" else ({}, "")
    margin_map = fetch_bulk_margin(session)
    daytrade_map = fetch_bulk_daytrade(session)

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

        # 合併近 20 日三大法人、持股比例、集保、估值、5年財報營收、新聞
        bars = payload["dailyBars"]
        if bars:
            c_hist = hist_inst_map.get(code, {})
            for b in bars[-25:]:
                if b["date"] in c_hist:
                    b.update(c_hist[b["date"]])
            inst = inst_map.get(code)
            if inst:
                bars[-1].update(inst)
            qf = qfii_map.get(code)
            if qf and qf.get("issued", 0) > 0:
                issued_lots = qf["issued"] / 1000.0
                cur_fp = qf["foreignPct"]
                if bars[-1].get("trustPct") is None and len(bars) >= 2 and bars[-2].get("trustPct") is not None:
                    bars[-1]["trustPct"] = round(max(0.0, float(bars[-2]["trustPct"]) + (bars[-1].get("trust", 0) / issued_lots) * 100.0), 2)
                if bars[-1].get("dealerPct") is None and len(bars) >= 2 and bars[-2].get("dealerPct") is not None:
                    bars[-1]["dealerPct"] = round(max(0.0, float(bars[-2]["dealerPct"]) + (bars[-1].get("dealer", 0) / issued_lots) * 100.0), 2)
                cur_tp = float(bars[-1].get("trustPct") or 0.0)
                cur_dp = float(bars[-1].get("dealerPct") or 0.0)
                # 由最新日往前補齊近 60 日尚未有值的三大法人持股比例（不覆蓋已回補的歷史真實基準）
                for idx_b, b in enumerate(reversed(bars[-60:])):
                    if idx_b == 0 or b.get("foreignPct") is None:
                        b["foreignPct"] = round(max(0.0, cur_fp), 2)
                    else:
                        cur_fp = float(b["foreignPct"])
                    if b.get("trustPct") is None:
                        b["trustPct"] = round(max(0.0, cur_tp), 2)
                    else:
                        cur_tp = float(b["trustPct"])
                    if b.get("dealerPct") is None:
                        b["dealerPct"] = round(max(0.0, cur_dp), 2)
                    else:
                        cur_dp = float(b["dealerPct"])
                    if issued_lots > 0:
                        cur_fp -= (b.get("foreign", 0) / issued_lots) * 100.0
                        cur_tp -= (b.get("trust", 0) / issued_lots) * 100.0
                        cur_dp -= (b.get("dealer", 0) / issued_lots) * 100.0
            mg_by_date = margin_map.get(code)
            if mg_by_date:
                for b in reversed(bars[-10:]):
                    bdate = b.get("date")
                    if bdate in mg_by_date:
                        b.update(mg_by_date[bdate])
            dt_by_date = daytrade_map.get(code)
            if isinstance(dt_by_date, dict):
                for b in reversed(bars[-10:]):
                    bdate = b.get("date")
                    dt_info = dt_by_date.get(bdate)
                    if not isinstance(dt_info, dict):
                        continue
                    dt_vol = float(dt_info.get("dayTradeVol") or 0)
                    dt_amt = int(dt_info.get("dayTradeAmt") or 0)
                    tot_vol = float(b.get("volume") or 0)
                    if dt_amt <= 0 and dt_vol > 0 and float(b.get("close") or 0) > 0:
                        dt_amt = int(round(dt_vol * float(b["close"]) * 1000.0))
                    b["dayTradeVol"] = round(dt_vol, 2)
                    b["dayTradeAmt"] = dt_amt
                    b["dayTradeRatio"] = round(min(100.0, (dt_vol / tot_vol) * 100.0), 2) if tot_vol > 0 else 0.0
            tdcc = tdcc_map.get(code)
            if tdcc:
                tdcc_bins = tdcc["bins"] if isinstance(tdcc, dict) else tdcc
                tdcc_cnts = tdcc.get("cnts") if isinstance(tdcc, dict) else None
                bars[-1]["tdcc"] = tdcc_bins
                if tdcc_cnts:
                    bars[-1]["tdccCnt"] = tdcc_cnts
                wk_date = tdcc_date or str(bars[-1].get("date") or "")
                if wk_date:
                    hist = payload.get("tdccHistory")
                    if not isinstance(hist, list):
                        hist = []
                    by_d: dict[str, dict[str, Any]] = {}
                    for h in hist:
                        if isinstance(h, dict) and h.get("date") and isinstance(h.get("bins"), list):
                            by_d[str(h["date"])] = h
                    entry: dict[str, Any] = {"date": wk_date, "bins": tdcc_bins}
                    if tdcc_cnts:
                        entry["cnts"] = tdcc_cnts
                    by_d[wk_date] = entry
                    payload["tdccHistory"] = [by_d[d] for d in sorted(by_d.keys())[-52:]]

        _is_etf = (not re.fullmatch(r"\d{4}", code)) or code.startswith("00")
        _needs_5y = (not _is_etf) and (not payload.get("finmind5yChecked")) and (
            len(payload.get("revenues") or []) < 48
            or len(payload.get("quarters") or []) < 16
            or not any(q.get("gm") is not None for q in (payload.get("quarters") or []))
        )
        if finmind_budget > 0 and _needs_5y:
            fm_revs, fm_qtrs = fetch_finmind_5y(session, code, finmind_token)
            if fm_revs:
                payload["revenues"] = fm_revs
            if fm_qtrs:
                payload["quarters"] = fm_qtrs
                payload["eps"] = round(sum(x["eps"] for x in fm_qtrs[:4]), 2)
                if fm_qtrs[0].get("gm") is not None:
                    payload["gm"] = fm_qtrs[0]["gm"]
                if fm_qtrs[0].get("om") is not None:
                    payload["om"] = fm_qtrs[0]["om"]
                if fm_qtrs[0].get("roe") is not None:
                    payload["roe"] = fm_qtrs[0]["roe"]
            # Mark checked once queried so newly-listed stocks / banks / REITs without 16q or gm never loop forever
            payload["finmind5yChecked"] = True
            finmind_budget -= 1

        cinfo = info_map.get(code)
        if cinfo:
            if cinfo.get("capital") and cinfo["capital"] != "-":
                payload["capital"] = cinfo["capital"]
            if cinfo.get("intro"):
                payload["intro"] = cinfo["intro"]

        val = val_map.get(code)
        if val:
            payload["pe"] = val["pe"]
            payload["pb"] = val["pb"]
            payload["dy"] = val["dy"]

        if code in rev_map:
            old_revs = {r["m"]: r for r in (payload.get("revenues") or [])}
            for nr in rev_map[code]:
                old_revs[nr["m"]] = nr
            payload["revenues"] = sorted(old_revs.values(), key=lambda x: x["m"], reverse=True)[:60]

        if code in news_map:
            merged_news = {}
            for item in (payload.get("news") or []) + news_map[code]:
                key = f"{item.get('time','')}|{item.get('title','')}"
                merged_news[key] = item
            payload["news"] = sorted(merged_news.values(), key=lambda x: str(x.get("time", "")), reverse=True)[:20]

        # 補齊公司主營業務簡介與 Google 財經新聞（自選重點股優先，每輪最多補 profile_budget 檔）
        cur_biz = str(payload.get("business") or "")
        ascii_ratio = (sum(1 for ch in cur_biz if ord(ch) < 128) / max(1, len(cur_biz))) if cur_biz else 1.0
        need_biz = (not cur_biz) or (ascii_ratio > 0.55) or ("日語" in cur_biz) or ("室町" in cur_biz) or ("維基" in cur_biz)
        if need_biz and cur_biz:
            payload["business"] = ""
        need_gnews = len(payload.get("news") or []) < 3
        if profile_budget > 0 and (code in intraday_codes or need_biz or need_gnews):
            did_net = False
            if need_biz:
                biz = fetch_company_business(session, meta["name"], meta["yf_symbol"])
                if biz:
                    payload["business"] = biz
                did_net = True
            if need_gnews or code in intraday_codes:
                gnews = fetch_google_news_rss(session, code, meta["name"], limit=6)
                if gnews:
                    merged_news = {}
                    for item in (payload.get("news") or []) + gnews:
                        key = f"{str(item.get('time',''))[:10]}|{item.get('title','')[:30]}"
                        merged_news[key] = item
                    payload["news"] = sorted(merged_news.values(), key=lambda x: str(x.get("time", "")), reverse=True)[:20]
                did_net = True
            if did_net:
                profile_budget -= 1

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

    # 同步大盤總覽（加權指數、櫃買指數、總成交額、三大法人淨額）至 docs/data/market.json
    try:
        twii_bars = fetch_stock_full_history("^TWII")
        twse_to_yi, twse_prev_to_yi = 0.0, 0.0
        taiex_close = twii_bars[-1]["close"] if twii_bars else 0.0
        taiex_diff = round(twii_bars[-1]["close"] - twii_bars[-2]["close"], 2) if len(twii_bars) >= 2 else 0.0
        try:
            r_fmt = session.get("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json", timeout=20)
            fmt_rows = r_fmt.json().get("data", []) if r_fmt.ok else []
            if len(fmt_rows) >= 1:
                twse_to_yi = round(to_float(fmt_rows[-1][2]) / 1e8, 2)
                taiex_close = round(to_float(fmt_rows[-1][4]), 2) or taiex_close
                taiex_diff = round(to_float(fmt_rows[-1][5]), 2)
                # 若 Yahoo ^TWII 落後證交所最新交易日，自動將 FMTQIK 最新收盤補入 twii_bars
                _roc = str(fmt_rows[-1][0] or "").strip().split("/")
                if len(_roc) == 3 and taiex_close > 0:
                    _fmt_dt = f"{int(_roc[0]) + 1911:04d}-{int(_roc[1]):02d}-{int(_roc[2]):02d}"
                    if not twii_bars or str(twii_bars[-1].get("date") or "") < _fmt_dt:
                        _prev_c = round(taiex_close - taiex_diff, 2) if taiex_diff else taiex_close
                        twii_bars.append({
                            "date": _fmt_dt,
                            "open": _prev_c,
                            "high": max(_prev_c, taiex_close),
                            "low": min(_prev_c, taiex_close),
                            "close": taiex_close,
                            "rawOpen": _prev_c,
                            "rawHigh": max(_prev_c, taiex_close),
                            "rawLow": min(_prev_c, taiex_close),
                            "rawClose": taiex_close,
                            "volume": int(round(twse_to_yi)),
                        })
            if len(fmt_rows) >= 2:
                twse_prev_to_yi = round(to_float(fmt_rows[-2][2]) / 1e8, 2)
        except Exception:
            pass
        taiex_prev = taiex_close - taiex_diff
        taiex_pct = round((taiex_diff / taiex_prev * 100.0), 2) if taiex_prev else 0.0

        tpex_bars, tpex_to_yi, tpex_prev_to_yi = [], 0.0, 0.0
        tpex_close, tpex_diff, tpex_pct = 0.0, 0.0, 0.0
        try:
            start_dt = (datetime.now(TW_TZ) - timedelta(days=730)).strftime("%Y-%m-%d")
            r_tpex = session.get(
                f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=TPEx&start_date={start_dt}",
                timeout=20,
            )
            t_rows = r_tpex.json().get("data", []) if r_tpex.ok else []
            for r in t_rows:
                tpex_bars.append({
                    "date": r["date"],
                    "open": round(float(r["open"]), 2),
                    "high": round(float(r["max"]), 2),
                    "low": round(float(r["min"]), 2),
                    "close": round(float(r["close"]), 2),
                    "volume": int(r.get("Trading_Volume") or 0),
                })
            if tpex_bars:
                tpex_close = tpex_bars[-1]["close"]
                tpex_prev = tpex_bars[-2]["close"] if len(tpex_bars) >= 2 else tpex_close
                tpex_diff = round(tpex_close - tpex_prev, 2)
                tpex_pct = round((tpex_diff / tpex_prev * 100.0), 2) if tpex_prev else 0.0
                tpex_to_yi = round(float(t_rows[-1].get("Trading_money") or 0) / 1e8, 2)
                tpex_prev_to_yi = round(float(t_rows[-2].get("Trading_money") or 0) / 1e8, 2) if len(t_rows) >= 2 else tpex_to_yi
        except Exception:
            pass

        inst_net_yi, foreign_net_yi, trust_net_yi, dealer_net_yi = 0.0, 0.0, 0.0, 0.0
        try:
            r_bfi = session.get("https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json", timeout=20)
            for row in (r_bfi.json().get("data", []) if r_bfi.ok else []):
                nm = str(row[0])
                net = to_float(row[3]) / 1e8
                if "合計" in nm:
                    inst_net_yi = round(net, 2)
                elif "外資及陸資" in nm or "外資自營商" in nm:
                    foreign_net_yi = round(foreign_net_yi + net, 2)
                elif "投信" in nm:
                    trust_net_yi = round(trust_net_yi + net, 2)
                elif "自營商" in nm:
                    dealer_net_yi = round(dealer_net_yi + net, 2)
        except Exception:
            pass

        inst_history = []
        try:
            ih_start = (datetime.now(TW_TZ) - timedelta(days=75)).strftime("%Y-%m-%d")
            r_ih = session.get(
                f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockTotalInstitutionalInvestors&start_date={ih_start}",
                timeout=20,
            )
            by_d = {}
            for rr in (r_ih.json().get("data", []) if r_ih.ok else []):
                dd = rr["date"]
                nm = rr["name"]
                net = (float(rr.get("buy") or 0) - float(rr.get("sell") or 0)) / 1e8
                by_d.setdefault(dd, {"date": dd, "total_yi": 0.0, "foreign_yi": 0.0})
                if nm == "total":
                    by_d[dd]["total_yi"] = round(net, 2)
                elif nm in ("Foreign_Investor", "Foreign_Dealer_Self"):
                    by_d[dd]["foreign_yi"] = round(by_d[dd]["foreign_yi"] + net, 2)
            inst_history = [by_d[d] for d in sorted(by_d.keys())][-45:]
        except Exception:
            pass

        # 從已建庫全市場個股計算近 45 日真實每日上漲家數佔比（市場情緒）
        sentiment_history = []
        try:
            day_up, day_tot = {}, {}
            for sf in STOCKS_DIR.glob("*.json"):
                try:
                    sd = json.loads(sf.read_text(encoding="utf-8"))
                    bs = sd.get("dailyBars") or []
                    if len(bs) < 2:
                        continue
                    tail = bs[-46:]
                    for ii in range(1, len(tail)):
                        dt_s = tail[ii].get("date")
                        p0, p1 = tail[ii - 1].get("close"), tail[ii].get("close")
                        if not dt_s or not p0:
                            continue
                        day_tot[dt_s] = day_tot.get(dt_s, 0) + 1
                        if p1 > p0:
                            day_up[dt_s] = day_up.get(dt_s, 0) + 1
                except Exception:
                    continue
            for dd in sorted(day_tot.keys())[-45:]:
                if day_tot[dd] >= 50:
                    sentiment_history.append({
                        "date": dd,
                        "up_pct": round(day_up.get(dd, 0) / day_tot[dd] * 100.0, 1),
                    })
        except Exception:
            pass

        total_to = round(twse_to_yi + tpex_to_yi, 2)
        prev_total_to = round(twse_prev_to_yi + tpex_prev_to_yi, 2)
        market_payload = {
            "updated_at": datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S"),
            "date": (lambda _now, _cands: max([d for d in _cands if d and (d < _now.strftime("%Y-%m-%d") or (_now.hour * 60 + _now.minute) >= 815)] or _cands or [""]))(datetime.now(TW_TZ), [twii_bars[-1]["date"] if twii_bars else "", tpex_bars[-1]["date"] if tpex_bars else "", sentiment_history[-1]["date"] if sentiment_history else ""]),
            "taiex": {"name": "加權指數", "close": taiex_close, "diff": taiex_diff, "pct": taiex_pct, "turnover_yi": twse_to_yi, "bars": twii_bars[-500:]},
            "tpex": {"name": "櫃買指數", "close": tpex_close, "diff": tpex_diff, "pct": tpex_pct, "turnover_yi": tpex_to_yi, "bars": tpex_bars[-500:]},
            "total_turnover_yi": total_to,
            "turnover_diff_yi": round(total_to - prev_total_to, 2),
            "inst_net_yi": inst_net_yi,
            "foreign_net_yi": foreign_net_yi,
            "trust_net_yi": trust_net_yi,
            "dealer_net_yi": dealer_net_yi,
            "inst_history": inst_history,
            "sentiment_history": sentiment_history,
        }
        (DATA_DIR / "market.json").write_text(json.dumps(market_payload, ensure_ascii=False), encoding="utf-8")
        print(f"[大盤市場概況] 加權 {taiex_close} ({taiex_pct:+.2f}%) | 櫃買 {tpex_close} ({tpex_pct:+.2f}%) | 總成交額 {total_to}億 | 三大法人 {inst_net_yi:+.2f}億")
    except Exception as exc:
        print(f"[警告] 大盤市場概況抓取失敗：{exc}")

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
