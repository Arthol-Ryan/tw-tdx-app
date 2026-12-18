/**
 * Taiwan Stock Live Intraday Proxy (Cloudflare Worker + Fugle MarketData API)
 *
 * Security:
 * - Stores NO secrets in source code. Reads Fugle key strictly from `env.FUGLE_API_KEY`.
 * - Optional `env.ALLOWED_ORIGIN` (defaults to "https://arthol-ryan.github.io").
 *
 * Endpoints:
 * - GET /quote?symbols=2330,3006,5410
 * - GET /intraday?symbol=2330
 * - GET /twse?symbols=tse_2330.tw,otc_5410.tw
 * - GET /health
 */

function corsHeaders(request, env) {
  const allowed = (env.ALLOWED_ORIGIN || "https://arthol-ryan.github.io").trim();
  const origin = request.headers.get("Origin") || "";
  const allowOrigin = allowed === "*" ? "*" : (origin === allowed || origin.startsWith("http://localhost") ? origin : allowed);
  return {
    "Access-Control-Allow-Origin": allowOrigin,
    "Access-Control-Allow-Methods": "GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "public, max-age=5"
  };
}

function jsonResp(data, status, headers) {
  return new Response(JSON.stringify(data), { status, headers });
}

async function fetchTwseQuotes(rawSymbols) {
  // Accept either "2330,5410" or "tse_2330.tw,otc_5410.tw"
  const parts = rawSymbols.split(",").map(s => s.trim()).filter(Boolean).slice(0, 25);
  const exCh = parts.map(p => {
    if (p.includes("_")) return p;
    return `tse_${p}.tw|otc_${p}.tw`;
  }).join("|");
  const url = `https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=${encodeURIComponent(exCh)}&json=1&delay=0`;
  const r = await fetch(url, {
    headers: { "User-Agent": "Mozilla/5.0", "Referer": "https://mis.twse.com.tw/stock/fibest.jsp" }
  });
  if (!r.ok) return [];
  const data = await r.json();
  const out = [];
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
    out.push({
      symbol: code,
      price: last,
      open,
      high,
      low,
      prevClose: prev,
      change: +(last - prev).toFixed(2),
      changePercent: +pct.toFixed(2),
      volume: vol,
      source: "twse"
    });
  }
  return out;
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

    if (path === "/health") {
      return jsonResp({ ok: true, hasFugleKey: !!apiKey }, 200, headers);
    }

    if (path === "/twse") {
      const syms = url.searchParams.get("symbols") || "";
      if (!syms) return jsonResp({ error: "missing symbols" }, 400, headers);
      const quotes = await fetchTwseQuotes(syms);
      return jsonResp({ source: "twse", quotes, ts: Date.now() }, 200, headers);
    }

    if (path === "/quote") {
      const syms = (url.searchParams.get("symbols") || "").split(",").map(s => s.trim()).filter(Boolean).slice(0, 15);
      if (!syms.length) return jsonResp({ error: "missing symbols" }, 400, headers);

      // If no Fugle key configured, fall back seamlessly to free TWSE MIS API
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
            symbol: sym,
            price: px,
            open: Number(d.openPrice || px),
            high: Number(d.highPrice || px),
            low: Number(d.lowPrice || px),
            prevClose: prev,
            change: Number(d.change != null ? d.change : (px - prev).toFixed(2)),
            changePercent: Number(d.changePercent != null ? d.changePercent : (prev ? ((px - prev) / prev * 100).toFixed(2) : 0)),
            volume: Number((d.total && d.total.tradeVolume) || 0),
            source: "fugle"
          });
        } catch (e) {
          // Skip individual symbol failure
        }
      }
      if (!quotes.length) {
        const fb = await fetchTwseQuotes(syms.join(","));
        return jsonResp({ source: "twse_fallback", quotes: fb, ts: Date.now() }, 200, headers);
      }
      return jsonResp({ source: "fugle", quotes, ts: Date.now() }, 200, headers);
    }

    if (path === "/intraday") {
      const rawSym = (url.searchParams.get("symbol") || "").trim();
      const idxMap = { TAIEX: "IX0001", t00: "IX0001", "^TWII": "IX0001", TPEX: "IX0043", o00: "IX0043", "^TWOII": "IX0043" };
      const sym = idxMap[rawSym] || idxMap[rawSym.toUpperCase()] || rawSym;
      if (!sym) return jsonResp({ error: "missing symbol" }, 400, headers);
      if (!apiKey) {
        const quotes = await fetchTwseQuotes(sym);
        return jsonResp({ source: "twse_fallback", symbol: sym, quote: quotes[0] || null, candles: [], orderFlow: null, ts: Date.now() }, 200, headers);
      }
      try {
        const [cResp, tResp] = await Promise.all([
          fetch(`https://api.fugle.tw/marketdata/v1.0/stock/intraday/candles/${encodeURIComponent(sym)}?timeframe=1`, { headers: { "X-API-KEY": apiKey } }),
          fetch(`https://api.fugle.tw/marketdata/v1.0/stock/intraday/trades/${encodeURIComponent(sym)}?limit=500`, { headers: { "X-API-KEY": apiKey } })
        ]);
        const cData = cResp.ok ? await cResp.json() : {};
        const tData = tResp.ok ? await tResp.json() : {};
        const toTwHHMM = (isoStr) => {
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
        };
        const date = String(cData.date || tData.date || "").slice(0, 10);
        const candles = (cData.data || []).map(x => [
          toTwHHMM(x.date),
          Number(x.close || x.open || 0),
          Number(x.volume || 0)
        ]).filter(x => x[0] && x[1] > 0).sort((a, b) => a[0].localeCompare(b[0]));

        // Order flow classified by single-trade amount (NTD): >=300w XL, >=100w L, >=30w M, <30w S
        const of = { outer: 0, inner: 0, xlBuy: 0, xlSell: 0, lBuy: 0, lSell: 0, mBuy: 0, mSell: 0, sBuy: 0, sSell: 0 };
        let prevP = null, lastSide = 1;
        for (const row of (tData.data || []).slice().reverse()) {
          const p = Number(row.price || 0);
          const sz = Number(row.size || row.volume || 0);
          if (p <= 0 || sz <= 0) continue;
          const lots = sz >= 1000 && row.volume && !row.size ? sz / 1000 : sz;
          let side = lastSide;
          if (row.ask != null && p >= Number(row.ask)) side = 1;
          else if (row.bid != null && p <= Number(row.bid)) side = -1;
          else if (prevP !== null) side = p > prevP ? 1 : (p < prevP ? -1 : lastSide);
          prevP = p; lastSide = side;
          const amtWan = (p * lots) / 10;
          if (side >= 0) {
            of.outer += lots;
            if (amtWan >= 300) of.xlBuy += lots;
            else if (amtWan >= 100) of.lBuy += lots;
            else if (amtWan >= 30) of.mBuy += lots;
            else of.sBuy += lots;
          } else {
            of.inner += lots;
            if (amtWan >= 300) of.xlSell += lots;
            else if (amtWan >= 100) of.lSell += lots;
            else if (amtWan >= 30) of.mSell += lots;
            else of.sSell += lots;
          }
        }
        return jsonResp({ source: "fugle", symbol: sym, date, candles, orderFlow: of, ts: Date.now() }, 200, headers);
      } catch (e) {
        return jsonResp({ error: "upstream_error", message: String(e) }, 502, headers);
      }
    }

    return jsonResp({ error: "not_found", endpoints: ["/health", "/quote?symbols=2330", "/intraday?symbol=2330", "/twse?symbols=2330"] }, 404, headers);
  }
};
