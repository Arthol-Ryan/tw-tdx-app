#!/usr/bin/env python3
"""Build docs/data/indicator_screener.json for instant client-side multi-factor indicator & fundamental screening."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
STOCKS_DIR = ROOT / "docs" / "data" / "stocks"
INDEX_PATH = ROOT / "docs" / "data" / "index.json"
OUT_PATH = ROOT / "docs" / "data" / "indicator_screener.json"


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except Exception:
        return None


def compute_kdj(bars: list[dict[str, Any]], n: int = 9) -> tuple[float | None, float | None, float | None, int]:
    if len(bars) < n + 2:
        return None, None, None, 0
    k = 50.0
    d = 50.0
    prev_k = 50.0
    prev_d = 50.0
    sub = bars[-max(60, n + 10):]
    for i in range(len(sub)):
        w = sub[max(0, i - n + 1):i + 1]
        lo = min(float(b.get("low") or b.get("close") or 0) for b in w)
        hi = max(float(b.get("high") or b.get("close") or 0) for b in w)
        cl = float(sub[i].get("close") or 0)
        rsv = ((cl - lo) / (hi - lo) * 100.0) if hi > lo else 50.0
        prev_k, prev_d = k, d
        k = (2.0 / 3.0) * k + (1.0 / 3.0) * rsv
        d = (2.0 / 3.0) * d + (1.0 / 3.0) * k
    j = 3.0 * k - 2.0 * d
    gx = 0
    if k > d and prev_k <= prev_d:
        gx = 2 if (k < 40.0 or d < 40.0) else 1
    return round(k, 1), round(d, 1), round(j, 1), gx


def compute_macd(closes: list[float]) -> tuple[float | None, float | None, float | None, int, int]:
    if len(closes) < 35:
        return None, None, None, 0, 0
    sub = closes[-120:]
    a12 = 2.0 / 13.0
    a26 = 2.0 / 27.0
    a9 = 2.0 / 10.0
    e12 = sub[0]
    e26 = sub[0]
    dea = 0.0
    prev_dif = 0.0
    prev_dea = 0.0
    prev_hist = 0.0
    dif = 0.0
    hist = 0.0
    for c in sub:
        prev_dif, prev_dea, prev_hist = dif, dea, hist
        e12 = c * a12 + e12 * (1.0 - a12)
        e26 = c * a26 + e26 * (1.0 - a26)
        dif = e12 - e26
        dea = dif * a9 + dea * (1.0 - a9)
        hist = 2.0 * (dif - dea)
    gx = 0
    if dif > dea and prev_dif <= prev_dea:
        gx = 1 if dif < 0 else 2
    mred = 0
    if hist > 0 and prev_hist <= 0:
        mred = 1
    elif hist > prev_hist:
        mred = 2
    return round(dif, 2), round(dea, 2), round(hist, 2), gx, mred


def compute_rsi(closes: list[float], period: int = 6) -> float | None:
    if len(closes) < period + 2:
        return None
    sub = closes[-max(40, period * 4):]
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = sub[i] - sub[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_g = gains / period
    avg_l = losses / period
    for i in range(period + 1, len(sub)):
        diff = sub[i] - sub[i - 1]
        g = diff if diff > 0 else 0.0
        l = -diff if diff < 0 else 0.0
        avg_g = (avg_g * (period - 1) + g) / period
        avg_l = (avg_l * (period - 1) + l) / period
    if avg_l == 0:
        return 100.0
    rs = avg_g / avg_l
    return round(100.0 - 100.0 / (1.0 + rs), 1)


def compute_tianyan_netdt(bars: list[dict[str, Any]]) -> tuple[float | None, int]:
    sub = bars[-100:]
    n = len(sub)
    ratios: list[float | None] = [None] * n
    amts: list[float] = [0.0] * n
    valid = 0
    for i, b in enumerate(sub):
        net = _num(b.get("l2NetAmt"))
        denom = _num(b.get("l2DenomAmt"))
        l2r = _num(b.get("l2Ratio"))
        dt_amt = _num(b.get("dayTradeAmt")) or 0.0
        dt_vol = _num(b.get("dayTradeVol")) or 0.0
        v_lot = _num(b.get("volume")) or 0.0
        if net is not None and denom is not None and denom > 0:
            ratios[i] = max(-0.85, min(0.85, net / denom))
            raw_amt = denom
            valid += 1
        elif l2r is not None:
            ratios[i] = max(-0.85, min(0.85, l2r))
            raw_amt = max(1.0, (_num(b.get("close")) or 1.0) * max(1.0, v_lot) * 1000.0)
            valid += 1
        else:
            continue
        if dt_amt > 0:
            amts[i] = max(raw_amt * 0.15, raw_amt - dt_amt)
        elif v_lot > 0 and dt_vol > 0:
            amts[i] = max(raw_amt * 0.15, raw_amt * (1.0 - min(0.85, dt_vol / v_lot)))
        else:
            amts[i] = raw_amt

    if valid < 20:
        return None, 0

    decay_lut = [math.exp(-(math.log(2.0) / 20.0) * age) for age in range(60)]
    ty_arr: list[float | None] = [None] * n
    prev_sma: float | None = None
    for i in range(n):
        js = max(0, i - 59)
        w_amts = [amts[j] for j in range(js, i + 1) if ratios[j] is not None and amts[j] > 0]
        if len(w_amts) < 20:
            continue
        w_amts.sort()
        cap = (w_amts[len(w_amts) >> 1] or 1.0) * 3.0
        sn = 0.0
        st = 0.0
        for j in range(js, i + 1):
            r = ratios[j]
            if r is None:
                continue
            ea = min(amts[j], cap) * decay_lut[i - j]
            sn += r * ea
            st += ea
        if st > 0:
            rv = sn / st
            prev_sma = rv if prev_sma is None else (3.0 * rv + 2.0 * prev_sma) / 5.0
            ty_arr[i] = prev_sma

    cur_ty = ty_arr[-1]
    if cur_ty is None:
        return None, 0
    recent = [v for v in ty_arr[-20:] if v is not None]
    ma20 = sum(recent) / len(recent) if len(recent) >= 10 else None
    abv = 1 if (ma20 is not None and cur_ty > ma20) else 0
    return round(cur_ty, 3), abv


def build() -> None:
    idx_map: dict[str, dict[str, Any]] = {}
    if INDEX_PATH.exists():
        idx_raw = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        for item in (idx_raw.get("stocks") if isinstance(idx_raw, dict) else idx_raw) or []:
            c = str(item.get("code") or "")
            if c:
                idx_map[c] = item

    out_rows: list[dict[str, Any]] = []
    ref_date = ""

    for fpath in sorted(STOCKS_DIR.glob("*.json")):
        code = fpath.stem
        if code.upper() in ("TAIEX", "TPEX", "^TWII", "^TWOII"):
            continue
        try:
            d = json.loads(fpath.read_text(encoding="utf-8"))
        except Exception:
            continue

        bars = d.get("dailyBars") or []
        if len(bars) < 5:
            continue

        last = bars[-1]
        dt_str = str(last.get("date") or "")
        if dt_str > ref_date:
            ref_date = dt_str

        close = _num(last.get("close"))
        prev_close = _num(bars[-2].get("close"))
        if not close or close <= 0:
            continue

        pct = round((close - prev_close) / prev_close * 100.0, 2) if (prev_close and prev_close > 0) else 0.0
        vol = int(round(_num(last.get("volume")) or 0))
        vols5 = [(_num(b.get("volume")) or 0.0) for b in bars[-5:]]
        v5 = round(sum(vols5) / len(vols5), 1) if vols5 else 0.0
        vr = round(vol / v5, 2) if v5 > 0 else 0.0

        closes = [(_num(b.get("close")) or close) for b in bars[-260:]]
        n_c = len(closes)

        def _ma(w: int) -> float | None:
            return (sum(closes[-w:]) / w) if n_c >= w else None

        ma5, ma10, ma20, ma60, ma240 = _ma(5), _ma(10), _ma(20), _ma(60), _ma(240)
        ma_bull = 1 if (ma5 and ma10 and ma20 and ma60 and ma5 > ma10 > ma20 > ma60 and close > ma5) else 0
        abv20 = 1 if (ma20 and close > ma20) else 0
        abv60 = 1 if (ma60 and close > ma60) else 0
        blw240 = 1 if (ma240 and close < ma240) else 0
        b20 = round((close - ma20) / ma20 * 100.0, 2) if (ma20 and ma20 > 0) else None

        w60 = bars[-60:]
        lo60 = min((_num(b.get("low")) or _num(b.get("close")) or close) for b in w60)
        pos60 = round((close - lo60) / lo60 * 100.0, 1) if lo60 > 0 else None
        hi20 = max(closes[-20:]) if n_c >= 20 else max(closes)
        hi60 = max(closes[-60:]) if n_c >= 60 else max(closes)
        nh20 = 1 if close >= hi20 * 0.999 else 0
        nh60 = 1 if close >= hi60 * 0.999 else 0

        bb_up = 0
        if ma20 and n_c >= 20:
            var20 = sum((x - ma20) ** 2 for x in closes[-20:]) / 20.0
            sd20 = math.sqrt(var20)
            if close > ma20 + 2.0 * sd20 and sd20 > 0:
                bb_up = 1

        k_val, d_val, j_val, kdj_gx = compute_kdj(bars)
        dif, dea, hist, macd_gx, macd_red = compute_macd(closes)
        rsi6 = compute_rsi(closes, 6)

        pe = _num(d.get("pe"))
        if pe is not None and pe <= 0:
            pe = None
        pb = _num(d.get("pb"))
        if pb is not None and pb <= 0:
            pb = None
        dy = _num(d.get("dy"))
        gm = _num(d.get("gm"))
        om = _num(d.get("om"))
        roe = _num(d.get("roe"))
        eps = _num(d.get("eps"))

        quarters = d.get("quarters") or []
        eps_yoy = None
        tri_up = 0
        if len(quarters) >= 5:
            q0, q4 = quarters[0], quarters[4]
            e0, e4 = _num(q0.get("eps")), _num(q4.get("eps"))
            if e0 is not None and e4 is not None and e4 > 0:
                eps_yoy = round((e0 - e4) / abs(e4) * 100.0, 1)
            g0, g4 = _num(q0.get("gm")), _num(q4.get("gm"))
            o0, o4 = _num(q0.get("om")), _num(q4.get("om"))
            r0, r4 = _num(q0.get("roe")), _num(q4.get("roe"))
            if None not in (g0, g4, o0, o4, r0, r4) and g0 > g4 and o0 > o4 and r0 > r4:
                tri_up = 1

        revs = d.get("revenues") or []
        rev_yoy = _num(revs[0].get("yoy")) if revs else None
        rev_mom = _num(revs[0].get("mom")) if revs else None
        rev_str = 0
        for rv in revs[:12]:
            ry = _num(rv.get("yoy"))
            if ry is not None and ry > 0:
                rev_str += 1
            else:
                break

        f_str = 0
        for b in reversed(bars[-20:]):
            if (_num(b.get("foreign")) or 0) > 0:
                f_str += 1
            else:
                break
        t_str = 0
        for b in reversed(bars[-20:]):
            if (_num(b.get("trust")) or 0) > 0:
                t_str += 1
            else:
                break
        inst5 = int(round(sum((_num(b.get("inst")) or 0) for b in bars[-5:])))

        tdcc_h = d.get("tdccHistory") or []
        tdcc_w = None
        tdcc_str = 0
        ret_dn = 0
        if len(tdcc_h) >= 2:
            def _whale(item: dict[str, Any]) -> float | None:
                bins = item.get("bins")
                if isinstance(bins, list) and len(bins) >= 15:
                    return sum(float(bins[i] or 0) for i in range(11, 15))
                return None

            w_cur = _whale(tdcc_h[-1])
            w_prev = _whale(tdcc_h[-2])
            if w_cur is not None and w_prev is not None:
                tdcc_w = round(w_cur - w_prev, 2)
            for idx_t in range(len(tdcc_h) - 1, 0, -1):
                wc = _whale(tdcc_h[idx_t])
                wp = _whale(tdcc_h[idx_t - 1])
                if wc is not None and wp is not None and wc > wp:
                    tdcc_str += 1
                else:
                    break
            c0 = tdcc_h[-1].get("cnts")
            c1 = tdcc_h[-2].get("cnts")
            if isinstance(c0, list) and isinstance(c1, list) and len(c0) >= 3 and len(c1) >= 3:
                if sum(c0[:3]) < sum(c1[:3]):
                    ret_dn = 1

        ty_val, ty_abv = compute_tianyan_netdt(bars)

        meta = idx_map.get(code, {})
        mkt = str(d.get("market") or meta.get("market") or "市")
        sec = str(d.get("sector") or meta.get("sector") or "")
        name = str(d.get("name") or meta.get("name") or code)
        if code.startswith("00") or "ETF" in sec.upper():
            mkt = "ETF"

        row: dict[str, Any] = {
            "c": code, "n": name, "m": mkt, "s": sec,
            "p": round(close, 2), "pct": pct, "v": vol, "v5": round(v5), "vr": vr,
            "pe": round(pe, 2) if pe is not None else None,
            "pb": round(pb, 2) if pb is not None else None,
            "dy": round(dy, 2) if dy is not None else None,
            "gm": round(gm, 1) if gm is not None else None,
            "om": round(om, 1) if om is not None else None,
            "roe": round(roe, 1) if roe is not None else None,
            "eps": round(eps, 2) if eps is not None else None,
            "ey": eps_yoy,
            "tri": tri_up,
            "ry": round(rev_yoy, 1) if rev_yoy is not None else None,
            "rm": round(rev_mom, 1) if rev_mom is not None else None,
            "rs": rev_str,
            "k": k_val, "d": d_val, "j": j_val, "kgx": kdj_gx,
            "mgx": macd_gx, "mr": macd_red, "r6": rsi6,
            "mb": ma_bull, "a20": abv20, "a60": abv60, "b240": blw240,
            "b20": b20, "p60": pos60, "nh20": nh20, "nh60": nh60, "bbu": bb_up,
            "fs": f_str, "ts": t_str, "i5": inst5,
            "tw": tdcc_w, "tstr": tdcc_str, "rdn": ret_dn,
            "ty": ty_val, "tya": ty_abv,
        }
        out_rows.append({k: v for k, v in row.items() if v is not None})

    payload = {"date": ref_date, "count": len(out_rows), "stocks": out_rows}
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"  [indicator_screener.json] Built {len(out_rows)} stocks for {ref_date} ({OUT_PATH.stat().st_size/1024:.1f} KB)")


if __name__ == "__main__":
    build()
