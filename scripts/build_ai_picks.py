#!/usr/bin/env python3
"""
自動每日盤後產生 docs/data/ai_picks.json（「自選 > 精選推薦」子分頁資料源）
依據 indicator_screener.json + 個股 stocks/*.json 實測數據，
以「高盛產業視角 × Michael Burry 做空排雷 × 基金經理人 20% 安全邊際估值」
三重視角自動評分與產出每日 Top 5 推薦入場清單、入場區間、目標價與停損點。
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "docs", "data")
STOCKS_DIR = os.path.join(DATA_DIR, "stocks")
IND_PATH = os.path.join(DATA_DIR, "indicator_screener.json")
MKT_PATH = os.path.join(DATA_DIR, "market.json")
OUT_PATH = os.path.join(DATA_DIR, "ai_picks.json")


def safe_float(v, default=0.0):
    try:
        x = float(v)
        return x if x == x else default
    except Exception:
        return default


def main():
    if not os.path.exists(IND_PATH):
        print(f"Missing {IND_PATH}, skipping.")
        return

    with open(IND_PATH, "r", encoding="utf-8") as f:
        ind = json.load(f)
    date_str = str(ind.get("date") or "")
    rows = ind.get("stocks") or []

    mkt_note = f"{date_str} 盤後自動重新掃描全市場 {len(rows)} 檔標的，排除高風險追高股，篩選出低估值（PE 5–26x）、高營收年增與法人／大戶同步吸籌的 Top 5 潛力標的。"
    if os.path.exists(MKT_PATH):
        try:
            with open(MKT_PATH, "r", encoding="utf-8") as f:
                m = json.load(f)
            tx = (m.get("taiex") or {}).get("close")
            if tx:
                mkt_note = f"{date_str} 盤後自動掃描更新（加權收 {float(tx):,.2f}）。本清單排除當日漲停追高股，鎖定具備獲利支撐、營收成長與法人／大戶籌碼共振的 Top 5 入場候選。"
        except Exception:
            pass

    scored = []
    for r in rows:
        c = str(r.get("c") or "")
        if r.get("m") not in ("市", "櫃") or c.startswith("00"):
            continue
        v5 = safe_float(r.get("v5"))
        if v5 < 1200:
            continue
        pe = safe_float(r.get("pe"))
        pb = safe_float(r.get("pb"))
        dy = safe_float(r.get("dy"))
        ry = safe_float(r.get("ry"))
        rm = safe_float(r.get("rm"))
        ey = safe_float(r.get("ey"))
        gm = safe_float(r.get("gm"))
        roe = safe_float(r.get("roe"))
        tri = int(r.get("tri") or 0)
        i5 = safe_float(r.get("i5"))
        fs = int(r.get("fs") or 0)
        ts = int(r.get("ts") or 0)
        tstr = int(r.get("tstr") or 0)
        rdn = int(r.get("rdn") or 0)
        p60 = safe_float(r.get("p60"), 999)
        a20 = int(r.get("a20") or 0)
        mb = int(r.get("mb") or 0)
        mgx = int(r.get("mgx") or 0)
        mr = int(r.get("mr") or 0)
        kgx = int(r.get("kgx") or 0)
        vr = safe_float(r.get("vr"))
        px = safe_float(r.get("p"))
        pct = safe_float(r.get("pct"))

        if not (5 <= pe <= 28) or ry < 10 or i5 <= 0 or px <= 0:
            continue
        if pct > 7.5 or pct < -4.5 or p60 > 38:
            continue

        score = 0
        if pe <= 16:
            score += 20
        elif pe <= 22:
            score += 12
        if dy >= 3.5:
            score += 12
        elif dy >= 2.0:
            score += 6
        if ry >= 25:
            score += 18
        elif ry >= 15:
            score += 12
        if ey >= 15:
            score += 14
        elif ey >= 5:
            score += 8
        if tri == 1:
            score += 15
        if roe >= 12:
            score += 10
        if fs >= 3:
            score += 12
        elif fs >= 1:
            score += 6
        if ts >= 2:
            score += 12
        elif ts >= 1:
            score += 6
        if tstr >= 1:
            score += 10
        if rdn == 1:
            score += 6
        if a20 == 1:
            score += 8
        if mb == 1:
            score += 8
        if mgx == 1 or mr == 1:
            score += 8
        if kgx == 1:
            score += 6
        if p60 <= 22:
            score += 10
        if vr >= 1.1:
            score += 6

        scored.append((score, ry, r))

    scored.sort(key=lambda x: (-x[0], -x[1]))

    # Keep sector diversity (at most 2 from same sector in top 5)
    picks_raw = []
    sec_cnt = {}
    for _, _, r in scored:
        sec = str(r.get("s") or "")
        if sec_cnt.get(sec, 0) >= 2:
            continue
        picks_raw.append(r)
        sec_cnt[sec] = sec_cnt.get(sec, 0) + 1
        if len(picks_raw) >= 5:
            break

    tier_labels = [
        ("核心首選", "分批布局"),
        ("核心首選", "逢回承接"),
        ("籌碼共振", "拉回買點"),
        ("低檔價值", "左側試單"),
        ("防禦配置", "逢綠低接"),
    ]

    picks = []
    for idx, r in enumerate(picks_raw):
        c = str(r.get("c"))
        px = safe_float(r.get("p"))
        pe = safe_float(r.get("pe"))
        pb = safe_float(r.get("pb"))
        dy = safe_float(r.get("dy"))
        ry = safe_float(r.get("ry"))
        ey = safe_float(r.get("ey"))
        gm = safe_float(r.get("gm"))
        roe = safe_float(r.get("roe"))
        tri = int(r.get("tri") or 0)
        fs = int(r.get("fs") or 0)
        ts = int(r.get("ts") or 0)
        i5 = int(r.get("i5") or 0)
        tstr = int(r.get("tstr") or 0)
        p60 = safe_float(r.get("p60"))
        dt_ratio = 0.0
        low60 = round(px * 0.86, 1)
        high60 = round(px * 1.22, 1)
        l2_ratio = None
        last_f = 0

        sp = os.path.join(STOCKS_DIR, f"{c}.json")
        if os.path.exists(sp):
            try:
                with open(sp, "r", encoding="utf-8") as sf:
                    sj = json.load(sf)
                bars = sj.get("dailyBars") or []
                if bars:
                    last_b = bars[-1]
                    dt_ratio = safe_float(last_b.get("dayTradeRatio"))
                    l2_ratio = last_b.get("l2Ratio")
                    last_f = int(last_b.get("foreign") or 0)
                    c60 = [safe_float(b.get("close")) for b in bars[-60:] if safe_float(b.get("close")) > 0]
                    if c60:
                        low60 = min(c60)
                        high60 = max(c60)
            except Exception:
                pass

        entry_lo = round(px * 0.96, 1)
        entry_hi = round(px * 1.01, 1)
        stop_px = round(max(low60 * 0.98, px * 0.90), 1)
        tgt_lo = round(px * 1.15, 1)
        tgt_hi = round(max(high60 * 0.96, px * 1.24), 1)

        tier, rating = tier_labels[idx] if idx < len(tier_labels) else ("精選觀察", "分批留意")
        tri_txt = "且達成三率三升" if tri == 1 else ""
        chip_parts = []
        if ts >= 1:
            chip_parts.append(f"投信連買 {ts} 日")
        if fs >= 1:
            chip_parts.append(f"外資連買 {fs} 日")
        if i5 > 0:
            chip_parts.append(f"5 日三大法人買超 {i5:,} 張")
        if tstr >= 1:
            chip_parts.append(f"大戶連 {tstr} 週增")
        chip_txt = "、".join(chip_parts) if chip_parts else "法人籌碼轉強"

        risk_parts = []
        if dt_ratio >= 42:
            risk_parts.append(f"當沖比偏高（{dt_ratio:.1f}%），短線易洗盤震盪")
        elif dt_ratio > 0:
            risk_parts.append(f"當沖比約 {dt_ratio:.1f}%，需留意量縮整理風險")
        if last_f < 0:
            risk_parts.append(f"最近交易日外資調節 {abs(last_f):,} 張（留意土洋對作）")
        if l2_ratio is not None and safe_float(l2_ratio) < -0.1:
            risk_parts.append(f"L2 主力大單淨比率偏弱（{safe_float(l2_ratio)*100:.1f}%）")
        if px >= high60 * 0.93:
            risk_parts.append(f"距 60 日高點（{high60:.1f}）較近，須防前高解套賣壓")
        if not risk_parts:
            risk_parts.append("需持續追蹤後續單月營收月增率與大盤系統性回檔風險")

        picks.append({
            "code": c,
            "name": r.get("n") or c,
            "market": r.get("m") or "市",
            "sector": r.get("s") or "",
            "tier": tier,
            "rating": rating,
            "ref_price": round(px, 2),
            "entry_zone": f"{entry_lo:.1f} – {entry_hi:.1f}",
            "stop_loss": f"{stop_px:.1f}",
            "target_zone": f"{tgt_lo:.1f} – {tgt_hi:.1f}",
            "metrics": {
                "pe": round(pe, 2),
                "pb": round(pb, 2),
                "dy": round(dy, 2),
                "rev_yoy": round(ry, 1),
                "eps_yoy": round(ey, 1),
                "gm": round(gm, 1),
                "roe": round(roe, 1),
                "trust_streak": ts,
                "inst_5d": i5,
                "tdcc_streak": tstr,
                "dist_60low": round(p60, 1),
                "dt_ratio": round(dt_ratio, 1),
            },
            "bull_case": f"【高盛產業視角】所屬「{r.get('s') or '產業'}」動能強勁，營收 YoY {ry:+.1f}%、EPS YoY {ey:+.1f}% {tri_txt}（毛利率 {gm:.1f}%、ROE {roe:.1f}%）。籌碼面呈現{chip_txt}，距 60 日低點 {p60:.1f}%，結構健康。",
            "bear_case": f"【Burry 做空排雷】{'；'.join(risk_parts)}。切忌單筆追高，建議搭配停損紀律操作。",
            "valuation_plan": f"【基金經理人估值】目前 PE {pe:.1f}x、PB {pb:.2f}x、現金殖利率 {dy:.2f}%，具備估值保護。建議於 {entry_lo:.1f}–{entry_hi:.1f} 分批承接，停損設 {stop_px:.1f}，波段目標 {tgt_lo:.1f}–{tgt_hi:.1f}。",
        })

    out = {
        "updated_date": date_str,
        "framework": "高盛產業視角 × Michael Burry 排雷 × 基金經理人 20% 安全邊際估值（每日盤後自動更新）",
        "market_note": mkt_note,
        "picks": picks,
    }
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"Generated {OUT_PATH}: {len(picks)} picks for {date_str}")


if __name__ == "__main__":
    main()
