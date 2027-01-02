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
        <div style="background:${open ? "rgba(34,197,94,0.09)" : "rgba(239,68,68,0.10)"};border:1px solid ${open ? "rgba(34,197,94,0.36)" : "rgba(239,68,68,0.36)"};border-radius:8px;padding:6px 7px;display:flex;flex-direction:column;gap:3px;min-width:0;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:3px;flex-wrap:nowrap;">
            <span style="font-size:0.69rem;font-weight:800;color:#fff;white-space:nowrap;">${title}</span>
            <span style="font-size:0.6rem;font-weight:800;white-space:nowrap;color:${open ? "#86efac" : "#fca5a5"};">${open ? "🟢 開倉" : "🔴 鎖定"}</span>
          </div>
          <div style="font-size:0.6rem;color:#cbd5e1;display:flex;flex-direction:column;gap:1px;line-height:1.35;">
            <span>${ok1 ? "✅" : "❌"} ${cond1}</span>
            <span>${ok2 ? "✅" : "❌"} ${cond2} · <b style="color:#fde047;white-space:nowrap;">${slTxt}</b></span>
          </div>
        </div>`;
      shieldEl.innerHTML =
        mkBox(
          "🏆 方案A 寬度",
          aOpen,
          `純市場寬度護盾（抗拉積盤）`,
          br >= 50,
          `寬度 ${br.toFixed(1)}% (≥50%)`,
          br >= 50,
          "硬停損-12%"
        ) +
        mkBox(
          "🔥 方案B B14",
          bOpen,
          `加權 ${tc.toLocaleString()} ${ms.taiex_above_ma60 ? "≥" : "<"} MA60(${m60.toLocaleString()})`,
          !!ms.taiex_above_ma60,
          `寬度 ${br.toFixed(1)}% (≥45%)`,
          br >= 45,
          "硬停損-8%"
        );
    }

    const relayEl = document.getElementById("v3RelayDirectiveBar");
    if (relayEl && ms) {
      const aOpen = !!ms.plan_a_open;
      const bOpen = !!ms.plan_b_open;
      const rMode = ms.relay_mode || (bOpen ? "B_ACTIVE" : aOpen ? "A_RELAY" : "DEFENSE");
      relayEl.style.display = "block";
      if (rMode === "B_ACTIVE") {
        relayEl.style.background = "rgba(249,115,22,0.13)";
        relayEl.style.border = "1px solid rgba(251,146,60,0.48)";
        relayEl.style.color = "#fed7aa";
        relayEl.innerHTML =
          '<b>⚡ V3.2 接力換股指令（167.2倍模式）：🔥 B 旗艦主攻中</b><br>' +
          '<span style="color:#e2e8f0;">若手中仍持有先前「A 寬度接力」部位，依 167 倍規則<b>立刻全清換回 B 旗艦</b>（或至少清掉漲幅 &lt;5% 部位，164.7倍）；新單一律按 <b>SL-8%</b> 執行。</span>';
      } else if (rMode === "A_RELAY") {
        relayEl.style.background = "rgba(56,189,248,0.13)";
        relayEl.style.border = "1px solid rgba(56,189,248,0.48)";
        relayEl.style.color = "#bae6fd";
        relayEl.innerHTML =
          '<b>⚡ V3.2 接力換股指令（167.2倍模式）：🏃 A 寬度接力開倉中</b><br>' +
          '<span style="color:#e2e8f0;">大盤暫破 MA60 使 B 鎖定，但市場寬度 ≥50%！改由 <b>方案 A 進場接力（SL-12%）</b> 吃中小型輪動波段；待加權站回 MA60 解鎖 B 時，再<b>全清 A 換回 B</b>。</span>';
      } else {
        relayEl.style.background = "rgba(239,68,68,0.12)";
        relayEl.style.border = "1px solid rgba(248,113,113,0.42)";
        relayEl.style.color = "#fecaca";
        relayEl.innerHTML =
          '<b>⚡ V3.2 接力換股指令（167.2倍模式）：🛡️ 雙旗艦防禦空倉</b><br>' +
          '<span style="color:#e2e8f0;">加權破 MA60 且寬度 &lt;50%，A/B 雙鎖定不開任何新倉，僅執行既有持倉停損／停利。</span>';
      }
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
    if (!vf) {
      box.style.display = "none";
      return;
    }
    const pa = vf.plan_a || {};
    const pb = vf.plan_b || {};
    const rs = vf.relay_swap || {};
    const b0 = vf.bench_0050 || {};
    const a70 = vf.alloc_70_30 || {};
    let yrs = d && Array.isArray(d.yearly) && d.yearly.length ? d.yearly : [];
    if (!yrs.length && Array.isArray(pa.yearly)) {
      const b0y = Array.isArray(vf.bench_0050_yearly) ? vf.bench_0050_yearly : [];
      yrs = pa.yearly.map((item, idx) => ({
        year: item.y,
        plan_a: item.ret,
        plan_b: pb.yearly && pb.yearly[idx] ? pb.yearly[idx].ret : 0,
        relay_swap: rs.yearly && rs.yearly[idx] ? rs.yearly[idx].ret : 0,
        bench_0050: b0y[idx] ? b0y[idx].ret : 0,
      }));
    }
    if (!yrs.length) {
      box.style.display = "none";
      return;
    }
    box.style.display = "block";
    const fmtY = (v) => {
      const n = Number(v || 0);
      const col = n >= 0 ? "#f87171" : "#4ade80";
      return `<span style="color:${col};font-weight:800;">${n >= 0 ? "+" : ""}${n.toFixed(1)}%</span>`;
    };
    box.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:6px;flex-wrap:wrap;">
        <span style="font-size:0.78rem;font-weight:900;color:#fde047;">⚡ V3.2 接力換股 2020–2026 全市場實測（${vf.universe_stocks || 1371} 檔）</span>
        <span style="font-size:0.6rem;color:#94a3b8;">含 0.585% 雙邊成本 · 7 年全正報酬</span>
      </div>
      <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px;margin-bottom:7px;">
        <div style="background:rgba(250,204,21,0.10);border:1px solid rgba(250,204,21,0.42);border-radius:8px;padding:6px 8px;">
          <div style="font-size:0.66rem;font-weight:900;color:#fde047;">⚡ 極致複利：B鎖做A・B開全清換B</div>
          <div style="font-size:0.78rem;font-weight:900;color:#fff;margin-top:2px;">${rs.fin_wan || 16722.1}萬 <span style="font-size:0.63rem;color:#f87171;">(167.2倍)</span></div>
          <div style="font-size:0.6rem;color:#cbd5e1;margin-top:1px;">年化 ${rs.cagr || 125.8}% · MDD ${rs.max_dd || 32.4}% · OOS <b style="color:#86efac;">+${rs.oos_ret || 904.9}%</b></div>
          <div style="font-size:0.58rem;color:#94a3b8;">6.3年僅換股 ${rs.swaps || 23} 次 · 勝率 ${rs.win_rate || 45.5}% · PF ${rs.pf || 2.42}</div>
        </div>
        <div style="background:rgba(56,189,248,0.09);border:1px solid rgba(56,189,248,0.38);border-radius:8px;padding:6px 8px;">
          <div style="font-size:0.66rem;font-weight:900;color:#7dd3fc;">🛡️ 極致抗跌：70% B + 30% A 分倉</div>
          <div style="font-size:0.78rem;font-weight:900;color:#fff;margin-top:2px;">${a70.fin_wan || 10924.8}萬 <span style="font-size:0.63rem;color:#7dd3fc;">(109.2倍)</span></div>
          <div style="font-size:0.6rem;color:#cbd5e1;margin-top:1px;">年化 ${a70.cagr || 111.0}% · MDD <b style="color:#86efac;">${a70.max_dd || 25.9}%</b> · Calmar <b style="color:#fde047;">${a70.calmar || 4.29}</b></div>
          <div style="font-size:0.58rem;color:#94a3b8;">OOS +${a70.oos_ret || 835.9}% · OOS MDD 僅 ${a70.oos_dd || 19.5}%</div>
        </div>
      </div>
      <div style="width:100%;">
        <table style="width:100%;table-layout:fixed;border-collapse:collapse;font-size:0.61rem;text-align:right;">
          <thead>
            <tr style="border-bottom:1px solid rgba(148,163,184,0.25);color:#94a3b8;">
              <th style="text-align:left;padding:4px 2px;width:15%;">年度</th>
              <th style="padding:4px 2px;width:24%;color:#fde047;">⚡接力換股</th>
              <th style="padding:4px 2px;width:22%;color:#fdba74;">🔥方案B</th>
              <th style="padding:4px 2px;width:21%;color:#67e8f9;">🏆方案A</th>
              <th style="padding:4px 2px;width:18%;color:#cbd5e1;">0050</th>
            </tr>
          </thead>
          <tbody>
            ${yrs
              .map(
                (y) => `
              <tr style="border-bottom:1px solid rgba(148,163,184,0.10);">
                <td style="text-align:left;padding:3px 2px;font-weight:700;color:#e2e8f0;">${y.year}</td>
                <td style="padding:3px 2px;background:rgba(250,204,21,0.05);">${fmtY(y.relay_swap)}</td>
                <td style="padding:3px 2px;">${fmtY(y.plan_b)}</td>
                <td style="padding:3px 2px;">${fmtY(y.plan_a)}</td>
                <td style="padding:3px 2px;">${fmtY(y.bench_0050)}</td>
              </tr>`
              )
              .join("")}
            <tr style="border-top:1px solid rgba(148,163,184,0.35);background:rgba(15,23,42,0.55);">
              <td style="text-align:left;padding:4px 2px;font-weight:900;color:#fff;">6.3年</td>
              <td style="padding:4px 2px;background:rgba(250,204,21,0.08);">${fmtY(rs.tot_ret || 16622.1)}</td>
              <td style="padding:4px 2px;">${fmtY(pb.tot_ret)}</td>
              <td style="padding:4px 2px;">${fmtY(pa.tot_ret)}</td>
              <td style="padding:4px 2px;">${fmtY(b0.tot_ret)}</td>
            </tr>
            <tr style="background:rgba(15,23,42,0.35);">
              <td style="text-align:left;padding:3px 2px;color:#94a3b8;">年化/回撤</td>
              <td style="padding:3px 2px;color:#fde047;font-weight:800;">${rs.cagr || 125.8}%/-${rs.max_dd || 32.4}%</td>
              <td style="padding:3px 2px;color:#fdba74;">${pb.cagr}%/-${pb.max_dd}%</td>
              <td style="padding:3px 2px;color:#7dd3fc;">${pa.cagr}%/-${pa.max_dd}%</td>
              <td style="padding:3px 2px;color:#94a3b8;">${b0.cagr}%/-${b0.max_dd}%</td>
            </tr>
          </tbody>
        </table>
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
          加權指數 <b>${tc}</b> 目前位於 MA60(<b>${m60}</b>) 下方，且市場寬度 <b>${ab.breadth_pct}%</b> 低於 50%。<br>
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
                <span>不追高上限 <b>${s.max_buy_px}</b> · B14：籌碼反轉/頂分型破C8</span>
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
          '<b>🏆 方案A・高勝率寬度旗艦（2檔V2 + 2檔三買 · 25%均權 · SL-12%）</b><br><span style="color:#cbd5e1;font-size:0.64rem;">L2天眼 + 隔日沖≤22% + VWAP/尾盤 + 純寬度≥50%護盾 + B14籌碼反轉/頂分型（勝率46.7% · Calmar 3.09 · OOS +717.6%）。</span>';
        banner.style.borderColor = "rgba(56,189,248,0.42)";
        banner.style.background = "rgba(56,189,248,0.10)";
      } else {
        banner.innerHTML =
          '<b>🔥 方案B・B14極致複利旗艦（2檔V2 + 2檔三買 · 25%均權 · SL-8%快砍）</b><br><span style="color:#cbd5e1;font-size:0.64rem;">L2天眼 + 隔日沖≤22% + VWAP/尾盤 + MA60&寬度≥45%護盾 + B14籌碼反轉/頂分型（119.4倍 · MDD 28.8% · Calmar 3.96 · OOS +830.3%）。</span>';
        banner.style.borderColor = "rgba(249,115,22,0.45)";
        banner.style.background = "rgba(249,115,22,0.10)";
      }
    }
  };
  // ================================================================
  // ⚡ V3雙旗艦 K線副圖引擎：完整 V3 濾網檢核 + 6.3年 V3 買賣點標記
  // ================================================================
  let _v3ReportPromise = null;
  function ensureV3ReportLoaded() {
    if (window._v2State && window._v2State.data) return;
    if (_v3ReportPromise) return;
    _v3ReportPromise = fetch("data/dual_v2_report.json?t=" + Date.now())
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d) {
          window._v2State = window._v2State || { mode: "conc4", filter: "ALL", data: null };
          window._v2State.data = d;
          if (typeof drawChart === "function") drawChart();
        }
      })
      .catch(() => {});
  }

  const _v3SubCache = new WeakMap();
  function computeV3FlagshipSeries(s, allBars, bigMin, smallMax) {
    const n = (allBars || []).length;
    const mode = (window._v2State && window._v2State.mode) || "conc4";
    const slPct = mode === "std5" ? 0.08 : 0.12;
    const rpt = window._v2State && window._v2State.data;
    const cacheKey = `${n}_${mode}_${rpt ? (rpt.trades || []).length : 0}_${bigMin}_${smallMax}`;
    const cached = _v3SubCache.get(allBars);
    if (cached && cached.key === cacheKey) return cached.val;

    // Base V2 series (gives RS20, cost lines, tyUp, chUp)
    const base = typeof computeDualV2Series === "function" ? computeDualV2Series(s, allBars, bigMin, smallMax) : null;
    const rs20 = base ? base.rs20 : new Array(n).fill(null);
    const cost = typeof computeCostLines === "function" ? computeCostLines(allBars) : { cost8: [], cost21: [] };
    const c8 = cost.cost8 || [];
    const c21 = cost.cost21 || [];

    // TDCC 4-week big400 change from stock.tdccHistory
    const tdccChg4w = new Array(n).fill(null);
    const th = Array.isArray(s && s.tdccHistory)
      ? s.tdccHistory
          .filter((x) => x && x.date && Array.isArray(x.bins) && x.bins.length >= 15)
          .slice()
          .sort((a, b) => String(a.date).localeCompare(String(b.date)))
      : [];
    if (th.length >= 5) {
      const big400 = th.map((x) => Number(x.bins[11] || 0) + Number(x.bins[12] || 0) + Number(x.bins[13] || 0) + Number(x.bins[14] || 0));
      let ti = -1;
      for (let i = 0; i < n; i++) {
        const bd = String((allBars[i] || {}).date || "");
        while (ti + 1 < th.length && String(th[ti + 1].date) <= bd) ti++;
        if (ti >= 4) tdccChg4w[i] = big400[ti] - big400[ti - 4];
      }
    }

    // Build flags & single-stock V3 simulation
    const flags = new Array(n);
    const events = new Array(n).fill(null);
    const holdState = new Array(n).fill(0);

    let pos = 0, ep = 0, pk = 0, entryIdx = -1, lastEx = -99, below21 = 0;
    for (let i = 0; i < n; i++) {
      const b = allBars[i] || {};
      const bf = (base && base.flags && base.flags[i]) || {};
      const c = Number(b.close || 0);
      const r = rs20[i];
      const costOk = c > 0 && c8[i] != null && c21[i] != null && c8[i] > c21[i] && c > c21[i];
      const rsOk = r != null && r >= 5.0;
      const chUp = !!bf.chUp;
      const tyUp = !!bf.tyUp;
      const tdccV = tdccChg4w[i];
      const tdccOk = tdccV === null || tdccV >= -0.3;
      const vwV = b.closeVsVwapPct != null ? Number(b.closeVsVwapPct) : null;
      const c30V = b.close30Ret != null ? Number(b.close30Ret) : null;
      const vwapOk = (vwV === null || vwV >= -0.3) && (c30V === null || c30V >= -1.0);
      const brOk = bf.brOk !== false;
      const sigOk = costOk && rsOk && chUp && tyUp && tdccOk && vwapOk && brOk;

      const topFrac = i >= 2 &&
        Number((allBars[i - 1] || {}).high || 0) > Number((allBars[i - 2] || {}).high || 0) &&
        Number((allBars[i - 1] || {}).high || 0) > Number(b.high || 0) &&
        Number((allBars[i - 1] || {}).low || 0) > Number((allBars[i - 2] || {}).low || 0) &&
        Number((allBars[i - 1] || {}).low || 0) > Number(b.low || 0) &&
        c < Number((allBars[i - 1] || {}).low || 0);

      flags[i] = {
        brVal: bf.brVal,
        brOk,
        rsOk,
        isSTier: r != null && r >= 8.0,
        chUp,
        tyUp,
        costOk,
        tdccOk,
        tdccV,
        vwapOk,
        vwV,
        sigOk,
      };

      if (pos === 0) {
        if (i < n - 1 && sigOk && i - lastEx >= 5 && c > 0) {
          pos = 1;
          ep = c;
          pk = c;
          entryIdx = i;
          below21 = 0;
          holdState[i] = 1;
          events[i] = {
            kind: "B",
            tag: "B",
            col: "#ef4444",
            detail: `V3買進 @${c.toFixed(1)} (SL-${Math.round(slPct * 100)}%)`,
          };
        }
      } else {
        if (c > pk) pk = c;
        const pkG = ep > 0 ? pk / ep - 1 : 0;
        const ddPk = pk > 0 ? (pk - c) / pk : 0;
        const hold = i - entryIdx;
        holdState[i] = pkG >= 0.15 ? 2 : 1;
        let exReason = null;
        if (c <= ep * (1 - slPct)) exReason = `硬停損-${Math.round(slPct * 100)}%`;
        else if (hold >= 3 && !tyUp && c8[i] != null && c < c8[i]) exReason = "籌碼反轉破C8";
        else if (pkG >= 0.15 && topFrac && c8[i] != null && c < c8[i]) exReason = "頂分型鎖利";
        else if (pkG >= 0.35 && c8[i] != null && c < c8[i]) exReason = "主升破成本8";
        else if (pkG >= 0.30 && ddPk >= 0.15) exReason = "高點回落15%";
        else if (c21[i] != null && c < c21[i]) {
          below21++;
          if (below21 >= 3) exReason = "連3日破成本21";
        } else {
          below21 = 0;
        }
        if (exReason) {
          const retP = ep > 0 ? (c / ep - 1) * 100 : 0;
          events[i] = {
            kind: "S",
            tag: "S",
            col: retP >= 0 ? "#22c55e" : "#64748b",
            detail: `V3賣出(${exReason}) ${retP >= 0 ? "+" : ""}${retP.toFixed(1)}%`,
          };
          pos = 0;
          lastEx = i;
        }
      }
    }

    // Overlay VERIFIED 6.3Y Portfolio Trades from dual_v2_report.json (takes visual priority!)
    if (rpt && Array.isArray(rpt.trades) && s && s.code) {
      const codeStr = String(s.code);
      const dateToIdx = new Map();
      for (let i = 0; i < n; i++) {
        if (allBars[i] && allBars[i].date) dateToIdx.set(String(allBars[i].date), i);
      }
      const myTrades = rpt.trades.filter((t) => String(t.code) === codeStr);
      for (const t of myTrades) {
        const ei = dateToIdx.get(String(t.entry_date));
        const xi = dateToIdx.get(String(t.exit_date));
        const isA = !!t.in_plan_a;
        const isB = !!t.in_plan_b;
        const tag = isA && isB ? "B·AB" : isA ? "B·A" : "B·B";
        const col = isA && isB ? "#a855f7" : isA ? "#06b6d4" : "#f97316";
        if (ei != null) {
          events[ei] = {
            kind: "B",
            tag,
            col,
            verified: true,
            detail: `${isA && isB ? "A+B共振" : isA ? "方案A實戰" : "方案B實戰"}買進 @${t.ep}${t.best_sector ? " [" + t.best_sector + "]" : ""}`,
          };
        }
        if (xi != null && t.status !== "open") {
          const retP = Number(t.ret || 0);
          events[xi] = {
            kind: "S",
            tag: "S",
            col: retP >= 0 ? "#16a34a" : "#475569",
            verified: true,
            detail: `實戰出場(${t.reason}) ${retP >= 0 ? "+" : ""}${retP.toFixed(1)}%`,
          };
        }
        if (ei != null && xi != null) {
          for (let k = ei; k <= xi; k++) holdState[k] = t.be_armed ? 2 : 1;
        }
      }
    }

    const val = { rs20, flags, events, holdState, slPct };
    _v3SubCache.set(allBars, { key: cacheKey, val });
    return val;
  }

  window.drawV3FlagshipSubChart = function (
    ctx, top, h, W, padL, padR, bars, startIdx, endIdx, gIdx, xB, drawSubHeader, s, allBars, bigMin, smallMax
  ) {
    ensureV3ReportLoaded();
    if (typeof currentTf !== "undefined" && currentTf && currentTf.endsWith("m")) {
      drawSubHeader(top, "⚡V3旗艦", "日線波段專用（方案A穩健 + 方案B進攻）");
      ctx.fillStyle = "#94a3b8";
      ctx.font = "10px sans-serif";
      ctx.fillText("請切至日線檢視 V3雙旗艦（B/S 買賣點與籌碼微結構檢核）", padL + 8, top + h / 2 + 3);
      return;
    }

    const d3 = computeV3FlagshipSeries(s, allBars, bigMin, smallMax);
    const fl = d3.flags[gIdx] || {};
    const rCur = d3.rs20[gIdx];
    const evCur = d3.events[gIdx];
    const stTxt = evCur && evCur.detail ? evCur.detail : d3.holdState[gIdx] === 2 ? "V3鎖利監控" : d3.holdState[gIdx] === 1 ? "V3持倉中" : "觀望";
    const rsTxt = `RS20:${rCur != null ? (rCur >= 0 ? "+" : "") + rCur.toFixed(1) + "%" : "-"}${fl.isSTier ? "⭐" : fl.rsOk ? "✓" : "✗"}`;
    const tdTxt = `大戶${fl.tdccOk ? "✓" : "✗"}`;
    const vwTxt = `VWAP${fl.vwapOk ? "✓" : "✗"}`;
    drawSubHeader(
      top,
      "⚡V3旗艦",
      `【${stTxt}】 ${rsTxt} 籌碼${fl.chUp ? "✓" : "✗"} 扣沖${fl.tyUp ? "✓" : "✗"} ${tdTxt} ${vwTxt}`
    );

    const visRs = d3.rs20.slice(startIdx, endIdx).filter((v) => v !== null);
    if (!visRs.length) return;
    const rMax = 1.08 * Math.max(12, ...visRs);
    const rMin = 1.08 * Math.min(-8, ...visRs);
    const rSpan = Math.max(rMax - rMin, 10);
    const yR = (v) => top + 8 + ((rMax - v) / rSpan) * Math.max(12, h - 16);
    const stepW = bars.length > 1 ? Math.max(1.5, xB(1) - xB(0)) : 4;

    // Holding period shading
    for (let i = 0; i < bars.length; i++) {
      const hs = d3.holdState[startIdx + i];
      if (hs) {
        ctx.fillStyle = hs === 2 ? "rgba(250,204,21,0.13)" : "rgba(56,189,248,0.11)";
        ctx.fillRect(xB(i) - 0.5 * stepW, top, stepW + 0.5, h);
      }
    }

    // Reference lines
    [
      { v: 0, col: "rgba(148,163,184,0.35)", dash: [2, 2], lbl: "0%" },
      { v: 5, col: "rgba(34,197,94,0.55)", dash: [3, 2], lbl: "+5%" },
      { v: 8, col: "rgba(250,204,21,0.72)", dash: [3, 2], lbl: "+8%S" },
    ].forEach((rf) => {
      if (rf.v < rMin || rf.v > rMax) return;
      const yy = yR(rf.v);
      ctx.strokeStyle = rf.col;
      ctx.lineWidth = 1;
      ctx.setLineDash(rf.dash);
      ctx.beginPath();
      ctx.moveTo(padL, yy);
      ctx.lineTo(W - padR, yy);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = rf.col;
      ctx.font = "8.5px monospace";
      ctx.fillText(rf.lbl, W - padR + 3, yy + 3);
    });

    // RS20 line
    ctx.lineWidth = 1.65;
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < bars.length; i++) {
      const v = d3.rs20[startIdx + i];
      if (v === null) {
        started = false;
        continue;
      }
      const xx = xB(i);
      const yy = yR(v);
      if (started) ctx.lineTo(xx, yy);
      else {
        ctx.moveTo(xx, yy);
        started = true;
      }
    }
    ctx.strokeStyle = "#38bdf8";
    ctx.stroke();

    // V3 Buy / Sell Markers
    for (let i = 0; i < bars.length; i++) {
      const ev = d3.events[startIdx + i];
      if (!ev) continue;
      const v = d3.rs20[startIdx + i];
      const xx = xB(i);
      const yy = Math.max(top + 14, Math.min(top + h - 8, v != null ? yR(v) : top + h / 2));
      const lbl = ev.tag || ev.kind;
      ctx.font = "bold 9px sans-serif";
      const tw = ctx.measureText(lbl).width;
      const bw = Math.max(13, tw + 6);
      const bh = 13;
      const bx = xx - bw / 2;
      const by = ev.kind === "B" ? Math.max(top + 3, yy - bh - 3) : Math.min(top + h - bh - 2, yy + 3);
      ctx.fillStyle = ev.col || (ev.kind === "B" ? "#ef4444" : "#22c55e");
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(bx, by, bw, bh, 3) : ctx.rect(bx, by, bw, bh);
      ctx.fill();
      if (ev.verified) {
        ctx.strokeStyle = "#fde047";
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.fillText(lbl, xx, by + 9.5);
      ctx.textAlign = "left";
    }
  };


  // Wire collapsible Lab cards (default collapsed for cleaner layout)
  document.addEventListener("click", function (ev) {
    const tOpen = ev.target && ev.target.closest("#v3ToggleOpenCardBtn");
    if (tOpen) {
      const list = document.getElementById("v2OpenList");
      const flt = document.getElementById("v2OpenFltWrap");
      if (list) {
        const show = list.style.display === "none";
        list.style.display = show ? "flex" : "none";
        if (flt) flt.style.display = show ? "inline-flex" : "none";
        tOpen.textContent = show ? "收合 ▲" : "展開 ▼";
      }
      return;
    }
    const tLogic = ev.target && ev.target.closest("#v3ToggleLogicCardBtn");
    if (tLogic) {
      const body = document.getElementById("v3LogicCardBody");
      const tabs = document.getElementById("v2InfoTabsWrap");
      if (body) {
        const show = body.style.display === "none";
        body.style.display = show ? "flex" : "none";
        if (tabs) tabs.style.display = show ? "inline-flex" : "none";
        tLogic.textContent = show ? "收合 ▲" : "展開 ▼";
      }
    }
  });

  // ================================================================
  // ⚡ V3.2 實盤持倉帳本出場監控（覆蓋舊版 V2 的 -12%/保本+2%）
  //    自動區分 A接力(SL-12%) / B主攻(SL-8%) + B14(籌碼反轉/頂分型破C8) + B解鎖換股提醒
  // ================================================================
  const _origEvalRealPos = window.evaluateRealPosition;
  window.evaluateRealPosition = function (p) {
    const base = typeof _origEvalRealPos === "function" ? _origEvalRealPos(p) : null;
    const ep = Number((p && p.price) || 0);
    const shares = Number((p && p.shares) || 0);
    const lv = base ? base.lv : (typeof computeStockCostLevels === "function" ? computeStockCostLevels(p.code, p.date) : null);
    const lq = window._v2LiveQuotes && window._v2LiveQuotes[p.code];
    const isLive = !!(lq && lq.price > 0);
    const curPx = isLive ? Number(lq.price) : (lv && lv.curPx > 0 ? lv.curPx : ep);
    const peakPx = Math.max(lv && lv.peakSince ? lv.peakSince : ep, curPx, ep);
    const grossRet = ep > 0 ? 100 * (curPx / ep - 1) : 0;
    const netRet = grossRet - 0.585;
    const pkGain = ep > 0 ? 100 * (peakPx / ep - 1) : 0;
    const costVal = ep * shares;
    const mktVal = curPx * shares;
    const pnlNt = Math.round(mktVal - costVal - 0.00585 * costVal);

    const noteStr = String((p && p.note) || "");
    const isPlanA = /方案A|A接力|A寬度|-12%|寬度/.test(noteStr) && !/方案B|B14|-8%|共振/.test(noteStr);
    const slPct = isPlanA ? 0.12 : 0.08;
    const slLbl = isPlanA ? "-12%" : "-8%";
    const stopPx = ep * (1 - slPct);
    const ddPct = peakPx > 0 ? ((peakPx - curPx) / peakPx) * 100 : 0;

    // Check B14 top fractal & chip reversal from loaded stockDB dailyBars
    let chipRevBreakC8 = false;
    let topFracBreakC8 = false;
    let holdDays = 0;
    try {
      const sObj = typeof stockDB !== "undefined" && stockDB ? stockDB[String(p.code)] : null;
      const bars = sObj && Array.isArray(sObj.dailyBars) ? sObj.dailyBars : [];
      if (bars.length >= 3) {
        const ei = bars.findIndex((b) => String(b.date || "") >= String(p.date || ""));
        if (ei >= 0) holdDays = Math.max(0, bars.length - 1 - ei);
        const b0 = bars[bars.length - 1], b1 = bars[bars.length - 2], b2 = bars[bars.length - 3];
        const isTopFrac =
          Number(b1.high || 0) > Number(b2.high || 0) &&
          Number(b1.high || 0) > Number(b0.high || 0) &&
          Number(b1.low || 0) > Number(b2.low || 0) &&
          Number(b1.low || 0) > Number(b0.low || 0) &&
          curPx < Number(b1.low || 0);
        if (lv && lv.c8 > 0 && curPx < lv.c8) {
          if (pkGain >= 15 && isTopFrac) topFracBreakC8 = true;
          if (holdDays >= 3 && typeof computeDualV2Series === "function") {
            const ser = computeDualV2Series(sObj, bars);
            const lastFl = ser && ser.flags && ser.flags[bars.length - 1];
            if (lastFl && lastFl.tyUp === false) chipRevBreakC8 = true;
          }
        }
      }
    } catch (_) {}

    const ms = window._v2State && window._v2State.data && window._v2State.data.macro_shield;
    const bNowOpen = !!(ms && ms.plan_b_open);
    const needRelaySwap = isPlanA && bNowOpen;

    let actionText = isPlanA ? "🟢 A接力續抱（SL-12%）" : "🟢 B主攻續抱（SL-8%）";
    let actionBg = "rgba(34,197,94,0.15)";
    let actionCol = "#86efac";

    if (curPx <= stopPx && ep > 0) {
      actionText = `🚨 觸發硬停損 ${slLbl}（建議賣出）`;
      actionBg = "rgba(239,68,68,0.22)";
      actionCol = "#fca5a5";
    } else if (needRelaySwap) {
      actionText = "⚡ B已解鎖：依167倍規則全清A換B";
      actionBg = "rgba(250,204,21,0.22)";
      actionCol = "#fde047";
    } else if (chipRevBreakC8) {
      actionText = "🔥 B14籌碼反轉破成本8（建議賣出）";
      actionBg = "rgba(249,115,22,0.24)";
      actionCol = "#fdba74";
    } else if (topFracBreakC8) {
      actionText = "🔥 B14頂分型鎖利破成本8（建議賣出）";
      actionBg = "rgba(251,146,60,0.22)";
      actionCol = "#fdba74";
    } else if (lv && pkGain >= 35 && lv.c8 > 0 && curPx < lv.c8) {
      actionText = "🔥 主升段破成本8（建議賣出）";
      actionBg = "rgba(251,146,60,0.22)";
      actionCol = "#fdba74";
    } else if (pkGain >= 30 && ddPct >= 15) {
      actionText = "🔥 高點回落15%停利（建議賣出）";
      actionBg = "rgba(251,146,60,0.22)";
      actionCol = "#fdba74";
    } else if (lv && lv.belowC21 >= 3) {
      actionText = "⚠️ 連3日破成本21（建議賣出）";
      actionBg = "rgba(249,115,22,0.22)";
      actionCol = "#fdba74";
    }

    return {
      lv, isLive, curPx, peakPx, grossRet, netRet, pkGain, costVal, mktVal, pnlNt,
      beArmed: false, stopPx, actionText, actionBg, actionCol,
    };
  };
})();
