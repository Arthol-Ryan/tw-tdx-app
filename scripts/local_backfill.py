#!/usr/bin/env python3
"""本機補數腳本（在自己電腦執行，避開雲端機房 IP 封鎖）。

功能：
1. 從富邦 DJ 籌碼頁（fubon-ebrokerdj.fbs.com.tw）抓取每檔股票最新「外資 / 投信 / 自營商」
   推算持股張數與佔股本比例（%）。
2. 利用 JSON 內已有的近 20 日每日三大法人買賣超張數，反推近 20 日的投信% / 自營% 折線。
3. 直接回寫到 docs/data/stocks/<股號>.json，跑完後 git push 即可在手機網頁看到。

使用方式：
  python scripts/local_backfill.py                 # 補齊全市場（每檔間隔 0.6 秒）
  python scripts/local_backfill.py --codes 3006,5410  # 只先測試指定股號
  python scripts/local_backfill.py --limit 100     # 一次最多更新 100 檔
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
STOCKS_DIR = ROOT_DIR / "docs" / "data" / "stocks"
FUBON_URL = "https://fubon-ebrokerdj.fbs.com.tw/z/zc/zcj/zcj_{code}.djhtm"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}


def parse_num(text: str) -> float | None:
    cleaned = text.replace(",", "").replace("%", "").strip()
    if not cleaned or cleaned in ("-", "N/A", "--"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_fubon_dj(html: str) -> dict[str, Any]:
    """從富邦 DJ zcj 頁面擷取外資／投信／自營商持股張數與佔股本比例（%）。"""
    result: dict[str, Any] = {}
    patterns = {
        "foreign": r"外資持股\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+)\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+|N/A)\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+)%",
        "trust": r"投信持股\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+)\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+|N/A)\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+)%",
        "dealer": r"自營商持股\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+)\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+|N/A)\s*</[^>]+>\s*<[^>]+>\s*([0-9,.-]+)%",
    }
    for key, pat in patterns.items():
        m = re.search(pat, html, flags=re.S | re.I)
        if not m:
            continue
        lots = parse_num(m.group(1))
        pct = parse_num(m.group(3))
        if pct is not None:
            result[f"{key}Pct"] = round(pct, 2)
        if lots is not None and pct is not None and pct > 0:
            result.setdefault("issuedLotsEst", lots / (pct / 100.0))
    return result


def fetch_fubon_holding(session: requests.Session, code: str) -> dict[str, Any]:
    url = FUBON_URL.format(code=code)
    r = session.get(url, headers=HEADERS, timeout=15)
    r.raise_for_status()
    r.encoding = "big5"
    return parse_fubon_holding_safe(r.text)


def parse_fubon_holding_safe(html: str) -> dict[str, Any]:
    out = parse_fubon_dj(html)
    if out:
        return out
    # 寬鬆備援：先去除 HTML 標籤再比對純文字表格列
    plain = re.sub(r"<[^>]+>", " ", html)
    plain = re.sub(r"\s+", " ", plain)
    for label, key in (("外資持股", "foreign"), ("投信持股", "trust"), ("自營商持股", "dealer")):
        m = re.search(rf"{label}\s+([0-9,]+)\s+(?:[-+0-9,]+|N/A)\s+([0-9.]+)%", plain)
        if m:
            lots = parse_num(m.group(1))
            pct = parse_num(m.group(2))
            if pct is not None:
                out[f"{key}Pct"] = round(pct, 2)
            if lots is not None and pct is not None and pct > 0:
                out.setdefault("issuedLotsEst", lots / (pct / 100.0))
    return out


def backfill_one(session: requests.Session, stock_path: Path) -> bool:
    data = json.loads(stock_path.read_text(encoding="utf-8"))
    code = data.get("code") or stock_path.stem
    bars = data.get("dailyBars") or []
    if not bars:
        return False

    info = fetch_fubon_holding(session, code)
    if not info:
        return False

    issued_lots = info.get("issuedLotsEst") or 0.0
    cur_fp = info.get("foreignPct")
    cur_tp = info.get("trustPct")
    cur_dp = info.get("dealerPct")

    # 從最新一日往回推算近 20 日持股比例折線
    for b in reversed(bars[-20:]):
        if cur_fp is not None and b.get("foreignPct") is None:
            b["foreignPct"] = round(max(0.0, cur_fp), 2)
        if cur_tp is not None:
            b["trustPct"] = round(max(0.0, cur_tp), 2)
        if cur_dp is not None:
            b["dealerPct"] = round(max(0.0, cur_dp), 2)
        if issued_lots > 0:
            if cur_fp is not None:
                cur_fp -= (b.get("foreign") or 0) / issued_lots * 100.0
            if cur_tp is not None:
                cur_tp -= (b.get("trust") or 0) / issued_lots * 100.0
            if cur_dp is not None:
                cur_dp -= (b.get("dealer") or 0) / issued_lots * 100.0

    stock_path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="本機補齊投信／自營商推算持股比例")
    ap.add_argument("--codes", default="", help="指定股號（逗號分隔），留空則處理全部")
    ap.add_argument("--limit", type=int, default=0, help="最多更新幾檔（0 表示不限）")
    ap.add_argument("--delay", type=float, default=0.6, help="每檔間隔秒數，預設 0.6")
    args = ap.parse_args()

    if args.codes.strip():
        targets = [STOCKS_DIR / f"{c.strip()}.json" for c in args.codes.split(",") if c.strip()]
        targets = [p for p in targets if p.exists()]
    else:
        targets = sorted(STOCKS_DIR.glob("*.json"))

    if args.limit > 0:
        targets = targets[: args.limit]

    print(f"準備更新 {len(targets)} 檔券商推算持股比例...")
    ok = 0
    fail = 0
    session = requests.Session()
    for idx, p in enumerate(targets, 1):
        try:
            if backfill_one(session, p):
                ok += 1
            else:
                fail += 1
        except Exception as exc:
            fail += 1
            print(f"[{idx}/{len(targets)}] {p.stem} 失敗：{exc}")
        if idx % 50 == 0 or idx == len(targets):
            print(f"進度：{idx}/{len(targets)}（成功 {ok} / 略過或失敗 {fail}）")
        time.sleep(max(0.1, args.delay))

    print("\n完成！接著執行以下指令把最新籌碼數據推回 GitHub：")
    print("  git add docs/data/stocks")
    print('  git commit -m "Backfill inst holding % from local"')
    print("  git push")


if __name__ == "__main__":
    main()
