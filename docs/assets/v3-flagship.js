/**
 * V3 Dual-Flagship Dashboard Enhancer (方案A 穩健旗艦 + 方案B SL8 進攻旗艦 + A+B 共振 + 細分族群 L2 資金流)
 * Loaded right after app-core.min.js to enhance #simV2View without mutating minified bundle.
 */
(function () {
  function fmtSigned(v, dec) {
    const n = Number(v);
    if (!Number.isFinite(n)) return "-";
    return (n >= 0 ? "+" : "") + n.toFixed(dec);
  }

  function renderV3MacroShieldAndSectors(d) {
    const shieldEl = document.getElementById("v3MacroShieldBar");
    const secEl = document.getElementById("v3SectorFlowBar");
    const ms = d && d.macro_shield;
    if (shieldEl && ms) {
      const aOpen = !!ms.plan_a_open;
      const bOpen = !!ms.plan_b_open;
      const tc = Number(ms.taiex_close || 0);
      const e36 = Number(ms.taiex_ema36 || 0);
      const m60 = Number(ms.taiex_ma60 || 0);
      const br = Number(ms.breadth_pct || 0);
      const mkBox = (title, open, cond1, ok1, cond2, ok2, slTxt) => `
        <div style="background:${open ? "rgba(34,197,94,0.09)" : "rgba(239,68,68,0.10)"};border:1px solid ${open ? "rgba(34,197,94,0.36)" : "rgba(239,68,68,0.36)"};border-radius:8px;padding:6px 8px;display:flex;flex-direction:column;gap:3px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;">
            <span style="font-size:0.71rem;font-weight:800;color:#fff;">${title}</span>
            <span style="font-size:0.62rem;font-weight:800;color:${open ? "#86efac" : "#fca5a5"};">${open ? "🟢 開倉綠燈" : "🔴 護盾鎖定"}</span>
          </div>
          <div style="font-size:0.62rem;color:#cbd5e1;display:flex;flex-direction:column;gap:1px;">
            <span>${ok1 ? "✅" : "❌"} ${cond1}</span>
            <span>${ok2 ? "✅" : "❌"} ${cond2} · <b style="color:#fde047;">${slTxt}</b></span>
          </div>
        </div>`;
      shieldEl.innerHTML =
        mkBox(
          "🏆 方案A・V3穩健",
          aOpen,
          `加權 ${tc.toLocaleString()} ${ms.taiex_above_ema36 ? "≥" : "<"} EMA36(${e36.toLocaleString()})`,
          !!ms.taiex_above_ema36,
          `寬度 ${br.toFixed(1)}% (≥50%)`,
          br >= 50,
          "硬停損-12%"
        ) +
        mkBox(
          "🔥 方案B・SL8進攻",
          bOpen,
          `加權 ${tc.toLocaleString()} ${ms.taiex_above_ma60 ? "≥" : "<"} MA60(${m60.toLocaleString()})`,
          !!ms.taiex_above_ma60,
          `寬度 ${br.toFixed(1)}% (≥45%)`,
          br >= 45,
          "硬停損-8%"
        );
    }

    if (secEl) {
      const tops = (d && Array.isArray(d.sector_flow_top10) ? d.sector_flow_top10 : []).slice(0, 6);
      if (!tops.length) {
        secEl.style.display = "none";
      } else {
        secEl.style.display = "flex";
        secEl.innerHTML = `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
            <span style="font-size:0.7rem;font-weight:800;color:#7dd3fc;">🔥 V3 細分族群 L2 吸金 Top 6（5日大單淨流）</span>
            <span style="font-size:0.6rem;color:#94a3b8;">點族群看龍頭</span>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:5px;">
            ${tops
              .map((sec) => {
                const lead = sec.leaders && sec.leaders[0] ? sec.leaders[0] : null;
                const leadTxt = lead ? `${lead.code}${lead.name}` : "";
                return `<button type="button" class="v3-sec-pill" data-code="${lead ? lead.code : ""}" data-name="${lead ? lead.name : ""}" data-sec="${sec.name}"
                  style="border:1px solid rgba(56,189,248,0.34);background:rgba(15,23,42,0.72);color:#e2e8f0;border-radius:999px;padding:3px 8px;font-size:0.63rem;cursor:pointer;display:inline-flex;align-items:center;gap:4px;">
                  <b style="color:#fff;">${sec.name}</b>
                  <span style="color:#f87171;font-weight:800;">+${Number(sec.flow5_pct || 0).toFixed(1)}%</span>
                  ${leadTxt ? `<span style="color:#94a3b8;font-size:0.59rem;">(${leadTxt})</span>` : ""}
                </button>`;
              })
              .join("")}
          </div>`;
        secEl.querySelectorAll(".v3-sec-pill").forEach((btn) => {
          btn.addEventListener("click", () => {
            const cd = btn.dataset.code;
            if (cd && typeof selectStock === "function") {
              selectStock(cd);
              if (typeof switchTab === "function") switchTab("panelChart");
              if (typeof showToast === "function") {
                showToast(`已切換至「${btn.dataset.sec}」吸金龍頭：${cd} ${btn.dataset.name || ""}`);
              }
            }
          });
        });
      }
    }
  }

  function renderV3Verified6YrCard(d) {
    const box = document.getElementById("v3Verified6YrCard");
    if (!box) return;
    const vf = d && d.v3_flagships;
    if (!vf || !vf.plan_a || !vf.plan_b) {
      box.style.display = "none";
      return;
    }
    box.style.display = "flex";
    const pa = vf.plan_a;
    const pb = vf.plan_b;
    const bm = vf.bench_0050 || { tot_ret: 315.9, cagr: 25.5, max_dd: 34.0, calmar: 0.75 };
    const mode = (window._v2State && window._v2State.mode) || "conc4";
    const isA = mode === "conc4";

    const mkYrStrip = (arr) =>
      (arr || [])
        .map((y) => {
          const pos = Number(y.ret) >= 0;
          return `<span style="font-size:0.58rem;padding:1px 4px;border-radius:4px;background:${pos ? "rgba(242,54,69,0.16)" : "rgba(34,197,94,0.16)"};color:${pos ? "#fca5a5" : "#86efac"};font-variant-numeric:tabular-nums;">${String(y.y).slice(2)}:${pos ? "+" : ""}${y.ret}%</span>`;
        })
        .join("");

    box.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;">
        <span style="font-size:0.78rem;font-weight:800;color:#fde047;">🏅 6.3 年 FinMind Pro 全市場驗證戰績（${vf.period}）</span>
        <span style="font-size:0.61rem;color:#94a3b8;">${vf.universe_stocks}檔 · ${vf.trading_days}日 · 含0.58%成本</span>
      </div>
      <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;">
        <div style="background:${isA ? "rgba(56,189,248,0.12)" : "rgba(15,23,42,0.55)"};border:1px solid ${isA ? "rgba(56,189,248,0.52)" : "rgba(148,163,184,0.2)"};border-radius:8px;padding:7px 8px;display:flex;flex-direction:column;gap:4px;">
          <div style="font-size:0.71rem;font-weight:800;color:#7dd3fc;">${pa.name}</div>
          <div style="font-size:0.65rem;color:#f8fafc;">年化 <b style="color:#f87171;">${pa.cagr}%</b> · 回撤 <b style="color:#38bdf8;">-${pa.max_dd}%</b> · Calmar <b style="color:#86efac;">${pa.calmar}</b></div>
          <div style="font-size:0.63rem;color:#cbd5e1;">總報酬 <b>+${pa.tot_ret.toLocaleString()}%</b> · OOS(25-26) <b style="color:#fde047;">+${pa.oos_ret}%</b></div>
          <div style="font-size:0.6rem;color:#94a3b8;">${pa.trades}筆 · 勝率${pa.win_rate}% · PF ${pa.pf} · 均抱${pa.avg_hold}天</div>
          <div style="display:flex;flex-wrap:wrap;gap:3px;margin-top:1px;">${mkYrStrip(pa.yearly)}</div>
        </div>
        <div style="background:${!isA ? "rgba(249,115,22,0.13)" : "rgba(15,23,42,0.55)"};border:1px solid ${!isA ? "rgba(249,115,22,0.55)" : "rgba(148,163,184,0.2)"};border-radius:8px;padding:7px 8px;display:flex;flex-direction:column;gap:4px;">
          <div style="font-size:0.71rem;font-weight:800;color:#fdba74;">${pb.name}</div>
          <div style="font-size:0.65rem;color:#f8fafc;">年化 <b style="color:#f87171;">${pb.cagr}%</b> · 回撤 <b style="color:#38bdf8;">-${pb.max_dd}%</b> · Calmar <b style="color:#86efac;">${pb.calmar}</b></div>
          <div style="font-size:0.63rem;color:#cbd5e1;">總報酬 <b>+${pb.tot_ret.toLocaleString()}%</b> · OOS(25-26) <b style="color:#fde047;">+${pb.oos_ret}%</b></div>
          <div style="font-size:0.6rem;color:#94a3b8;">${pb.trades}筆 · 勝率${pb.win_rate}% · PF ${pb.pf} · 連7年全正</div>
          <div style="display:flex;flex-wrap:wrap;gap:3px;margin-top:1px;">${mkYrStrip(pb.yearly)}</div>
        </div>
      </div>
      <div style="font-size:0.61rem;color:#94a3b8;display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px;">
        <span>同期 0050 還原基準：總報酬 +${bm.tot_ret}% · 年化 ${bm.cagr}% · 最大回撤 -${bm.max_dd}% (Calmar ${bm.calmar})</span>
      </div>`;
  }

  // Enhanced Pre-Signals renderer (always works even when Macro Shield is locked!)
  window.renderV2PreSignals = function () {
    const wrap = document.getElementById("v2PreSignalWrap");
    const listEl = document.getElementById("v2PreSignalList");
    const d = window._v2State && window._v2State.data;
    const arr = (d && d.action_board && d.action_board.pre_signals) || [];
    if (!wrap || !listEl) return;
    if (!arr.length) {
      wrap.style.display = "none";
      return;
    }
    wrap.style.display = "block";
    const cap = (typeof loadV2RealPortfolio === "function" ? loadV2RealPortfolio().capital : 500000) || 500000;
    listEl.innerHTML = arr
      .map((s) => {
        const lq = window._v2LiveQuotes && window._v2LiveQuotes[s.code];
        const px = lq ? lq.price : s.last_close;
        const liveRs = s.close_20d > 0 ? 100 * (px / s.close_20d - 1) - s.taiex_ret20 : s.rs20;
        const trig = px > s.c21 && liveRs >= 5;
        const suggestShares = px > 0 ? Math.max(100, 100 * Math.floor((cap * 0.25) / px / 100)) : 1000;
        const v3Tag = s.v3_pass
          ? '<span style="font-size:0.59rem;padding:1px 5px;border-radius:4px;background:rgba(56,189,248,0.18);color:#7dd3fc;font-weight:800;">V3過關</span>'
          : "";
        const secTag = s.best_sector
          ? `<span style="font-size:0.59rem;padding:1px 5px;border-radius:4px;background:rgba(245,158,11,0.16);color:#fbbf24;">${s.best_sector}</span>`
          : "";
        const tag = trig
          ? '<span style="font-size:0.6rem;padding:1px 5px;border-radius:4px;background:rgba(34,197,94,0.18);color:#86efac;font-weight:800;">⚡ 達標留意</span>'
          : '<span style="font-size:0.6rem;padding:1px 5px;border-radius:4px;background:rgba(148,163,184,0.18);color:#cbd5e1;">觀察中</span>';
        return `
          <div style="background:rgba(15,23,42,0.55);border:1px solid rgba(148,163,184,0.18);border-radius:7px;padding:6px 8px;display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:0.68rem;">
            <div style="min-width:0;">
              <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
                <b style="color:#fff;">${s.code} ${s.name}</b> ${v3Tag}${secTag}${tag}
                ${lq ? '<span style="font-size:0.59rem;color:#86efac;">⚡即時</span>' : ""}
              </div>
              <div style="color:#94a3b8;font-size:0.63rem;">價 <b>${px}</b> · 成本21:${s.c21} · RS20 <b style="color:#7dd3fc;">+${liveRs.toFixed(1)}%</b></div>
            </div>
            <div style="display:inline-flex;gap:4px;flex-shrink:0;">
              <button type="button" class="home-mini-btn v2-act-kline" data-code="${s.code}" data-name="${s.name}" data-ed="${s.last_date}" style="font-size:0.62rem;padding:2px 7px;border-radius:999px;">K線</button>
              <button type="button" class="home-mini-btn v2-act-buy" data-code="${s.code}" data-px="${px}" data-dt="${s.last_date}" data-sh="${suggestShares}" data-note="V3均權25%進場" style="font-size:0.62rem;padding:2px 7px;border-radius:999px;border-color:#38bdf8;color:#7dd3fc;">➕ 買進</button>
            </div>
          </div>`;
      })
      .join("");
  };

  // Enhanced V3 Dual-Flagship Action Board
  window.renderV2ActionBoard = function () {
    const d = window._v2State && window._v2State.data;
    const gateEl = document.getElementById("v2ActionGateBadge");
    const listEl = document.getElementById("v2ActionList");
    if (!d || !listEl) return;

    renderV3MacroShieldAndSectors(d);

    const ms = d.macro_shield || {};
    const ab = d.action_board || {
      can_enter: d.market_breadth && d.market_breadth.can_enter,
      breadth_pct: d.market_breadth && d.market_breadth.latest_pct,
      fresh_signals: [],
    };
    const planAOpen = ab.plan_a_open !== undefined ? !!ab.plan_a_open : !!ab.can_enter;
    const planBOpen = ab.plan_b_open !== undefined ? !!ab.plan_b_open : !!ab.can_enter;
    const anyOpen = planAOpen || planBOpen;

    if (gateEl) {
      if (planAOpen && planBOpen) {
        gateEl.textContent = `🟢 雙旗艦皆開倉 · 寬度 ${ab.breadth_pct}%`;
        gateEl.style.background = "rgba(34,197,94,0.16)";
        gateEl.style.color = "#86efac";
      } else if (planBOpen) {
        gateEl.textContent = `🟡 僅方案B開倉 · 寬度 ${ab.breadth_pct}%`;
        gateEl.style.background = "rgba(250,204,21,0.16)";
        gateEl.style.color = "#fde047";
      } else if (planAOpen) {
        gateEl.textContent = `🟡 僅方案A開倉 · 寬度 ${ab.breadth_pct}%`;
        gateEl.style.background = "rgba(56,189,248,0.16)";
        gateEl.style.color = "#7dd3fc";
      } else {
        gateEl.textContent = `🔴 宏觀護盾防禦中 · 禁開新倉`;
        gateEl.style.background = "rgba(239,68,68,0.18)";
        gateEl.style.color = "#fca5a5";
      }
    }

    // Always render pre-signals so user sees waiting leaders even when shield is locked!
    window.renderV2PreSignals();

    const sigs = Array.isArray(ab.fresh_signals) ? ab.fresh_signals : [];
    const cap = (typeof loadV2RealPortfolio === "function" ? loadV2RealPortfolio().capital : 500000) || 500000;

    if (!anyOpen) {
      const tc = ms.taiex_close ? Number(ms.taiex_close).toLocaleString() : "-";
      const e36 = ms.taiex_ema36 ? Number(ms.taiex_ema36).toLocaleString() : "-";
      const m60 = ms.taiex_ma60 ? Number(ms.taiex_ma60).toLocaleString() : "-";
      listEl.innerHTML = `
        <div style="font-size:0.73rem;color:#fca5a5;background:rgba(239,68,68,0.10);border:1px solid rgba(239,68,68,0.32);border-radius:8px;padding:10px;line-height:1.55;">
          <b>🛡️ 雙旗艦宏觀護盾啟動中（${ab.latest_date || d.latest_date || ""}）</b><br>
          加權指數 <b>${tc}</b> 目前位於 EMA36(<b>${e36}</b>) 與 MA60(<b>${m60}</b>) 下方（寬度 ${ab.breadth_pct}%）。<br>
          <span style="color:#cbd5e1;font-size:0.68rem;">依 V3 紀律<b>不開任何新倉</b>，僅管理既有持倉停損／停利；下方「籌碼預備池」已列出強勢候選股，待大盤站回均線即可第一時間出擊。</span>
        </div>`;
      return;
    }

    if (!sigs.length) {
      listEl.innerHTML =
        '<div style="font-size:0.73rem;color:#94a3b8;text-align:center;padding:10px 0;">近 3 個交易日無全新 V3 雙旗艦進場訊號，耐心等待下一波起漲點。</div>';
      return;
    }

    const resCnt = sigs.filter((x) => x.is_resonance).length;
    const guideHtml = `<div style="font-size:0.65rem;color:#94a3b8;background:rgba(15,23,42,0.45);border-radius:6px;padding:5px 8px;line-height:1.45;">💡 近 3 日雙旗艦候選共 <b>${sigs.length}</b> 檔${resCnt ? `（含 <b style="color:#fde047;">${resCnt} 檔 A+B 共振</b>）` : ""}。單檔嚴格 <b>25% 均權</b>，總持倉上限 <b>4 檔</b>；優先挑 <b style="color:#fde047;">🔥 A+B雙旗艦共振</b> + 🟢 可直接布局。</div>`;

    listEl.innerHTML =
      guideHtml +
      sigs
        .map((s) => {
          const suggestNt = Math.round(cap * 0.25);
          const suggestLots = s.cur_price > 0 ? (suggestNt / (1000 * s.cur_price)).toFixed(1) : "0";
          const suggestShares = s.cur_price > 0 ? Math.max(100, 100 * Math.floor(suggestNt / s.cur_price / 100)) : 1000;
          const badgeCol = s.chase_status === "fresh" ? "#86efac" : s.chase_status === "watch" ? "#fde047" : "#fdba74";
          const badgeBg =
            s.chase_status === "fresh"
              ? "rgba(34,197,94,0.16)"
              : s.chase_status === "watch"
              ? "rgba(250,204,21,0.16)"
              : "rgba(251,146,60,0.16)";
          const planBg = s.is_resonance
            ? "rgba(250,204,21,0.22)"
            : s.in_plan_a
            ? "rgba(56,189,248,0.20)"
            : "rgba(249,115,22,0.22)";
          const planCol = s.is_resonance ? "#fde047" : s.in_plan_a ? "#7dd3fc" : "#fdba74";
          const cardBorder = s.is_resonance
            ? "rgba(250,204,21,0.52)"
            : s.chase_status === "fresh"
            ? "rgba(34,197,94,0.38)"
            : "rgba(148,163,184,0.22)";

          const v3Chips = [];
          if (s.best_sector) {
            v3Chips.push(`<span style="font-size:0.6rem;padding:1px 5px;border-radius:4px;background:rgba(56,189,248,0.14);color:#7dd3fc;">族群:${s.best_sector}(PR${Math.round(s.best_sec_rank || 50)})</span>`);
          }
          if (s.tdcc_chg4w != null) {
            const tc = Number(s.tdcc_chg4w);
            v3Chips.push(`<span style="font-size:0.6rem;padding:1px 5px;border-radius:4px;background:rgba(148,163,184,0.14);color:${tc >= 0 ? "#86efac" : "#fca5a5"};">大戶4週:${fmtSigned(tc, 1)}%</span>`);
          }
          if (s.close_vs_vwap_pct != null) {
            const vp = Number(s.close_vs_vwap_pct);
            v3Chips.push(`<span style="font-size:0.6rem;padding:1px 5px;border-radius:4px;background:rgba(148,163,184,0.14);color:${vp >= 0 ? "#86efac" : "#fde047"};">VWAP:${fmtSigned(vp, 2)}%</span>`);
          }
          if (s.broker_checked && s.broker_dt_pct != null) {
            v3Chips.push(`<span style="font-size:0.6rem;padding:1px 5px;border-radius:4px;background:${s.broker_clean ? "rgba(34,197,94,0.16)" : "rgba(239,68,68,0.18)"};color:${s.broker_clean ? "#86efac" : "#fca5a5"};">隔日沖:${s.broker_dt_pct}%</span>`);
          }

          return `
            <div style="background:rgba(15,23,42,0.72);border:1px solid ${cardBorder};border-radius:9px;padding:8px 10px;display:flex;flex-direction:column;gap:5px;">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;">
                <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
                  <span style="font-size:0.84rem;font-weight:900;color:#fff;">${s.code} ${s.name}</span>
                  ${s.plan_badge ? `<span style="font-size:0.62rem;padding:2px 6px;border-radius:4px;background:${planBg};color:${planCol};font-weight:800;">${s.plan_badge}</span>` : ""}
                  ${s.signal_type ? `<span style="font-size:0.61rem;padding:2px 6px;border-radius:4px;background:rgba(148,163,184,0.16);color:#e2e8f0;font-weight:700;">${s.signal_type}</span>` : ""}
                  <span style="font-size:0.62rem;padding:2px 6px;border-radius:4px;background:${badgeBg};color:${badgeCol};font-weight:800;">${s.chase_label}</span>
                </div>
                <span style="font-size:0.72rem;font-weight:800;color:#7dd3fc;">RS20 +${s.rs20}%</span>
              </div>
              ${v3Chips.length ? `<div style="display:flex;flex-wrap:wrap;gap:4px;">${v3Chips.join("")}</div>` : ""}
              <div style="font-size:0.69rem;color:#cbd5e1;display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;">
                <span>訊號 ${s.signal_date} @<b>${s.ep}</b> → 現價 <b>${s.cur_price}</b> (${s.drift_pct >= 0 ? "+" : ""}${s.drift_pct}%)</span>
                <span style="color:#fde047;">25%均權 ${(suggestNt / 10000).toFixed(1)}萬 ≈ <b>${suggestLots}張</b></span>
              </div>
              <div style="font-size:0.64rem;color:#94a3b8;display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;">
                <span>不追高上限 <b>${s.max_buy_px}</b> · +15%保本 <b>${s.be15_px || (1.15 * s.ep).toFixed(1)}</b></span>
                <span>停損 A:<b>${s.sl_a}</b>(-12%) / B:<b>${s.sl_b}</b>(-8%)</span>
              </div>
              <div style="display:flex;gap:6px;justify-content:flex-end;margin-top:1px;">
                <button type="button" class="home-mini-btn v2-act-kline" data-code="${s.code}" data-name="${s.name}" data-ed="${s.signal_date}" style="font-size:0.66rem;padding:3px 9px;border-radius:999px;border-color:#475569;color:#e2e8f0;">看K線 ›</button>
                <button type="button" class="home-mini-btn v2-act-buy" data-code="${s.code}" data-px="${s.cur_price}" data-dt="${ab.latest_date}" data-sh="${suggestShares}" data-note="${s.plan_badge || "V3"} 均權25%進場" style="font-size:0.66rem;padding:3px 9px;border-radius:999px;background:rgba(56,189,248,0.16);border-color:#38bdf8;color:#7dd3fc;font-weight:800;">➕ 記為實盤買進</button>
              </div>
            </div>`;
        })
        .join("");
  };

  // Wrap renderV2ViewFromState so Lab Mode switcher + 6.3Y verified card update automatically
  const _origRenderView = window.renderV2ViewFromState;
  window.renderV2ViewFromState = function () {
    if (typeof _origRenderView === "function") _origRenderView();
    const d = window._v2State && window._v2State.data;
    if (!d) return;
    renderV3Verified6YrCard(d);
    const mode = (window._v2State && window._v2State.mode) || "conc4";
    const banner = document.getElementById("v3LabModeBanner");
    if (banner) {
      if (mode === "conc4") {
        banner.innerHTML =
          '<b>🏆 方案A・V3穩健旗艦（嚴格4檔共享池 · 25%均權 · SL-12%）</b><br><span style="color:#cbd5e1;font-size:0.64rem;">L2天眼 + 族群吸金PR≥65% + 集保大戶4週不減 + VWAP/尾盤 + 大盤EMA36&寬度≥50%護盾。</span>';
        banner.style.borderColor = "rgba(56,189,248,0.42)";
        banner.style.background = "rgba(56,189,248,0.10)";
      } else {
        banner.innerHTML =
          '<b>🔥 方案B・SL8進攻旗艦（2檔V2 + 2檔三買 · 25%均權 · SL-8%快砍）</b><br><span style="color:#cbd5e1;font-size:0.64rem;">L2天眼 + Pro微結構(VWAP/尾盤) + -8%紀律快砍 + 大盤MA60&寬度≥45%護盾（6.3年連7年正報酬）。</span>';
        banner.style.borderColor = "rgba(249,115,22,0.45)";
        banner.style.background = "rgba(249,115,22,0.10)";
      }
    }
  };
})();
