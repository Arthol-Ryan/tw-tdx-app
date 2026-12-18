/**
 * Taiwan Stock Live Intraday Proxy + Optional Cloud KV Sync (Cloudflare Worker + Fugle API)
 *
 * Bindings (Cloudflare Dashboard -> Worker -> Settings):
 * - Secret: `FUGLE_API_KEY` (required for /intraday 1m candles & Fugle quotes)
 * - Optional Var: `ALLOWED_ORIGIN` (defaults to "https://arthol-ryan.github.io")
 * - Optional KV Binding: `APP_KV` (for shared multi-user watchlist & simulator leaderboard)
 *
 * Endpoints:
 * - GET  /health
 * - GET  /quote?symbols=2330,3006,5410
 * - GET  /intraday?symbol=2330 (maps TAIEX/t00 -> IX0001, TPEX/o00 -> IX0043)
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

async function fetchTwseQuotes(rawSymbols) {
  const parts = rawSymbols.split(",").map(s => s.trim()).filter(Boolean).slice(0, 25);
  const exCh = parts.map(p => (p.includes("_") ? p : `tse_${p}.tw|otc_${p}.tw`)).join("|");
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
      symbol: code, price: last, open, high, low, prevClose: prev,
      change: +(last - prev).toFixed(2), changePercent: +pct.toFixed(2), volume: vol, source: "twse"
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
    const kv = env.APP_KV || null;

    if (path === "/health") {
      return jsonResp({ ok: true, hasFugleKey: !!apiKey, hasKv: !!kv }, 200, headers);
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
          await kv.put("watchlists_v1", JSON.stringify(body));
          return jsonResp({ ok: true, updatedAt: Date.now() }, 200, headers);
        } catch (e) {
          return jsonResp({ ok: false, error: "invalid_json" }, 400, headers);
        }
      }
      return jsonResp({ ok: false, error: "method_not_allowed" }, 405, headers);
    }

    // Cloud KV: Shared multi-user Simulator PK Leaderboard (upsert per player)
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
      return jsonResp({ source: "twse", quotes, ts: Date.now() }, 200, headers);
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

    if (path === "/intraday") {
      const rawSym = (url.searchParams.get("symbol") || "").trim();
      if (!rawSym) return jsonResp({ error: "missing symbol" }, 400, headers);
      const idxMap = { TAIEX: "IX0001", t00: "IX0001", "^TWII": "IX0001", TPEX: "IX0043", o00: "IX0043", "^TWOII": "IX0043" };
      const sym = idxMap[rawSym] || idxMap[rawSym.toUpperCase()] || rawSym;
      if (!apiKey) {
        const quotes = await fetchTwseQuotes(rawSym);
        return jsonResp({ source: "twse_fallback", symbol: sym, quote: quotes[0] || null, candles: [], orderFlow: null, ts: Date.now() }, 200, headers);
      }
      try {
        const [cResp, tResp] = await Promise.all([
          fetch(`https://api.fugle.tw/marketdata/v1.0/stock/intraday/candles/${encodeURIComponent(sym)}?timeframe=1`, { headers: { "X-API-KEY": apiKey } }),
          fetch(`https://api.fugle.tw/marketdata/v1.0/stock/intraday/trades/${encodeURIComponent(sym)}?limit=500`, { headers: { "X-API-KEY": apiKey } })
        ]);
        const cData = cResp.ok ? await cResp.json() : {};
        const tData = tResp.ok ? await tResp.json() : {};
        const date = String(cData.date || tData.date || "").slice(0, 10);
        const candles = (cData.data || []).map(x => [
          toTwHHMM(x.date),
          Number(x.close || x.open || 0),
          Number(x.volume || 0)
        ]).filter(x => x[0] && x[1] > 0).sort((a, b) => a[0].localeCompare(b[0]));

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

    return jsonResp({ error: "not_found", endpoints: ["/health", "/quote", "/intraday", "/twse", "/kv/watchlist", "/kv/sim_leaderboard"] }, 404, headers);
  }
};
