#!/usr/bin/env python3
"""
使用永豐金證券官方 Shioaji Python SDK 抓取真實逐筆成交 (Ticks)，
計算精確的：
  1. 內外盤張數（outer / inner / net）
  2. 四階單筆金額分類：特大單(>=300萬)、大單(100-300萬)、中單(30-100萬)、小單(<30萬)
  3. 1 分 K 分時曲線（[[HH:MM, close, vol], ...]）

輸出：docs/data/orderflow.json
機敏資訊：僅從環境變數 SHIOAJI_API_KEY / SHIOAJI_SECRET_KEY 讀取，絕不寫死在程式碼中。
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_CODES = [
    "5410", "3006", "8112", "2330", "2317", "2454", "2308",
    "2316", "2368", "6274", "3026", "3653", "3017", "2382",
    "3231", "2881", "2882", "2603", "2609", "0050", "0056",
    "00878", "00919", "00929", "006208",
]

XL_THRESHOLD = 3_000_000  # 特大單 >= 300 萬 TWD
L_THRESHOLD = 1_000_000   # 大單 100-300 萬 TWD
M_THRESHOLD = 300_000     # 中單 30-100 萬 TWD


def last_weekday_tw() -> str:
    tw = datetime.now(timezone(timedelta(hours=8)))
    if tw.weekday() == 5:      # Sat
        tw -= timedelta(days=1)
    elif tw.weekday() == 6:    # Sun
        tw -= timedelta(days=2)
    elif tw.hour * 60 + tw.minute < 540:  # Before 09:00 TST
        tw -= timedelta(days=3 if tw.weekday() == 0 else 1)
    return tw.strftime("%Y-%m-%d")


def collect_target_codes(data_dir: Path, max_stocks: int) -> list[str]:
    codes = list(DEFAULT_CODES)
    idx_path = data_dir / "index.json"
    if idx_path.exists():
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
            stocks = idx.get("stocks", idx) if isinstance(idx, dict) else idx
            # 依近期波動幅度補充熱門焦點股
            ranked = sorted(
                [s for s in stocks if s.get("code") and s.get("market") in ("市", "櫃", "ETF")],
                key=lambda s: abs(float(s.get("change_pct") or 0)),
                reverse=True,
            )
            for s in ranked:
                c = str(s["code"]).strip()
                if c not in codes:
                    codes.append(c)
                if len(codes) >= max_stocks:
                    break
        except Exception as e:
            print(f"[警告] 讀取 index.json 失敗：{e}")
    return codes[:max_stocks]


def resolve_contract(api, code: str):
    try:
        c = api.Contracts.Stocks.TSE[code]
        if c:
            return c
    except Exception:
        pass
    try:
        c = api.Contracts.Stocks.OTC[code]
        if c:
            return c
    except Exception:
        pass
    try:
        return api.Contracts.Stocks[code]
    except Exception:
        return None


def classify_ticks(ticks) -> dict | None:
    if not ticks or not getattr(ticks, "ts", None) or len(ticks.ts) == 0:
        return None
    outer = inner = 0
    xl_b = xl_s = l_b = l_s = m_b = m_s = s_b = s_s = 0
    minute_map: dict[str, list] = {}

    closes = ticks.close
    vols = ticks.volume
    ttypes = ticks.tick_type
    timestamps = ticks.ts

    for i in range(len(timestamps)):
        price = float(closes[i] or 0)
        vol = int(vols[i] or 0)
        if price <= 0 or vol <= 0:
            continue
        tt = int(ttypes[i] or 0)  # 1=外盤(買), 2=內盤(賣), 0=盤中無法判定
        amt = price * vol * 1000.0

        if tt == 1:
            outer += vol
            if amt >= XL_THRESHOLD:
                xl_b += vol
            elif amt >= L_THRESHOLD:
                l_b += vol
            elif amt >= M_THRESHOLD:
                m_b += vol
            else:
                s_b += vol
        elif tt == 2:
            inner += vol
            if amt >= XL_THRESHOLD:
                xl_s += vol
            elif amt >= L_THRESHOLD:
                l_s += vol
            elif amt >= M_THRESHOLD:
                m_s += vol
            else:
                s_s += vol

        # Shioaji ts 為奈秒 UTC epoch（部分版本為已偏移台灣時間，統一取 HH:MM）
        sec = int(timestamps[i]) // 1_000_000_000
        hhmm = datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%H:%M")
        if "09:00" <= hhmm <= "13:35":
            prev = minute_map.get(hhmm)
            if prev is None:
                minute_map[hhmm] = [price, vol]
            else:
                prev[0] = price
                prev[1] += vol

    if outer + inner == 0:
        return None

    return {
        "outer": outer,
        "inner": inner,
        "xlBuy": xl_b,
        "xlSell": xl_s,
        "lBuy": l_b,
        "lSell": l_s,
        "mBuy": m_b,
        "mSell": m_s,
        "sBuy": s_b,
        "sSell": s_s,
        "ticks": len(timestamps),
        "candles": [[t, round(v[0], 2), v[1]] for t, v in sorted(minute_map.items())],
    }


def main():
    api_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    secret_key = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
    if not api_key or not secret_key:
        print("[錯誤] 未設定 SHIOAJI_API_KEY 或 SHIOAJI_SECRET_KEY 環境變數。")
        sys.exit(1)

    import shioaji as sj

    data_dir = Path("docs/data")
    data_dir.mkdir(parents=True, exist_ok=True)
    max_stocks = int(os.environ.get("SHIOAJI_MAX_STOCKS", "40"))
    trade_date = os.environ.get("SHIOAJI_DATE", "").strip() or last_weekday_tw()
    codes = collect_target_codes(data_dir, max_stocks)

    print(f"[Shioaji] 準備登入並抓取 {trade_date} 共 {len(codes)} 檔真實逐筆 Ticks...")
    api = sj.Shioaji(simulation=True)
    try:
        api.login(api_key=api_key, secret_key=secret_key, fetch_contract=True)
        print("[Shioaji] 登入成功，開始抓取...")

        stocks_out: dict[str, dict] = {}
        ok = 0
        for code in codes:
            contract = resolve_contract(api, code)
            if not contract:
                print(f"  - {code}: 找不到合約，略過")
                continue
            try:
                ticks = api.ticks(contract=contract, date=trade_date)
                res = classify_ticks(ticks)
                if res:
                    stocks_out[code] = res
                    ok += 1
                    print(f"  + {code}: {res['ticks']} ticks | 外{res['outer']} / 內{res['inner']} | {len(res['candles'])}m")
                else:
                    print(f"  - {code}: 無當日成交資料")
            except Exception as e:
                print(f"  ! {code}: 抓取錯誤 ({e})")
            time.sleep(0.15)

        tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        payload = {
            "source": "sinopac_shioaji",
            "date": trade_date,
            "updated_at": tw_now,
            "count": ok,
            "stocks": stocks_out,
        }
        out_path = data_dir / "orderflow.json"
        out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"[Shioaji] 已寫入 {out_path}（{ok} 檔，{out_path.stat().st_size:,} bytes）")
    finally:
        try:
            api.logout()
            print("[Shioaji] 已登出。")
        except Exception:
            pass


if __name__ == "__main__":
    main()
