#!/usr/bin/env python3
"""
使用永豐金證券官方 Shioaji Python SDK 抓取真實逐筆成交 (Ticks)：
  1. 計算精確內外盤張數（outer / inner）、四階單筆金額分類、1 分 K 分時曲線
  2. 將每日真實 l2Ratio = (outer - inner) / (outer + inner) 寫入 docs/data/stocks/<code>.json
     （直接驅動 K 線副圖『天眼指標』TIANYAN 滿 60 日真實曲線）
  3. 同步最新交易日明細至 docs/data/orderflow.json（分時圖右側『內外盤』永豐逐筆面板）
  4. 內建 api.usage() 流量實測統計

環境變數：
  SHIOAJI_API_KEY / SHIOAJI_SECRET_KEY : 必填（來自 GitHub Secrets）
  SHIOAJI_CODES       : 可選，逗號分隔代號清單（例：2472,8261,2603）
  SHIOAJI_DAYS        : 可選，回補最近幾個交易日（預設 1，滿 60 日請設 60）
  SHIOAJI_DATE        : 可選，指定單一交易日 YYYY-MM-DD（僅 SHIOAJI_DAYS=1 時生效）
  SHIOAJI_MAX_STOCKS  : 可選，未指定 SHIOAJI_CODES 時最多抓幾檔（預設 40）
  SHIOAJI_FORCE       : 可選，設為 1 強制重抓已有 l2Ratio 的日期
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_CODES = [
    "2472", "8261", "2603", "2610", "8028", "2316", "5410", "3006", "8112",
    "2330", "2317", "2454", "2308", "2368", "6274", "3026", "3653", "3017",
    "2382", "3231", "2881", "2882", "2609", "0050", "0056", "00878", "00919",
    "00929", "006208",
]

XL_THRESHOLD = 3_000_000  # 特大單 >= 300 萬 TWD
L_THRESHOLD = 1_000_000   # 大單 100-300 萬 TWD
M_THRESHOLD = 300_000     # 中單 30-100 萬 TWD


def last_weekday_tw() -> str:
    tw = datetime.now(timezone(timedelta(hours=8)))
    if tw.weekday() == 5:
        tw -= timedelta(days=1)
    elif tw.weekday() == 6:
        tw -= timedelta(days=2)
    elif tw.hour * 60 + tw.minute < 540:
        tw -= timedelta(days=3 if tw.weekday() == 0 else 1)
    return tw.strftime("%Y-%m-%d")


def collect_target_codes(data_dir: Path, max_stocks: int) -> list[str]:
    env_codes = os.environ.get("SHIOAJI_CODES", "").strip()
    if env_codes:
        seen, out = set(), []
        for raw in env_codes.replace(" ", ",").split(","):
            c = raw.strip()
            if c and c not in seen:
                seen.add(c)
                out.append(c)
        return out

    codes = list(DEFAULT_CODES)
    idx_path = data_dir / "index.json"
    if idx_path.exists():
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
            stocks = idx.get("stocks", idx) if isinstance(idx, dict) else idx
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
    for getter in (
        lambda: api.Contracts.Stocks.TSE[code],
        lambda: api.Contracts.Stocks.OTC[code],
        lambda: api.Contracts.Stocks[code],
    ):
        try:
            c = getter()
            if c:
                return c
        except Exception:
            pass
    return None


def get_usage_mb(api):
    try:
        u = api.usage()
        used = float(getattr(u, "bytes", 0)) / (1024 * 1024)
        limit = float(getattr(u, "limit_bytes", 0)) / (1024 * 1024)
        rem = float(getattr(u, "remaining_bytes", 0)) / (1024 * 1024)
        return used, limit, rem
    except Exception:
        return None


def classify_ticks(ticks, include_candles: bool = True) -> dict | None:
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
        tt = int(ttypes[i] or 0)  # 1=外盤(買), 2=內盤(賣)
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

        if include_candles:
            sec = int(timestamps[i]) // 1_000_000_000
            hhmm = datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%H:%M")
            if "09:00" <= hhmm <= "13:35":
                prev = minute_map.get(hhmm)
                if prev is None:
                    minute_map[hhmm] = [price, vol]
                else:
                    prev[0] = price
                    prev[1] += vol

    total_oi = outer + inner
    if total_oi == 0:
        return None

    res = {
        "outer": outer,
        "inner": inner,
        "l2Ratio": round((outer - inner) / total_oi, 6),
        "xlBuy": xl_b,
        "xlSell": xl_s,
        "lBuy": l_b,
        "lSell": l_s,
        "mBuy": m_b,
        "mSell": m_s,
        "sBuy": s_b,
        "sSell": s_s,
        "ticks": len(timestamps),
    }
    if include_candles:
        res["candles"] = [[t, round(v[0], 2), v[1]] for t, v in sorted(minute_map.items())]
    return res


def get_stock_bars(stock_path: Path):
    if not stock_path.exists():
        return None, None
    data = json.loads(stock_path.read_text(encoding="utf-8"))
    bars = data.get("dailyBars") if isinstance(data, dict) else None
    if not isinstance(bars, list):
        return None, None
    return data, bars


def main():
    api_key = os.environ.get("SHIOAJI_API_KEY", "").strip()
    secret_key = os.environ.get("SHIOAJI_SECRET_KEY", "").strip()
    if not api_key or not secret_key:
        print("[錯誤] 未設定 SHIOAJI_API_KEY 或 SHIOAJI_SECRET_KEY 環境變數。")
        sys.exit(1)

    import shioaji as sj

    data_dir = Path("docs/data")
    stocks_dir = data_dir / "stocks"
    data_dir.mkdir(parents=True, exist_ok=True)

    days = max(1, int(os.environ.get("SHIOAJI_DAYS", "1") or "1"))
    max_stocks = int(os.environ.get("SHIOAJI_MAX_STOCKS", "40") or "40")
    force = os.environ.get("SHIOAJI_FORCE", "").strip() == "1"
    explicit_date = os.environ.get("SHIOAJI_DATE", "").strip()
    is_subset_override = bool(os.environ.get("SHIOAJI_CODES", "").strip())
    codes = collect_target_codes(data_dir, max_stocks)

    print(f"[Shioaji] 準備登入 | 檔數: {len(codes)} | 回補天數: {days} | 代號: {','.join(codes[:15])}{'...' if len(codes)>15 else ''}")
    t_start = time.time()
    api = sj.Shioaji(simulation=True)
    try:
        api.login(api_key=api_key, secret_key=secret_key)
        u_before = get_usage_mb(api)
        if u_before:
            print(f"[用量-開始] 已用 {u_before[0]:.2f} MB / 上限 {u_before[1]:.0f} MB / 剩餘 {u_before[2]:.2f} MB")

        of_path = data_dir / "orderflow.json"
        existing_of = {}
        if is_subset_override and of_path.exists():
            try:
                old_payload = json.loads(of_path.read_text(encoding="utf-8"))
                existing_of = dict(old_payload.get("stocks") or {})
            except Exception:
                existing_of = {}

        latest_date_seen = explicit_date or last_weekday_tw()
        stocks_of_out = dict(existing_of)
        fetched_stock_days = 0
        updated_files = 0
        total_ticks_fetched = 0

        for code in codes:
            contract = resolve_contract(api, code)
            if not contract:
                print(f"  - {code}: 找不到合約，略過")
                continue

            sp = stocks_dir / f"{code}.json"
            stock_data, bars = get_stock_bars(sp)
            bar_by_date = {}
            target_dates = []
            if bars:
                for b in bars:
                    dt = b.get("date")
                    if dt:
                        bar_by_date[dt] = b
                if days == 1 and explicit_date:
                    target_dates = [explicit_date]
                else:
                    target_dates = [b["date"] for b in bars[-days:] if b.get("date")]
            else:
                target_dates = [explicit_date or last_weekday_tw()]

            if not target_dates:
                print(f"  - {code}: 無交易日可抓取")
                continue

            stock_modified = False
            stock_ok = 0
            stock_skip = 0
            latest_dt_for_code = target_dates[-1]
            if latest_dt_for_code > latest_date_seen:
                latest_date_seen = latest_dt_for_code

            for dt in target_dates:
                b = bar_by_date.get(dt)
                is_latest_dt = (dt == latest_dt_for_code)
                has_l2 = (b is not None and isinstance(b.get("l2Ratio"), (int, float)))
                if has_l2 and not force and not is_latest_dt:
                    stock_skip += 1
                    continue

                try:
                    ticks = api.ticks(contract=contract, date=dt)
                    res = classify_ticks(ticks, include_candles=is_latest_dt)
                    if res:
                        fetched_stock_days += 1
                        stock_ok += 1
                        total_ticks_fetched += res["ticks"]
                        if b is not None:
                            b["l2Ratio"] = res["l2Ratio"]
                            stock_modified = True
                        if is_latest_dt:
                            of_entry = {k: v for k, v in res.items() if k != "l2Ratio"}
                            stocks_of_out[code] = of_entry
                    else:
                        if is_latest_dt:
                            print(f"    - {code} {dt}: 無當日逐筆資料")
                except Exception as e:
                    print(f"    ! {code} {dt}: 抓取錯誤 ({e})")
                # 遵守永豐行情速率上限：每 10 秒 50 次 (0.22s 留安全緩衝)
                time.sleep(0.22)

            if stock_modified and stock_data is not None:
                sp.write_text(json.dumps(stock_data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                updated_files += 1

            l2_total = sum(1 for b in (bars[-60:] if bars else []) if isinstance(b.get("l2Ratio"), (int, float)))
            print(f"  + {code}: 新增 {stock_ok} 天 / 略過 {stock_skip} 天 | 近60日有效 l2Ratio: {l2_total}/60")

        tw_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        of_payload = {
            "source": "sinopac_shioaji",
            "date": latest_date_seen,
            "updated_at": tw_now,
            "count": len(stocks_of_out),
            "stocks": stocks_of_out,
        }
        of_path.write_text(json.dumps(of_payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        elapsed = time.time() - t_start
        u_after = get_usage_mb(api)
        print("\n========== 執行與流量實測統計 ==========")
        print(f"總耗時：{elapsed:.1f} 秒 | 抓取股日數：{fetched_stock_days} | 總 ticks：{total_ticks_fetched:,}")
        print(f"更新日K檔數：{updated_files} | orderflow.json 總檔數：{len(stocks_of_out)} ({of_path.stat().st_size:,} bytes)")
        if u_before and u_after:
            delta_mb = max(0.0, u_after[0] - u_before[0])
            print(f"[用量-結束] 已用 {u_after[0]:.2f} MB / 上限 {u_after[1]:.0f} MB / 剩餘 {u_after[2]:.2f} MB")
            print(f"[本次實耗流量] {delta_mb:.2f} MB")
            if fetched_stock_days > 0 and delta_mb > 0:
                mb_per_sd = delta_mb / fetched_stock_days
                est_all_mb = mb_per_sd * 2190 * 60
                est_days_500 = est_all_mb / 500.0
                est_days_2g = est_all_mb / 2048.0
                est_time_h = (2190 * 60 * 0.25) / 3600.0
                print(f"[平均每檔每日] {mb_per_sd:.4f} MB/stock-day")
                print(f"[推算 2,190檔×60天 總流量] {est_all_mb:.1f} MB ({est_all_mb/1024:.2f} GB)")
                print(f"[推算所需天數] 500MB/天: 約 {est_days_500:.1f} 天 | 2GB/天: 約 {est_days_2g:.1f} 天")
                print(f"[推算純抓取時間] 約 {est_time_h:.1f} 小時 (以每筆 0.25s 計)")
        print("========================================")
    finally:
        try:
            api.logout()
            print("[Shioaji] 已登出。")
        except Exception:
            pass


if __name__ == "__main__":
    main()
