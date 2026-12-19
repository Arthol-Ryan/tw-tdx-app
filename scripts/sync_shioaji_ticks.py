#!/usr/bin/env python3
"""
永豐金證券官方 Shioaji 真實逐筆成交 (Ticks) 同步與漸進式回補引擎：
  - 計算精確內外盤、l2Ratio = (outer - inner) / (outer + inner) 寫入 docs/data/stocks/<code>.json
  - 維護 docs/data/orderflow.json（分時圖右側『內外盤』與當日分時小折線圖）
  - 內建 api.usage() 流量保護（保留 25MB 安全緩衝）與時間保護（優雅停機並存檔推送）

模式 (SHIOAJI_MODE):
  codes             : 針對 SHIOAJI_CODES 回補 SHIOAJI_DAYS 個交易日（用於自選股 200 日等指定回補）
  daily_progressive :
    Step 0 (每日必跑): 更新全市場所有個股（上市+上櫃+ETF）最新交易日 l2Ratio（跳過已有當日者）
    Step 1 (優先補滿): 上市/上櫃普通股補滿近 60 日天眼 l2Ratio
    Step 2 (其次補滿): ETF 補滿近 60 日天眼 l2Ratio
    Step 3 (歷史回補): 全部 60 日滿後，依序往回補滿至 SHIOAJI_HISTORY_TARGET（預設 200 日）
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

PRIORITY_ORDERFLOW_CODES = [
    "00850", "3006", "8112", "5410", "2316", "8261", "2472", "2610", "8028", "2603",
    "2330", "2317", "2454", "2308", "2368", "6274", "3026", "3653", "3017",
    "2382", "3231", "2881", "2882", "2609", "0050", "0056", "00878", "00919",
    "00929", "006208",
]

XL_THRESHOLD = 3_000_000  # 特大單 >= 300 萬 TWD
L_THRESHOLD = 1_000_000   # 大單 100-300 萬 TWD
M_THRESHOLD = 300_000     # 中單 30-100 萬 TWD
SAFE_REMAINING_MB = 25.0


def last_weekday_tw() -> str:
    tw = datetime.now(timezone(timedelta(hours=8)))
    if tw.weekday() == 5:
        tw -= timedelta(days=1)
    elif tw.weekday() == 6:
        tw -= timedelta(days=2)
    elif tw.hour * 60 + tw.minute < 540:
        tw -= timedelta(days=3 if tw.weekday() == 0 else 1)
    return tw.strftime("%Y-%m-%d")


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


def classify_ticks(ticks, include_candles: bool = False, day_close: float = 0.0, day_vol_lots: float = 0.0) -> dict | None:
    if not ticks or not getattr(ticks, "ts", None) or len(ticks.ts) == 0:
        return None
    outer = inner = 0
    buy_amt = sell_amt = 0.0
    big_buy_amt = big_sell_amt = 0.0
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
        tt = int(ttypes[i] or 0)
        amt = price * vol * 1000.0

        if tt == 1:
            outer += vol
            buy_amt += amt
            if amt >= XL_THRESHOLD:
                xl_b += vol; big_buy_amt += amt
            elif amt >= L_THRESHOLD:
                l_b += vol; big_buy_amt += amt
            elif include_candles:
                if amt >= M_THRESHOLD: m_b += vol
                else: s_b += vol
        elif tt == 2:
            inner += vol
            sell_amt += amt
            if amt >= XL_THRESHOLD:
                xl_s += vol; big_sell_amt += amt
            elif amt >= L_THRESHOLD:
                l_s += vol; big_sell_amt += amt
            elif include_candles:
                if amt >= M_THRESHOLD: m_s += vol
                else: s_s += vol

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

    # 100% 對齊原版天眼圖1 & 圖2：
    # 淨流入額 = 主動買入金額 - 主動賣出金額
    # 分母 = 收盤價 × 總成交股數 (台股 1 張 = 1000 股)
    net_amt = buy_amt - sell_amt
    denom_amt = (day_close * day_vol_lots * 1000.0) if (day_close > 0 and day_vol_lots > 0) else (buy_amt + sell_amt)
    ratio_amt = (net_amt / denom_amt) if denom_amt > 0 else 0.0
    res = {
        "outer": outer,
        "inner": inner,
        "bigNet": (xl_b + l_b) - (xl_s + l_s),
        "buyAmt": round(buy_amt),
        "sellAmt": round(sell_amt),
        "netAmt": round(net_amt),
        "denomAmt": round(denom_amt),
        "bigNetAmt": round(big_buy_amt - big_sell_amt),
        "l2Ratio": round(ratio_amt, 6),
        "ticks": len(timestamps),
    }
    if include_candles:
        res.update({
            "xlBuy": xl_b, "xlSell": xl_s,
            "lBuy": l_b, "lSell": l_s,
            "mBuy": m_b, "mSell": m_s,
            "sBuy": s_b, "sSell": s_s,
            "candles": [[t, round(v[0], 2), v[1]] for t, v in sorted(minute_map.items())],
        })
    return res


def load_universe(data_dir: Path) -> list[dict]:
    idx_path = data_dir / "index.json"
    if not idx_path.exists():
        return []
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    stocks = idx.get("stocks", idx) if isinstance(idx, dict) else idx
    return [s for s in stocks if s.get("code") and s.get("market") in ("市", "櫃", "ETF")]


def load_stock(stocks_dir: Path, code: str):
    sp = stocks_dir / f"{code}.json"
    if not sp.exists():
        return sp, None, None
    data = json.loads(sp.read_text(encoding="utf-8"))
    bars = data.get("dailyBars") if isinstance(data, dict) else None
    if not isinstance(bars, list):
        return sp, data, None
    return sp, data, bars


def save_stock(sp: Path, data: dict):
    sp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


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
    of_path = data_dir / "orderflow.json"

    env_codes = os.environ.get("SHIOAJI_CODES", "").strip()
    mode = os.environ.get("SHIOAJI_MODE", "").strip()
    if not mode:
        mode = "codes" if env_codes else "daily_progressive"

    days = max(1, int(os.environ.get("SHIOAJI_DAYS", "200" if mode == "codes" else "1") or "1"))
    hist_target = max(60, int(os.environ.get("SHIOAJI_HISTORY_TARGET", "200") or "200"))
    max_minutes = float(os.environ.get("SHIOAJI_MAX_MINUTES", "95") or "95")
    safe_rem_mb = float(os.environ.get("SHIOAJI_SAFE_MB", str(SAFE_REMAINING_MB)) or SAFE_REMAINING_MB)
    force = os.environ.get("SHIOAJI_FORCE", "").strip() == "1"

    t_start = time.time()
    deadline = t_start + max_minutes * 60.0

    existing_of = {}
    if of_path.exists():
        try:
            old_p = json.loads(of_path.read_text(encoding="utf-8"))
            existing_of = dict(old_p.get("stocks") or {})
        except Exception:
            existing_of = {}
    stocks_of_out = dict(existing_of)
    latest_date_seen = last_weekday_tw()
    priority_set = set(PRIORITY_ORDERFLOW_CODES)

    def should_stop(api, query_count: int) -> str | None:
        if time.time() >= deadline:
            return f"達單次時間上限 ({max_minutes:.0f} 分鐘)，安全存檔收工"
        if query_count > 0 and query_count % 25 == 0:
            u = get_usage_mb(api)
            if u and u[2] <= safe_rem_mb:
                return f"剩餘流量僅 {u[2]:.2f} MB (低於安全緩衝 {safe_rem_mb:.0f} MB)，安全存檔收工"
        return None

    api = sj.Shioaji(simulation=True)
    fetched_sd = 0
    total_ticks = 0
    updated_files = 0
    stop_reason = None

    try:
        api.login(api_key=api_key, secret_key=secret_key)
        u_before = get_usage_mb(api)
        if u_before:
            print(f"[用量-開始] 已用 {u_before[0]:.2f} MB / 上限 {u_before[1]:.0f} MB / 剩餘 {u_before[2]:.2f} MB")

        if mode == "codes":
            codes = []
            for raw in env_codes.replace(" ", ",").split(","):
                c = raw.strip()
                if c and c not in codes:
                    codes.append(c)
            print(f"[Shioaji codes 模式] 檔數: {len(codes)} | 回補目標: {days} 交易日 | 代號: {','.join(codes)}")

            for code in codes:
                stop_reason = should_stop(api, fetched_sd)
                if stop_reason:
                    print(f"[停止] {stop_reason}")
                    break
                contract = resolve_contract(api, code)
                if not contract:
                    print(f"  - {code}: 找不到合約，略過")
                    continue
                sp, sdata, bars = load_stock(stocks_dir, code)
                if not bars:
                    print(f"  - {code}: 無日 K 檔，略過")
                    continue
                target_bars = bars[-days:]
                latest_dt = target_bars[-1].get("date", "")
                if latest_dt > latest_date_seen:
                    latest_date_seen = latest_dt
                modified = False
                ok = skip = 0
                for b in target_bars:
                    dt = b.get("date")
                    if not dt:
                        continue
                    is_latest = (dt == latest_dt)
                    has_l2 = isinstance(b.get("l2Ratio"), (int, float))
                    if has_l2 and not force and not (is_latest and code not in stocks_of_out):
                        skip += 1
                        continue
                    stop_reason = should_stop(api, fetched_sd)
                    if stop_reason:
                        print(f"[停止] {stop_reason}")
                        break
                    try:
                        ticks = api.ticks(contract=contract, date=dt)
                        res = classify_ticks(ticks, include_candles=is_latest, day_close=float(b.get("close") or 0), day_vol_lots=float(b.get("volume") or 0))
                        if res:
                            b["l2Ratio"] = res["l2Ratio"]; b["l2Outer"] = res["outer"]; b["l2Inner"] = res["inner"]; b["l2BigNet"] = res["bigNet"]; b["l2BuyAmt"] = res["buyAmt"]; b["l2SellAmt"] = res["sellAmt"]; b["l2NetAmt"] = res["netAmt"]; b["l2DenomAmt"] = res["denomAmt"]; b["l2BigNetAmt"] = res["bigNetAmt"]
                            modified = True
                            fetched_sd += 1
                            ok += 1
                            total_ticks += res["ticks"]
                            if is_latest:
                                stocks_of_out[code] = {k: v for k, v in res.items() if k not in ("l2Ratio","buyAmt","sellAmt","netAmt","denomAmt","bigNetAmt")}
                    except Exception as e:
                        print(f"    ! {code} {dt}: {e}")
                    time.sleep(0.22)
                if modified:
                    save_stock(sp, sdata)
                    updated_files += 1
                cnt_valid = sum(1 for b in bars[-days:] if isinstance(b.get("l2Ratio"), (int, float)))
                print(f"  + {code}: 新增 {ok} 天 / 略過 {skip} 天 | 近{days}日有效 l2Ratio: {cnt_valid}/{len(target_bars)}")
                if stop_reason:
                    break

        else:
            # daily_progressive: Step 0 (all latest day) -> Step 1 (市/櫃 60d) -> Step 2 (ETF 60d) -> Step 3 (history target)
            universe = load_universe(data_dir)
            common_codes = [s["code"] for s in universe if s.get("market") in ("市", "櫃")]
            etf_codes = [s["code"] for s in universe if s.get("market") == "ETF"]
            all_codes = common_codes + etf_codes
            print(f"[Shioaji daily_progressive] 上市櫃 {len(common_codes)} 檔 | ETF {len(etf_codes)} 檔 | 歷史目標 {hist_target} 日")

            # Step 0: 全市場當日最新交易日必更新
            print("\n--- Step 0: 全市場最新交易日 l2Ratio ---")
            s0_ok = s0_skip = 0
            for code in all_codes:
                stop_reason = should_stop(api, fetched_sd)
                if stop_reason:
                    print(f"[停止於 Step 0] {stop_reason}")
                    break
                sp, sdata, bars = load_stock(stocks_dir, code)
                if not bars:
                    continue
                last_b = bars[-1]
                dt = last_b.get("date")
                if not dt:
                    continue
                if dt > latest_date_seen:
                    latest_date_seen = dt
                has_l2 = isinstance(last_b.get("l2Ratio"), (int, float))
                need_candles = (code in priority_set)
                if has_l2 and not force and (not need_candles or code in stocks_of_out):
                    s0_skip += 1
                    continue
                contract = resolve_contract(api, code)
                if not contract:
                    continue
                try:
                    ticks = api.ticks(contract=contract, date=dt)
                    res = classify_ticks(ticks, include_candles=need_candles, day_close=float(last_b.get("close") or 0), day_vol_lots=float(last_b.get("volume") or 0))
                    if res:
                        last_b["l2Ratio"] = res["l2Ratio"]; last_b["l2Outer"] = res["outer"]; last_b["l2Inner"] = res["inner"]; last_b["l2BigNet"] = res["bigNet"]; last_b["l2BuyAmt"] = res["buyAmt"]; last_b["l2SellAmt"] = res["sellAmt"]; last_b["l2NetAmt"] = res["netAmt"]; last_b["l2DenomAmt"] = res["denomAmt"]; last_b["l2BigNetAmt"] = res["bigNetAmt"]; b["l2Outer"] = res["outer"]; b["l2Inner"] = res["inner"]; b["l2BigNet"] = res["bigNet"]
                        save_stock(sp, sdata)
                        updated_files += 1
                        fetched_sd += 1
                        s0_ok += 1
                        total_ticks += res["ticks"]
                        if need_candles:
                            stocks_of_out[code] = {k: v for k, v in res.items() if k not in ("l2Ratio","buyAmt","sellAmt","netAmt","denomAmt","bigNetAmt")}
                except Exception:
                    pass
                time.sleep(0.21)
            print(f"[Step 0 完成] 新增當日 {s0_ok} 檔 / 已有略過 {s0_skip} 檔")

            # Helper for progressive backfill phases
            def run_backfill_phase(label: str, codes_list: list[str], target_days: int):
                nonlocal fetched_sd, total_ticks, updated_files, stop_reason
                if stop_reason:
                    return
                print(f"\n--- {label} (目標 {target_days} 交易日) ---")
                p_ok = p_stocks = 0
                for code in codes_list:
                    stop_reason = should_stop(api, fetched_sd)
                    if stop_reason:
                        print(f"[停止於 {label}] {stop_reason}")
                        return
                    sp, sdata, bars = load_stock(stocks_dir, code)
                    if not bars:
                        continue
                    window = bars[-target_days:]
                    missing_bars = [b for b in window if b.get("date") and not isinstance(b.get("l2Ratio"), (int, float))]
                    if not missing_bars:
                        continue
                    contract = resolve_contract(api, code)
                    if not contract:
                        continue
                    modified = False
                    # 由最新往回補，確保近期先滿
                    for b in reversed(missing_bars):
                        stop_reason = should_stop(api, fetched_sd)
                        if stop_reason:
                            if modified:
                                save_stock(sp, sdata)
                                updated_files += 1
                            print(f"[停止於 {label}] {stop_reason}")
                            return
                        dt = b["date"]
                        try:
                            ticks = api.ticks(contract=contract, date=dt)
                            res = classify_ticks(ticks, include_candles=False, day_close=float(b.get("close") or 0), day_vol_lots=float(b.get("volume") or 0))
                            if res:
                                b["l2Ratio"] = res["l2Ratio"]; b["l2Outer"] = res["outer"]; b["l2Inner"] = res["inner"]; b["l2BigNet"] = res["bigNet"]; b["l2BuyAmt"] = res["buyAmt"]; b["l2SellAmt"] = res["sellAmt"]; b["l2NetAmt"] = res["netAmt"]; b["l2DenomAmt"] = res["denomAmt"]; b["l2BigNetAmt"] = res["bigNetAmt"]
                                modified = True
                                fetched_sd += 1
                                p_ok += 1
                                total_ticks += res["ticks"]
                        except Exception:
                            pass
                        time.sleep(0.21)
                    if modified:
                        save_stock(sp, sdata)
                        updated_files += 1
                        p_stocks += 1
                print(f"[{label} 完成] 補寫 {p_stocks} 檔、共 {p_ok} 股日")

            # Step 1: 上市/上櫃普通股補滿 60 天
            run_backfill_phase("Step 1: 上市櫃普通股 60日", common_codes, 60)
            # Step 2: ETF 補滿 60 天
            run_backfill_phase("Step 2: ETF 60日", etf_codes, 60)
            # Step 3: 所有個股往回補滿 200 天歷史
            run_backfill_phase(f"Step 3: 全市場 {hist_target}日歷史", common_codes + etf_codes, hist_target)

        # 寫出 orderflow.json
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
        print(f"模式：{mode} | 總耗時：{elapsed:.1f} 秒 | 抓取股日數：{fetched_sd} | 總 ticks：{total_ticks:,}")
        print(f"更新日K檔數：{updated_files} | orderflow.json：{len(stocks_of_out)} 檔 ({of_path.stat().st_size:,} bytes)")
        if u_before and u_after:
            delta_mb = max(0.0, u_after[0] - u_before[0])
            print(f"[用量-結束] 已用 {u_after[0]:.2f} MB / 上限 {u_after[1]:.0f} MB / 剩餘 {u_after[2]:.2f} MB")
            print(f"[本次實耗流量] {delta_mb:.2f} MB")
            if fetched_sd > 0 and delta_mb > 0:
                print(f"[平均每檔每日] {delta_mb / fetched_sd:.4f} MB/stock-day")
        if stop_reason:
            print(f"[優雅停機原因] {stop_reason}")
        print("========================================")
    finally:
        try:
            api.logout()
            print("[Shioaji] 已登出。")
        except Exception:
            pass


if __name__ == "__main__":
    main()
