// Auto-deploy trigger: 2026-12-23 (yahoo_5m_60d_60m_2y_v1)
/**
 * Taiwan Stock Live Intraday Proxy + Cloud KV Sync + Incremental Intraday Flow (Cloudflare Worker + Fugle API)
 *
 * Bindings (Cloudflare Dashboard -> Worker -> Settings):
 * - Secret: `FUGLE_API_KEY` (required for /intraday 1m candles, trades & Fugle quotes)
 * - Optional Var: `ALLOWED_ORIGIN` (defaults to "https://arthol-ryan.github.io")
 * - Optional KV Binding: `APP_KV` (for shared watchlist, simulator leaderboard, and incremental intraday flow cache)
 *
 * Endpoints:
 * - GET  /health
 * - GET  /quote?symbols=2330,3006,5410
 * - GET  /intraday?symbol=2330 (returns candles + orderFlow + APP_KV incremental intradayFlow)
 * - GET  /intraday_flow?symbol=2330 (lightweight intraday 5m cumulative flow only)
 * - GET  /twse?symbols=tse_t00.tw,otc_o00.tw
 * - GET  /kv/watchlist
 * - POST /kv/watchlist
 * - GET  /kv/sim_leaderboard
 * - POST /kv/sim_leaderboard
 */

function corsHeaders(request, env) {
  const allowed = (env.ALLOWED_ORIGIN || "https://arthol-ryan.github.io").trim();
  const origin = request.headers.get("Origin") || "";
  const allowOrigin = allowed === "*" ? "*" : (origin === allowed || origin.startsWith("http://localhost") ? origin : allowed);
  return {
    "Access-Control-Allow-Origin": allowOrigin,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store"
  };
}

function jsonResp(data, status, headers) {
  return new Response(JSON.stringify(data), { status, headers });
}

function getTwTodayStr() {
  const tw = new Date(Date.now() + 8 * 3600000);
  return tw.toISOString().slice(0, 10);
}

function toTwHHMM(isoStr) {
  const s = String(isoStr || "");
  if (!s) return "";
  if (s.endsWith("Z") || /[+-]\d{2}:\d{2}$/.test(s)) {
    const dt = new Date(s);
    if (!isNaN(dt.getTime())) {
      const tw = new Date(dt.getTime() + 8 * 3600000);
      return `${String(tw.getUTCHours()).padStart(2, "0")}:${String(tw.getUTCMinutes()).padStart(2, "0")}`;
    }
  }
  return s.slice(11, 16);
}

function tradeTimeToSlot5m(row) {
  // Fugle trade.time is microsecond epoch or ISO string
  let hh = -1, mm = -1;
  const raw = row && (row.time ?? row.ts ?? row.date);
  if (typeof raw === "number" && raw > 1e9) {
    const ms = raw > 1e14 ? Math.floor(raw / 1000) : (raw > 1e11 ? raw : raw * 1000);
    const tw = new Date(ms + 8 * 3600000);
    hh = tw.getUTCHours();
    mm = tw.getUTCMinutes();
  } else if (typeof raw === "string" && raw) {
    const hm = toTwHHMM(raw);
    const ps = hm.split(":");
    hh = parseInt(ps[0], 10);
    mm = parseInt(ps[1], 10);
  }
  if (!isFinite(hh) || !isFinite(mm) || hh < 9 || hh > 13) return -1;
  const mins = (hh - 9) * 60 + mm;
  if (mins < 0 || mins > 275) return -1;
  return Math.min(53, Math.floor(mins / 5));
}

function slot5mToHHMM(slot) {
  const totalMin = 9 * 60 + slot * 5;
  const hh = Math.floor(totalMin / 60);
  const mm = totalMin % 60;
  return `${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}`;
}

function buildCumulativeSeries(st) {
  const buckets = (st && st.buckets) || {};
  const keys = Object.keys(buckets).map(Number).filter(k => isFinite(k) && k >= 0 && k <= 53);
  if (!keys.length) return [];
  const maxSlot = Math.max(...keys);
  let cAll = 0, c300 = 0, c100 = 0;
  const series = [];
  for (let s = 0; s <= maxSlot; s++) {
    const b = buckets[String(s)];
    if (Array.isArray(b)) {
      cAll += Number(b[0] || 0);
      c300 += Number(b[1] || 0);
      c100 += Number(b[2] || 0);
    }
    series.push([slot5mToHHMM(s), Math.round(cAll), Math.round(c300), Math.round(c100)]);
  }
  return series;
}

/**
 * Incremental Fugle /intraday/trades fetcher with APP_KV cache & 429/page safety brake.
 * - First open: paginates up to MAX_PAGES (6 pages = 3,000 trades) so 60 req/min quote budget stays safe.
 * - Subsequent refreshes: stops immediately upon overlapping cached `lastSerial` (typically 1 API call).
 * - On HTTP 429: gracefully returns cached KV state with `rateLimited: true`.
 * - Strictly stored in APP_KV (`iflow_v1:<date>:<sym>`, TTL 7d) — never touches GitHub Shioaji files.
 */
async function fetchIncrementalIntradayFlow(sym, apiKey, kv, fallbackDate) {
  if (!apiKey || sym.startsWith("IX")) return { orderFlow: null, intradayFlow: null };
  const todayStr = fallbackDate || getTwTodayStr();
  const kvKey = `iflow_v1:${todayStr}:${sym}`;
  let st = null;
  if (kv) {
    try {
      const raw = await kv.get(kvKey);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.date === todayStr) st = parsed;
      }
    } catch (e) {}
  }

  const MAX_PAGES = 6; // Safety brake: max 6 requests (3,000 trades) per call
  const LIMIT = 500;
  const cachedSerial = st ? Number(st.lastSerial || 0) : 0;
  const newRows = [];
  let tradeDate = todayStr;
  let hitRateLimit = false;
  let hitPageCap = false;
  let reachedOverlap = false;

  for (let page = 0; page < MAX_PAGES; page++) {
    const offset = page * LIMIT;
    const tUrl = `https://api.fugle.tw/marketdata/v1.0/stock/intraday/trades/${encodeURIComponent(sym)}?limit=${LIMIT}&offset=${offset}`;
    let tResp;
    try {
      tResp = await fetch(tUrl, { headers: { "X-API-KEY": apiKey } });
    } catch (e) {
      break;
    }
    if (tResp.status === 429) {
      hitRateLimit = true;
      break;
    }
    if (!tResp.ok) break;
    const tData = await tResp.json();
    if (tData && tData.date) tradeDate = String(tData.date).slice(0, 10);
    const rows = Array.isArray(tData && tData.data) ? tData.data : [];
    if (!rows.length) break;

    // Reset KV state if upstream tradeDate differs from cached todayStr (e.g. weekend/holiday showing last trading day)
    if (st && st.date && tradeDate && st.date !== tradeDate) {
      st = null;
    }
    const effCachedSerial = st ? Number(st.lastSerial || 0) : 0;

    for (const row of rows) {
      const ser = Number(row.serial || 0);
      if (effCachedSerial > 0 && ser > 0 && ser <= effCachedSerial) {
        reachedOverlap = true;
        break;
      }
      newRows.push(row);
    }
    if (reachedOverlap || rows.length < LIMIT) break;
    if (page === MAX_PAGES - 1) hitPageCap = true;
  }

  if (!st) {
    st = {
      date: tradeDate,
      lastSerial: 0,
      lastPrice: null,
      lastSide: 1,
      buckets: {},
      of: { outer: 0, inner: 0, xlBuy: 0, xlSell: 0, lBuy: 0, lSell: 0, mBuy: 0, mSell: 0, sBuy: 0, sSell: 0 },
      l2Amt: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
      l2Vol: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
      totalTrades: 0,
      partial: false,
      updatedAt: Date.now()
    };
  }

  if (!Array.isArray(st.l2Amt) || st.l2Amt.length !== 10) st.l2Amt = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];
  if (!Array.isArray(st.l2Vol) || st.l2Vol.length !== 10) st.l2Vol = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0];

  if (newRows.length > 0) {
    // Sort chronologically ascending by serial (or reverse since Fugle returns newest-first)
    newRows.sort((a, b) => Number(a.serial || 0) - Number(b.serial || 0));

    let prevP = st.lastPrice;
    let lastSide = st.lastSide || 1;
    let maxSerial = Number(st.lastSerial || 0);

    // Same-timestamp + same-side burst merge (aligns with Shioaji sweep reconstruction)
    let curKey = null, curSide = 0, curSlot = -1, curLots = 0, curAmt = 0;

    const commitBurst = () => {
      if (curLots <= 0 || curAmt <= 0 || curSide === 0) return;
      const amtTwd = curAmt;
      const sign = curSide >= 0 ? 1 : -1;
      const is500 = amtTwd >= 5000000;
      const is300 = amtTwd >= 3000000;
      const is100 = amtTwd >= 1000000;
      const is30 = amtTwd >= 300000;
      const tier = is500 ? 0 : (is300 ? 1 : (is100 ? 2 : (is30 ? 3 : 4)));
      const baseIdx = sign > 0 ? 0 : 5;
      st.l2Amt[baseIdx + tier] += amtTwd;
      st.l2Vol[baseIdx + tier] += curLots;

      if (sign > 0) {
        st.of.outer += curLots;
        if (is300) st.of.xlBuy += curLots;
        else if (is100) st.of.lBuy += curLots;
        else if (is30) st.of.mBuy += curLots;
        else st.of.sBuy += curLots;
      } else {
        st.of.inner += curLots;
        if (is300) st.of.xlSell += curLots;
        else if (is100) st.of.lSell += curLots;
        else if (is30) st.of.mSell += curLots;
        else st.of.sSell += curLots;
      }

      if (curSlot >= 0 && curSlot <= 53) {
        const bk = String(curSlot);
        if (!Array.isArray(st.buckets[bk])) st.buckets[bk] = [0, 0, 0];
        st.buckets[bk][0] += sign * amtTwd;
        if (is300) st.buckets[bk][1] += sign * amtTwd;
        if (is100) st.buckets[bk][2] += sign * amtTwd;
      }
    };

    for (const row of newRows) {
      const ser = Number(row.serial || 0);
      if (ser > maxSerial) maxSerial = ser;
      const p = Number(row.price || 0);
      const sz = Number(row.size || row.volume || 0);
      if (p <= 0 || sz <= 0) continue;
      const lots = (sz >= 1000 && row.volume && !row.size) ? (sz / 1000) : sz;
      let side = lastSide;
      if (row.ask != null && p >= Number(row.ask)) side = 1;
      else if (row.bid != null && p <= Number(row.bid)) side = -1;
      else if (prevP !== null) side = p > prevP ? 1 : (p < prevP ? -1 : lastSide);
      prevP = p;
      lastSide = side;

      const slot = tradeTimeToSlot5m(row);
      const amtTwd = p * lots * 1000;
      const burstKey = `${row.time ?? ""}_${side}`;
      if (burstKey === curKey && slot === curSlot) {
        curLots += lots;
        curAmt += amtTwd;
      } else {
        commitBurst();
        curKey = burstKey;
        curSide = side;
        curSlot = slot;
        curLots = lots;
        curAmt = amtTwd;
      }
      st.totalTrades += 1;
    }
    commitBurst();

    st.lastSerial = maxSerial;
    st.lastPrice = prevP;
    st.lastSide = lastSide;
    st.date = tradeDate;
    st.partial = Boolean(st.partial || hitPageCap);
    st.updatedAt = Date.now();

    if (kv && st.date) {
      try {
        await kv.put(`iflow_v1:${st.date}:${sym}`, JSON.stringify(st), { expirationTtl: 604800 });
      } catch (e) {}
    }
  }

  const series = buildCumulativeSeries(st);
  const hasOf = (st.of.outer + st.of.inner) > 0;
  let todayL2 = null;
  if (Array.isArray(st.l2Amt) && st.l2Amt.length === 10) {
    const bAmt = st.l2Amt[0] + st.l2Amt[1] + st.l2Amt[2] + st.l2Amt[3] + st.l2Amt[4];
    const sAmt = st.l2Amt[5] + st.l2Amt[6] + st.l2Amt[7] + st.l2Amt[8] + st.l2Amt[9];
    if (bAmt + sAmt > 0) {
      const bBigAmt = st.l2Amt[0] + st.l2Amt[1] + st.l2Amt[2];
      const sBigAmt = st.l2Amt[5] + st.l2Amt[6] + st.l2Amt[7];
      const bBigVol = st.l2Vol[0] + st.l2Vol[1] + st.l2Vol[2];
      const sBigVol = st.l2Vol[5] + st.l2Vol[6] + st.l2Vol[7];
      todayL2 = {
        date: st.date || tradeDate,
        l2Outer: Math.round(st.of.outer || 0),
        l2Inner: Math.round(st.of.inner || 0),
        l2BuyAmt: Math.round(bAmt),
        l2SellAmt: Math.round(sAmt),
        l2NetAmt: Math.round(bAmt - sAmt),
        l2BigNetAmt: Math.round(bBigAmt - sBigAmt),
        l2BigNet: Math.round(bBigVol - sBigVol),
        l2Amt: st.l2Amt.map(x => Math.round(x)),
        l2Vol: st.l2Vol.map(x => Math.round(x)),
        partial: Boolean(st.partial || hitPageCap),
        rateLimited: hitRateLimit
      };
    }
  }
  return {
    orderFlow: hasOf ? st.of : null,
    intradayFlow: {
      date: st.date || tradeDate,
      series,
      todayL2,
      partial: Boolean(st.partial || hitPageCap),
      rateLimited: hitRateLimit,
      tradesCount: st.totalTrades || 0,
      cached: cachedSerial > 0,
      updatedAt: st.updatedAt || Date.now()
    }
  };
}

async function fetchCnyesQuotes(rawSymbols) {
  const parts = String(rawSymbols || "").split(/[|,]/).map(s => s.trim()).filter(Boolean).slice(0, 60);
  if (!parts.length) return { quotes: [], missing: [] };
  const reqItems = [];
  const cnyesToOutSym = {};
  const seen = new Set();
  for (const raw of parts) {
    const clean = raw.replace(/^(tse|otc)_/i, "").replace(/\.tw$/i, "").trim();
    if (!clean) continue;
    const up = clean.toUpperCase();
    let cnyesSym = "";
    let outSym = clean;
    if (up === "T00" || up === "TAIEX" || up === "IX0001") {
      cnyesSym = "TWS:TSE01:INDEX";
      outSym = "t00";
    } else if (up === "O00" || up === "TPEX" || up === "IX0043") {
      cnyesSym = "TWS:OTC01:INDEX";
      outSym = "o00";
    } else {
      cnyesSym = `TWS:${up}:STOCK`;
      outSym = up;
    }
    if (seen.has(cnyesSym)) continue;
    seen.add(cnyesSym);
    reqItems.push({ raw, cnyesSym, outSym });
    cnyesToOutSym[cnyesSym] = outSym;
  }
  if (!reqItems.length) return { quotes: [], missing: [] };
  const out = [];
  const got = new Set();
  try {
    const cUrl = `https://ws.api.cnyes.com/ws/api/v1/quote/quotes/${reqItems.map(x => x.cnyesSym).join(",")}`;
    const r = await fetch(cUrl, {
      headers: { "Accept": "application/json", "User-Agent": "Mozilla/5.0" }
    });
    if (r.ok) {
      const data = await r.json();
      for (const it of (data && Array.isArray(data.data) ? data.data : [])) {
        if (!it) continue;
        const cKey = String(it["0"] || "").trim();
        const code = cnyesToOutSym[cKey] || String(it["200010"] || "").trim();
        if (!code) continue;
        const last = Number(it["6"]);
        const prev = Number(it["21"] || 0);
        if (!Number.isFinite(last) || last <= 0) continue;
        const open = Number(it["19"]) > 0 ? Number(it["19"]) : last;
        const high = Number(it["12"]) > 0 ? Number(it["12"]) : last;
        const low = Number(it["13"]) > 0 ? Number(it["13"]) : last;
        const chg = Number.isFinite(Number(it["11"])) ? Number(it["11"]) : +(last - prev).toFixed(2);
        const pct = Number.isFinite(Number(it["56"])) ? Number(it["56"]) : (prev > 0 ? +(((last - prev) / prev) * 100).toFixed(2) : 0);
        const vol = Math.round(Number(it["800001"] || 0)) || 0;
        got.add(cKey);
        out.push({
          symbol: code, price: last, open, high, low, prevClose: prev,
          change: +chg.toFixed(2), changePercent: +pct.toFixed(2), volume: vol, source: "cnyes"
        });
      }
    }
  } catch (e) {}
  const missing = reqItems.filter(x => !got.has(x.cnyesSym)).map(x => x.raw);
  return { quotes: out, missing };
}

async function fetchTwseQuotes(rawSymbols) {
  // Primary: Cnyes batch quotes (~0.3s, reliable during peak hours, zero Fugle quota)
  const { quotes, missing } = await fetchCnyesQuotes(rawSymbols);
  if (!missing.length) return quotes;

  // Fallback: TWSE/TPEx MIS only for any symbols Cnyes missed (with 5s timeout guard)
  const parts = missing.slice(0, 25);
  const exCh = parts.map(p => (p.includes("_") ? p : `tse_${p}.tw|otc_${p}.tw`)).join("|");
  const url = `https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=${encodeURIComponent(exCh)}&json=1&delay=0`;
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 5000);
    const r = await fetch(url, {
      headers: { "User-Agent": "Mozilla/5.0", "Referer": "https://mis.twse.com.tw/stock/fibest.jsp" },
      signal: ctrl.signal
    });
    clearTimeout(timer);
    if (!r.ok) return quotes;
    const data = await r.json();
    for (const row of (data.msgArray || [])) {
      const code = String(row.c || "").trim();
      if (!code) continue;
      const prev = parseFloat(row.y || "0") || 0;
      const last = parseFloat(row.z && row.z !== "-" ? row.z : (row.y || "0")) || prev;
      const open = parseFloat(row.o && row.o !== "-" ? row.o : last) || last;
      const high = parseFloat(row.h && row.h !== "-" ? row.h : last) || last;
      const low = parseFloat(row.l && row.l !== "-" ? row.l : last) || last;
      const vol = parseInt(row.v || "0", 10) || 0;
      if (last <= 0) continue;
      const pct = prev > 0 ? ((last - prev) / prev) * 100 : 0;
      quotes.push({
        symbol: code, price: last, open, high, low, prevClose: prev,
        change: +(last - prev).toFixed(2), changePercent: +pct.toFixed(2), volume: vol, source: "twse"
      });
    }
  } catch (e) {}
  return quotes;
}


async function fetchYahooBars(rawSym, marketHint, kv, interval, range, kvPrefix, ttlSec) {
  const clean = String(rawSym || "").trim().toUpperCase();
  if (!clean) return [];
  const kvKey = `${kvPrefix}:${clean}`;
  if (kv) {
    try {
      const cached = await kv.get(kvKey);
      if (cached) {
        const parsed = JSON.parse(cached);
        if (Array.isArray(parsed) && parsed.length >= 6) return parsed;
      }
    } catch (e) {}
  }
  const idxMap = { TAIEX: "^TWII", IX0001: "^TWII", T00: "^TWII", "^TWII": "^TWII", TPEX: "^TWOII", IX0043: "^TWOII", O00: "^TWOII", "^TWOII": "^TWOII" };
  let candidates;
  if (idxMap[clean]) {
    candidates = [idxMap[clean]];
  } else if (clean.endsWith(".TW") || clean.endsWith(".TWO")) {
    candidates = [clean];
  } else {
    candidates = (marketHint === "櫃" || marketHint === "OTC") ? [`${clean}.TWO`, `${clean}.TW`] : [`${clean}.TW`, `${clean}.TWO`];
  }
  for (const yfSym of candidates) {
    try {
      const resp = await fetch(
        `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(yfSym)}?interval=${encodeURIComponent(interval)}&range=${encodeURIComponent(range)}`,
        { headers: { "User-Agent": "Mozilla/5.0" } }
      );
      if (!resp.ok) continue;
      const d = await resp.json();
      const res = d && d.chart && d.chart.result && d.chart.result[0];
      if (!res || !Array.isArray(res.timestamp) || !res.timestamp.length) continue;
      const q = (res.indicators && res.indicators.quote && res.indicators.quote[0]) || {};
      const opens = q.open || [], highs = q.high || [], lows = q.low || [], closes = q.close || [], vols = q.volume || [];
      const bars = [];
      for (let i = 0; i < res.timestamp.length; i++) {
        const ts = Number(res.timestamp[i] || 0);
        const c = Number(closes[i]);
        if (!ts || !isFinite(c) || c <= 0) continue;
        const tw = new Date(ts * 1000 + 8 * 3600000);
        const dtStr = `${tw.getUTCFullYear()}-${String(tw.getUTCMonth() + 1).padStart(2, "0")}-${String(tw.getUTCDate()).padStart(2, "0")} ${String(tw.getUTCHours()).padStart(2, "0")}:${String(tw.getUTCMinutes()).padStart(2, "0")}`;
        const o = isFinite(Number(opens[i])) && Number(opens[i]) > 0 ? Number(opens[i]) : c;
        const h = isFinite(Number(highs[i])) && Number(highs[i]) > 0 ? Number(highs[i]) : Math.max(o, c);
        const l = isFinite(Number(lows[i])) && Number(lows[i]) > 0 ? Number(lows[i]) : Math.min(o, c);
        const vShares = Math.max(0, Number(vols[i] || 0));
        const vLots = vShares >= 1000 ? Math.round(vShares / 1000) : Math.round(vShares);
        bars.push({ date: dtStr, open: +o.toFixed(2), high: +h.toFixed(2), low: +l.toFixed(2), close: +c.toFixed(2), volume: vLots });
      }
      if (bars.length >= 6) {
        if (kv) {
          try { await kv.put(kvKey, JSON.stringify(bars), { expirationTtl: ttlSec }); } catch (e) {}
        }
        return bars;
      }
    } catch (e) {}
  }
  return [];
}

async function fetchYahoo5m(rawSym, marketHint, kv) {
  return fetchYahooBars(rawSym, marketHint, kv, "5m", "60d", "yf5m60_v1", 3600);
}

async function fetchYahoo60m(rawSym, marketHint, kv) {
  return fetchYahooBars(rawSym, marketHint, kv, "60m", "2y", "yf60m2y_v1", 14400);
}

export default {
  async fetch(request, env) {
    const headers = corsHeaders(request, env);
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers });
    }
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    const apiKey = (env.FUGLE_API_KEY || "").trim();
    const kv = env.APP_KV || null;

    if (path === "/health") {
      return jsonResp({ ok: true, hasFugleKey: !!apiKey, hasKv: !!kv, hasGhPat: !!((env.GH_PAT || env.GITHUB_TOKEN || "").trim()), features: ["intraday_flow_kv_v1", "yahoo_5m_60d_60m_2y_v1", "cnyes_market_snapshot_v2", "cnyes_quotes_primary_v1", "cnyes_sparklines_v1", "cron_dispatcher_v2"] }, 200, headers);
    }

    // Cloud KV: Shared multi-user Watchlist
    if (path === "/kv/watchlist") {
      if (!kv) return jsonResp({ ok: false, error: "kv_not_bound" }, 501, headers);
      if (request.method === "GET") {
        const raw = await kv.get("watchlists_v1");
        return jsonResp({ ok: true, data: raw ? JSON.parse(raw) : null }, 200, headers);
      }
      if (request.method === "POST") {
        try {
          const body = await request.json();
          if (!body || typeof body !== "object") return jsonResp({ ok: false, error: "invalid_body" }, 400, headers);
          await kv.put("watchlists_v1", JSON.stringify(body));
          return jsonResp({ ok: true, ts: Date.now() }, 200, headers);
        } catch (e) {
          return jsonResp({ ok: false, error: "invalid_json" }, 400, headers);
        }
      }
      return jsonResp({ ok: false, error: "method_not_allowed" }, 405, headers);
    }

    // Cloud KV: Shared 暴竹K線 Simulator Leaderboard
    if (path === "/kv/sim_leaderboard") {
      if (!kv) return jsonResp({ ok: false, error: "kv_not_bound" }, 501, headers);
      if (request.method === "GET") {
        const raw = await kv.get("sim_lb_v1");
        const map = raw ? JSON.parse(raw) : {};
        const players = Object.values(map).sort((a, b) => Number(b.balance || 0) - Number(a.balance || 0));
        return jsonResp({ ok: true, players }, 200, headers);
      }
      if (request.method === "POST") {
        try {
          const p = await request.json();
          const id = String(p && p.id || "").trim();
          const name = String(p && p.name || "").trim().slice(0, 16);
          if (!id || !name) return jsonResp({ ok: false, error: "missing_id_or_name" }, 400, headers);
          const raw = await kv.get("sim_lb_v1");
          const map = raw ? JSON.parse(raw) : {};
          map[id] = {
            id, name,
            balance: Number(p.balance ?? 1000000),
            returnPct: Number(p.returnPct ?? 0),
            rounds: Number(p.rounds ?? 0),
            winRate: Number(p.winRate ?? 0),
            richCount: Number(p.richCount ?? 0),
            brokeCount: Number(p.brokeCount ?? 0),
            recent: Array.isArray(p.recent) ? p.recent.slice(0, 5) : [],
            updatedAt: Date.now()
          };
          await kv.put("sim_lb_v1", JSON.stringify(map));
          const players = Object.values(map).sort((a, b) => Number(b.balance || 0) - Number(a.balance || 0));
          return jsonResp({ ok: true, players }, 200, headers);
        } catch (e) {
          return jsonResp({ ok: false, error: "invalid_json" }, 400, headers);
        }
      }
      return jsonResp({ ok: false, error: "method_not_allowed" }, 405, headers);
    }

    if (path === "/twse") {
      const syms = url.searchParams.get("symbols") || "";
      if (!syms) return jsonResp({ error: "missing symbols" }, 400, headers);
      const quotes = await fetchTwseQuotes(syms);
      const srcTag = quotes.length && quotes.every(q => q.source === "cnyes") ? "cnyes" : (quotes.some(q => q.source === "cnyes") ? "cnyes+twse" : "twse");
      return jsonResp({ source: srcTag, quotes, ts: Date.now() }, 200, headers);
    }

    if (path === "/quote") {
      const syms = (url.searchParams.get("symbols") || "").split(",").map(s => s.trim()).filter(Boolean).slice(0, 15);
      if (!syms.length) return jsonResp({ error: "missing symbols" }, 400, headers);
      if (!apiKey) {
        const quotes = await fetchTwseQuotes(syms.join(","));
        return jsonResp({ source: "twse_fallback", quotes, ts: Date.now() }, 200, headers);
      }
      const quotes = [];
      for (const sym of syms) {
        try {
          const r = await fetch(`https://api.fugle.tw/marketdata/v1.0/stock/intraday/quote/${encodeURIComponent(sym)}`, {
            headers: { "X-API-KEY": apiKey }
          });
          if (!r.ok) continue;
          const d = await r.json();
          const prev = Number(d.previousClose || d.referencePrice || 0);
          const px = Number(d.lastPrice || d.closePrice || d.openPrice || prev || 0);
          if (!px) continue;
          quotes.push({
            symbol: sym, price: px,
            open: Number(d.openPrice || px), high: Number(d.highPrice || px), low: Number(d.lowPrice || px),
            prevClose: prev,
            change: Number(d.change != null ? d.change : (px - prev).toFixed(2)),
            changePercent: Number(d.changePercent != null ? d.changePercent : (prev ? ((px - prev) / prev * 100).toFixed(2) : 0)),
            volume: Number((d.total && d.total.tradeVolume) || 0),
            source: "fugle"
          });
        } catch (e) {}
      }
      if (!quotes.length) {
        const fb = await fetchTwseQuotes(syms.join(","));
        return jsonResp({ source: "twse_fallback", quotes: fb, ts: Date.now() }, 200, headers);
      }
      return jsonResp({ source: "fugle", quotes, ts: Date.now() }, 200, headers);
    }

    if (path === "/intraday_flow") {
      const rawSym = (url.searchParams.get("symbol") || "").trim();
      if (!rawSym) return jsonResp({ error: "missing symbol" }, 400, headers);
      if (!apiKey) return jsonResp({ source: "none", symbol: rawSym, intradayFlow: null, ts: Date.now() }, 200, headers);
      const flowRes = await fetchIncrementalIntradayFlow(rawSym, apiKey, kv, getTwTodayStr());
      return jsonResp({ source: "fugle", symbol: rawSym, ...flowRes, ts: Date.now() }, 200, headers);
    }

    if (path === "/history5m") {
      const rawSym = (url.searchParams.get("symbol") || "").trim();
      if (!rawSym) return jsonResp({ error: "missing symbol" }, 400, headers);
      const mktHint = url.searchParams.get("market") || "";
      const need60m = url.searchParams.get("need60m") === "1";
      const [bars5m, bars60m] = await Promise.all([
        fetchYahoo5m(rawSym, mktHint, kv),
        need60m ? fetchYahoo60m(rawSym, mktHint, kv) : Promise.resolve([])
      ]);
      return jsonResp({ source: "yahoo_60d_2y", symbol: rawSym, bars5m, bars60m, ts: Date.now() }, 200, headers);
    }

    if (path === "/history60m") {
      const rawSym = (url.searchParams.get("symbol") || "").trim();
      if (!rawSym) return jsonResp({ error: "missing symbol" }, 400, headers);
      const mktHint = url.searchParams.get("market") || "";
      const bars60m = await fetchYahoo60m(rawSym, mktHint, kv);
      return jsonResp({ source: "yahoo_60m_2y", symbol: rawSym, bars60m, ts: Date.now() }, 200, headers);
    }

    if (path === "/intraday") {
      const rawSym = (url.searchParams.get("symbol") || "").trim();
      if (!rawSym) return jsonResp({ error: "missing symbol" }, 400, headers);
      const idxMap = { TAIEX: "IX0001", t00: "IX0001", "^TWII": "IX0001", TPEX: "IX0043", o00: "IX0043", "^TWOII": "IX0043" };
      const sym = idxMap[rawSym] || idxMap[rawSym.toUpperCase()] || rawSym;
      if (!apiKey) {
        const quotes = await fetchTwseQuotes(rawSym);
        return jsonResp({ source: "twse_fallback", symbol: sym, quote: quotes[0] || null, candles: [], orderFlow: null, intradayFlow: null, ts: Date.now() }, 200, headers);
      }
      try {
        const cResp = await fetch(`https://api.fugle.tw/marketdata/v1.0/stock/intraday/candles/${encodeURIComponent(sym)}?timeframe=1`, {
          headers: { "X-API-KEY": apiKey }
        });
        const cData = cResp.ok ? await cResp.json() : {};
        const date = String(cData.date || "").slice(0, 10) || getTwTodayStr();
        const candles = (cData.data || []).map(x => [
          toTwHHMM(x.date),
          Number(x.close || x.open || 0),
          Number(x.volume || 0)
        ]).filter(x => x[0] && x[1] > 0).sort((a, b) => a[0].localeCompare(b[0]));

        const flowRes = await fetchIncrementalIntradayFlow(sym, apiKey, kv, date);
        const need5m = url.searchParams.get("need5m") === "1" || candles.length === 0;
        const need60m = url.searchParams.get("need60m") === "1";
        const mktHint = url.searchParams.get("market") || "";
        const [bars5m, bars60m] = await Promise.all([
          need5m ? fetchYahoo5m(rawSym, mktHint, kv) : Promise.resolve([]),
          need60m ? fetchYahoo60m(rawSym, mktHint, kv) : Promise.resolve([])
        ]);
        return jsonResp({
          source: "fugle",
          symbol: sym,
          date: (flowRes.intradayFlow && flowRes.intradayFlow.date) || date,
          candles,
          bars5m,
          bars60m,
          orderFlow: flowRes.orderFlow,
          intradayFlow: flowRes.intradayFlow,
          ts: Date.now()
        }, 200, headers);
      } catch (e) {
        return jsonResp({ error: "upstream_error", message: String(e) }, 502, headers);
      }
    }

        if (path === "/sparklines") {
      const rawSyms = (url.searchParams.get("symbols") || "").split(/[|,]/).map(s => s.trim().toUpperCase()).filter(Boolean);
      const codes = [...new Set(rawSyms)].slice(0, 30);
      if (!codes.length) return jsonResp({ ok: false, error: "missing symbols" }, 400, headers);
      const twNow = new Date(Date.now() + 8 * 60 * 60 * 1000);
      const twDate = twNow.toISOString().slice(0, 10);
      const hhmm = twNow.getUTCHours() * 60 + twNow.getUTCMinutes();
      const dow = twNow.getUTCDay();
      const inTrade = dow >= 1 && dow <= 5 && hhmm >= 8 * 60 + 55 && hhmm <= 13 * 60 + 40;
      const ttlSec = inTrade ? 60 : 300;
      const cacheKey = `sparks_v1:${twDate}:${codes.join(",")}`;
      if (kv && url.searchParams.get("force") !== "1") {
        try {
          const cached = await kv.get(cacheKey);
          if (cached) {
            return new Response(cached, {
              status: 200,
              headers: { ...headers, "Content-Type": "application/json; charset=utf-8", "X-Cache": "HIT" }
            });
          }
        } catch (_) {}
      }
      const nowSec = Math.floor(Date.now() / 1000);
      const fromSec = nowSec - 86400 * 4;
      const cnyesHeaders = { "Accept": "application/json", "User-Agent": "Mozilla/5.0" };
      const results = await Promise.all(codes.map(async code => {
        try {
          const cSym = (code === "TAIEX" || code === "T00") ? "TWS:TSE01:INDEX"
            : ((code === "TPEX" || code === "O00") ? "TWS:OTC01:INDEX" : `TWS:${code}:STOCK`);
          const r = await fetch(`https://ws.api.cnyes.com/ws/api/v1/charting/history?symbol=${encodeURIComponent(cSym)}&resolution=1&from=${fromSec}&to=${nowSec}`, { headers: cnyesHeaders });
          if (!r.ok) return [code, null];
          const j = await r.json();
          const d = j && j.data;
          if (!d || !Array.isArray(d.t) || !Array.isArray(d.c) || !d.t.length) return [code, null];
          // Find the latest trading date present in timestamps (Asia/Taipei)
          let latestDate = "";
          const pairs = [];
          for (let i = 0; i < d.t.length; i++) {
            const ts = Number(d.t[i]), c = Number(d.c[i]);
            if (!Number.isFinite(ts) || !Number.isFinite(c) || c <= 0) continue;
            const dt = new Date(ts * 1000 + 8 * 3600000);
            const ds = dt.toISOString().slice(0, 10);
            if (ds > latestDate) latestDate = ds;
            const m = dt.getUTCHours() * 60 + dt.getUTCMinutes() - 540; // minutes since 09:00
            pairs.push([ds, Math.max(0, Math.min(270, m)), Math.round(c * 100) / 100]);
          }
          if (!latestDate) return [code, null];
          const dayPts = pairs.filter(p => p[0] === latestDate).sort((a, b) => a[1] - b[1]);
          // Downsample slightly if > 90 points to keep payload tiny while preserving shape
          const step = dayPts.length > 90 ? Math.ceil(dayPts.length / 90) : 1;
          const pts = [];
          for (let i = 0; i < dayPts.length; i += step) pts.push([dayPts[i][1], dayPts[i][2]]);
          if (dayPts.length && pts[pts.length - 1][0] !== dayPts[dayPts.length - 1][1]) {
            const last = dayPts[dayPts.length - 1];
            pts.push([last[1], last[2]]);
          }
          const prevClose = Number((d.quote && d.quote["21"]) || 0);
          return [code, { date: latestDate, prevClose: prevClose > 0 ? prevClose : 0, pts }];
        } catch (_) {
          return [code, null];
        }
      }));
      const sparklines = {};
      for (const [code, val] of results) {
        if (val && val.pts && val.pts.length) sparklines[code] = val;
      }
      const outStr = JSON.stringify({ ok: true, date: twDate, sparklines, ts: Date.now() });
      if (kv && Object.keys(sparklines).length) {
        try { await kv.put(cacheKey, outStr, { expirationTtl: ttlSec }); } catch (_) {}
      }
      return new Response(outStr, {
        status: 200,
        headers: { ...headers, "Content-Type": "application/json; charset=utf-8", "X-Cache": "MISS" }
      });
    }

    if (path === "/market_snapshot") {
      const force = url.searchParams.get("force") === "1";
      const twNow = new Date(Date.now() + 8 * 60 * 60 * 1000);
      const twDate = twNow.toISOString().slice(0, 10);
      const twTime = twNow.toISOString().slice(11, 16);
      const twUpdatedAt = twNow.toISOString().slice(0, 19).replace("T", " ");
      const hhmm = twNow.getUTCHours() * 60 + twNow.getUTCMinutes();
      const dow = twNow.getUTCDay();
      const inTrade = dow >= 1 && dow <= 5 && hhmm >= 8 * 60 + 55 && hhmm <= 13 * 60 + 40;
      const ttlSec = inTrade ? 60 : 300;
      const cacheKey = "market_snapshot_v3";
      if (kv && !force) {
        try {
          const cached = await kv.get(cacheKey);
          if (cached) {
            return new Response(cached, {
              status: 200,
              headers: { ...headers, "Content-Type": "application/json; charset=utf-8", "X-Cache": "HIT" }
            });
          }
        } catch (_) {}
      }
      try {
        // 1) Load stock universe codes (cached 12h in KV)
        let codes = null;
        if (kv) {
          try {
            const rawU = await kv.get("universe_codes_v1");
            if (rawU) codes = JSON.parse(rawU);
          } catch (_) {}
        }
        if (!Array.isArray(codes) || codes.length < 100) {
          const idxResp = await fetch("https://arthol-ryan.github.io/tw-tdx-app/data/index.json", {
            headers: { "Accept": "application/json" }
          });
          if (!idxResp.ok) return jsonResp({ ok: false, error: "index_fetch_failed", status: idxResp.status }, 502, headers);
          const idxData = await idxResp.json();
          const items = Array.isArray(idxData) ? idxData : (idxData.stocks || idxData.items || Object.values(idxData));
          const seen = new Set();
          codes = [];
          for (const it of items) {
            if (!it || typeof it !== "object") continue;
            const c = String(it.code || it.symbol || "").trim();
            if (!c || !/^[0-9]{4,6}[A-Z]?$/.test(c) || seen.has(c)) continue;
            seen.add(c);
            codes.push(c);
          }
          if (kv && codes.length >= 100) {
            try { await kv.put("universe_codes_v1", JSON.stringify(codes), { expirationTtl: 43200 }); } catch (_) {}
          }
        }

        // 2) Fetch official TSE+OTC index turnover + full-market batches from Cnyes in parallel (~15 subrequests, <1.5s)
        const cnyesHeaders = { "Accept": "application/json", "User-Agent": "Mozilla/5.0" };
        const BATCH = 180;
        const chunks = [];
        for (let i = 0; i < codes.length; i += BATCH) {
          chunks.push(codes.slice(i, i + BATCH));
        }

        const idxPromise = fetch("https://ws.api.cnyes.com/ws/api/v1/quote/quotes/TWS:TSE01:INDEX,TWS:OTC01:INDEX", { headers: cnyesHeaders })
          .then(r => r.ok ? r.json() : null).catch(() => null);

        const batchPromises = chunks.map(ch => {
          const syms = ch.map(c => `TWS:${c}:STOCK`).join(",");
          return fetch(`https://ws.api.cnyes.com/ws/api/v1/quote/quotes/${syms}`, { headers: cnyesHeaders })
            .then(r => r.ok ? r.json() : null).catch(() => null);
        });

        const [idxQuoteRes, ...batchResults] = await Promise.all([idxPromise, ...batchPromises]);

        let idxTotalVal = 0;
        let latestTsSec = 0;
        if (idxQuoteRes && Array.isArray(idxQuoteRes.data)) {
          for (const ix of idxQuoteRes.data) {
            const v = Number(ix["200067"] || 0);
            if (Number.isFinite(v) && v > 0) idxTotalVal += v;
            const ts = Number(ix["200007"] || 0);
            if (Number.isFinite(ts) && ts > latestTsSec) latestTsSec = ts;
          }
        }

        const buckets = [
          { lbl: "漲停", type: "u", cnt: 0 },
          { lbl: ">7%",  type: "u", cnt: 0 },
          { lbl: "5-7",  type: "u", cnt: 0 },
          { lbl: "3-5",  type: "u", cnt: 0 },
          { lbl: "0-3",  type: "u", cnt: 0 },
          { lbl: "平",   type: "f", cnt: 0 },
          { lbl: "0-3",  type: "d", cnt: 0 },
          { lbl: "3-5",  type: "d", cnt: 0 },
          { lbl: "5-7",  type: "d", cnt: 0 },
          { lbl: ">7%",  type: "d", cnt: 0 },
          { lbl: "跌停", type: "d", cnt: 0 }
        ];
        let up = 0, down = 0, flat = 0, limitUp = 0, limitDown = 0, luStockCnt = 0, touchedLuCnt = 0;
        let sumStockVal = 0;
        const limitUpList = [];
        const limitDownList = [];
        const quotes = {};

        for (const res of batchResults) {
          if (!res || !Array.isArray(res.data)) continue;
          for (const it of res.data) {
            if (!it) continue;
            const code = String(it["200010"] || "").trim();
            if (!code) continue;
            const price = Number(it["6"]);
            const prev = Number(it["21"]);
            let pct = Number(it["56"]);
            if (!Number.isFinite(price) || price <= 0) continue;
            if (!Number.isFinite(pct) && Number.isFinite(prev) && prev > 0) {
              pct = ((price - prev) / prev) * 100;
            }
            if (!Number.isFinite(pct)) continue;
            const tv = Number(it["200067"] || 0);
            if (Number.isFinite(tv) && tv > 0) sumStockVal += tv;
            const ts = Number(it["200007"] || 0);
            if (Number.isFinite(ts) && ts > latestTsSec) latestTsSec = ts;

            const pRound = Math.round(price * 100) / 100;
            const pctRound = Math.round(pct * 100) / 100;
            quotes[code] = [pRound, pctRound];

            if (!code.startsWith("00")) {
              const hi = Number(it["12"]);
              const hiPct = (Number.isFinite(hi) && hi > 0 && Number.isFinite(prev) && prev > 0)
                ? ((hi - prev) / prev) * 100
                : pct;
              if (pct >= 9.5) { luStockCnt++; touchedLuCnt++; }
              else if (hiPct >= 9.5) { touchedLuCnt++; }
            }

            let bi = 5;
            if (pct >= 9.5) {
              bi = 0; up++; limitUp++;
              limitUpList.push({ code, name: String(it["200009"] || code), price: pRound, changePercent: pctRound });
            } else if (pct >= 7) { bi = 1; up++; }
            else if (pct >= 5) { bi = 2; up++; }
            else if (pct >= 3) { bi = 3; up++; }
            else if (pct > 0.001) { bi = 4; up++; }
            else if (pct >= -0.001) { bi = 5; flat++; }
            else if (pct > -3) { bi = 6; down++; }
            else if (pct > -5) { bi = 7; down++; }
            else if (pct > -7) { bi = 8; down++; }
            else if (pct > -9.5) { bi = 9; down++; }
            else {
              bi = 10; down++; limitDown++;
              limitDownList.push({ code, name: String(it["200009"] || code), price: pRound, changePercent: pctRound });
            }
            buckets[bi].cnt++;
          }
        }
        limitUpList.sort((a, b) => b.changePercent - a.changePercent);
        limitDownList.sort((a, b) => a.changePercent - b.changePercent);
        const total = up + down + flat;
        const snapDate = latestTsSec > 1700000000
          ? new Date(latestTsSec * 1000 + 8 * 60 * 60 * 1000).toISOString().slice(0, 10)
          : twDate;
        const totalValueYi = Math.round((idxTotalVal > 0 ? idxTotalVal : sumStockVal) / 1e8);
        const payload = {
          ok: total > 0,
          date: snapDate,
          time: twTime,
          updatedAt: twUpdatedAt,
          source: "cnyes_market_snapshot",
          totalValueYi,
          breadth: { total, up, down, flat, limitUp, limitDown },
          limitUpLive: {
            luCnt: luStockCnt,
            touchedCnt: touchedLuCnt,
            sealRate: touchedLuCnt > 0 ? Math.round((luStockCnt / touchedLuCnt) * 10000) / 100 : (luStockCnt > 0 ? 100 : 0)
          },
          buckets,
          limitUpList: limitUpList.slice(0, 120),
          limitDownList: limitDownList.slice(0, 120),
          quotes
        };
        const outStr = JSON.stringify(payload);
        if (kv && total > 0) {
          try { await kv.put(cacheKey, outStr, { expirationTtl: ttlSec }); } catch (_) {}
        }
        return new Response(outStr, {
          status: total > 0 ? 200 : 502,
          headers: { ...headers, "Content-Type": "application/json; charset=utf-8", "X-Cache": "MISS" }
        });
      } catch (e) {
        return jsonResp({ ok: false, error: "market_snapshot_exception", message: String(e) }, 502, headers);
      }
    }

    return jsonResp({ error: "not_found", endpoints: ["/health", "/quote", "/intraday", "/intraday_flow", "/twse", "/market_snapshot", "/sparklines", "/kv/watchlist", "/kv/sim_leaderboard"] }, 404, headers);
  },

  async scheduled(event, env, ctx) {
    const ghToken = (env.GH_PAT || env.GITHUB_TOKEN || "").trim();
    if (!ghToken) {
      console.warn("scheduled: missing GH_PAT / GITHUB_TOKEN secret; skipping dispatch");
      return;
    }

    const cron = String((event && event.cron) || "").trim().toUpperCase();
    const twNow = new Date(Date.now() + 8 * 60 * 60 * 1000);
    const dow = twNow.getUTCDay(); // 0=Sun .. 6=Sat (Asia/Taipei)
    const hh = twNow.getUTCHours();
    const mm = twNow.getUTCMinutes();
    const hhmm = hh * 60 + mm;

    let workflow = "";
    let inputs = null;

    if (cron === "*/15 1-5 * * MON-FRI" || (!cron && dow >= 1 && dow <= 5 && hhmm >= 9 * 60 && hhmm <= 13 * 60 + 35)) {
      if (dow < 1 || dow > 5 || hhmm < 9 * 60 || hhmm > 13 * 60 + 35) return;
      workflow = "intraday_snapshot.yml";
    } else if (cron === "35,55 9 * * MON-FRI") {
      if (mm >= 45) {
        workflow = "sync_shioaji.yml";
        inputs = { safe_mb: "25" };
      } else {
        workflow = "daily_update.yml";
        inputs = { batch_limit: "300" };
      }
    } else if (cron === "30 13 * * MON-FRI") {
      workflow = "daily_update.yml";
      inputs = { batch_limit: "300" };
    } else if (cron === "0 1 * * SAT") {
      workflow = "sync_tdcc_weekly.yml";
      inputs = { force: "1", backfill_gaps: "0" };
    } else if (cron === "30 11 * * SUN") {
      workflow = "sync_subsectors.yml";
    } else {
      console.log("scheduled: unrecognized cron, skipping:", cron, { dow, hh, mm });
      return;
    }

    const payload = inputs ? { ref: "main", inputs } : { ref: "main" };
    const task = fetch(
      `https://api.github.com/repos/Arthol-Ryan/tw-tdx-app/actions/workflows/${workflow}/dispatches`,
      {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${ghToken}`,
          "Accept": "application/vnd.github+json",
          "Content-Type": "application/json",
          "User-Agent": "tw-tdx-fugle-cron/2.0",
          "X-GitHub-Api-Version": "2022-11-28"
        },
        body: JSON.stringify(payload)
      }
    ).then(async (resp) => {
      if (!resp.ok) {
        const body = await resp.text().catch(() => "");
        console.error(`scheduled: ${workflow} dispatch failed`, resp.status, body.slice(0, 300));
      } else {
        console.log(`scheduled: ${workflow} dispatched OK (cron=${cron})`, resp.status);
      }
    }).catch((err) => {
      console.error(`scheduled: ${workflow} dispatch error`, String(err));
    });

    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(task);
    } else {
      await task;
    }
  }
};
