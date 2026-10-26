(() => {
  const PIPELINE_KEY = "apex.dashboard.pipeline";
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";
  const MARGINS_KEY = "apex.dashboard.margins";
  /** @type {Record<string, object>} */
  let pipelineCache = {};
  /** @type {Set<string>} */
  let favCache = new Set();
  /** @type {Record<string, object>} */
  let favMetaCache = {};

  const els = {
    control: document.getElementById("detail-control"),
    summary: document.getElementById("detail-summary"),
    meta: document.getElementById("detail-meta"),
    open: document.getElementById("detail-open"),
    close: document.getElementById("detail-close"),
    status: document.getElementById("detail-status"),
    agency: document.getElementById("detail-agency"),
    uf: document.getElementById("detail-uf"),
    municipality: document.getElementById("detail-municipality"),
    logistics: document.getElementById("detail-logistics"),
    modality: document.getElementById("detail-modality"),
    value: document.getElementById("detail-value"),
    object: document.getElementById("detail-object"),
    complement: document.getElementById("detail-complement"),
    countdown: document.getElementById("detail-countdown"),
    auditBtn: document.getElementById("audit-btn"),
    favoriteBtn: document.getElementById("favorite-btn"),
    pipelineAddBtn: document.getElementById("pipeline-add-btn"),
    pipelineStatus: document.getElementById("pipeline-status"),
    pncpLink: document.getElementById("pncp-link"),
    auditPanel: document.getElementById("audit-panel"),
    auditBody: document.getElementById("audit-body"),
    arbMargin: document.getElementById("arb-margin"),
    arbCost: document.getElementById("arb-cost"),
    arbMaxBid: document.getElementById("arb-max-bid"),
    arbViability: document.getElementById("arb-viability"),
    arbNote: document.getElementById("arb-note"),
    arbAnchor: document.getElementById("arb-anchor"),
    arbBreakdown: document.getElementById("arb-breakdown"),
    arbLines: document.getElementById("arb-lines"),
    arbItemsTable: document.getElementById("arb-items-table"),
    arbItemsTbody: document.getElementById("arb-items-tbody"),
    arbSources: document.getElementById("arb-sources"),
    backLink: document.getElementById("back-link"),
    quotesStatus: document.getElementById("quotes-status"),
    pdfTrBadge: document.getElementById("pdf-tr-badge"),
    error: document.getElementById("error"),
  };

  /** @type {object | null} */
  let notice = null;
  /** @type {object | null} */
  let arbitration = null;

  function escapeHtml(text) {
    return String(text)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function money(value) {
    if (value == null || value === "") return "—";
    const num = Number(value);
    if (Number.isNaN(num)) return value;
    return num.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  }

  function pct(value) {
    if (value == null || value === "") return "—";
    const num = Number(value);
    if (Number.isNaN(num)) return value;
    return `${num.toLocaleString("pt-BR", { maximumFractionDigits: 2 })}%`;
  }

  function formatDt(value) {
    if (!value) return "—";
    try {
      const d = new Date(value);
      if (Number.isNaN(d.getTime())) return value;
      return d.toLocaleString("pt-BR", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
    } catch {
      return value;
    }
  }

  function controlFromPath() {
    const prefix = "/bidding/";
    const path = decodeURIComponent(window.location.pathname || "");
    if (!path.startsWith(prefix)) return "";
    // Path usa @ no lugar da barra do ano (ex.: ...-000119@2026).
    return path
      .slice(prefix.length)
      .replace(/\/$/, "")
      .replaceAll("@", "/");
  }

  function apiBidsPath(control, suffix) {
    const cleaned = String(control || "")
      .trim()
      .replaceAll("/", "@");
    const base = `/api/bids/${cleaned}`;
    return suffix ? `${base}/${suffix}` : base;
  }

  function itemDisplayName(item) {
    const official = (item.official_description || "").trim();
    if (official) return official;
    const query = (item.query_string || "").trim();
    if (query) return query;
    return item.product_key || "item";
  }

  function truncate(text, max) {
    const value = String(text || "").trim();
    if (value.length <= max) return value;
    return `${value.slice(0, Math.max(0, max - 1)).trim()}…`;
  }

  function readPipeline() {
    if (pipelineCache && Object.keys(pipelineCache).length) return pipelineCache;
    try {
      const raw = localStorage.getItem(PIPELINE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function readLocalFavorites() {
    try {
      const raw = localStorage.getItem(FAVORITES_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.map(String) : [];
    } catch {
      return [];
    }
  }

  async function refreshPipelineCache() {
    try {
      const response = await fetch("/api/pipeline");
      const payload = await response.json();
      if (response.ok && payload.items) {
        pipelineCache = payload.items;
      }
    } catch {
      /* soft degrade */
    }
  }

  async function refreshFavoritesCache() {
    try {
      const response = await fetch("/api/favorites");
      const payload = await response.json();
      if (response.ok && Array.isArray(payload.items)) {
        favCache = new Set(
          payload.items.map((row) => String(row.control_number || "")).filter(Boolean)
        );
        favMetaCache = {};
        payload.items.forEach((row) => {
          if (row && row.control_number) favMetaCache[row.control_number] = row;
        });
        return;
      }
    } catch {
      /* soft degrade */
    }
    favCache = new Set(readLocalFavorites());
  }

  function storeMargin(control, marginPct) {
    if (!control || marginPct == null || marginPct === "") return;
    const num = Number(marginPct);
    if (Number.isNaN(num)) return;
    try {
      const raw = localStorage.getItem(MARGINS_KEY);
      const map = raw ? JSON.parse(raw) : {};
      const next = map && typeof map === "object" ? map : {};
      next[control] = {
        margin_pct: num,
        updated_at: new Date().toISOString(),
      };
      localStorage.setItem(MARGINS_KEY, JSON.stringify(next));
    } catch {
      /* ignore quota */
    }
  }

  function snapshotFavorite(item) {
    if (!item || !item.control_number) return;
    const control = item.control_number;
    favMetaCache[control] = {
      control_number: control,
      executive_summary: item.executive_summary || item.object_text || "",
      agency_name: item.agency_name || "",
      uf: item.uf || "",
      municipality: item.municipality || "",
      estimated_value: item.estimated_value,
      proposal_close_at: item.proposal_close_at || "",
      status: item.status || "active",
      detail_path: item.detail_path || `/bidding/${encodeURIComponent(control)}`,
      low_logistics_cost: !!item.low_logistics_cost,
      logistics_badge: item.logistics_badge || "",
      distance_km: item.distance_km != null ? item.distance_km : null,
    };
  }

  function persistLocalFavorites() {
    try {
      localStorage.setItem(FAVORITES_KEY, JSON.stringify([...favCache]));
      localStorage.setItem(FAVORITES_META_KEY, JSON.stringify(favMetaCache));
    } catch {
      /* ignore */
    }
  }

  function addNoticeToPipeline(item) {
    if (!item || !item.control_number) return false;
    const control = item.control_number;
    const map = readPipeline();
    const prev = map[control] || {};
    const entry = {
      ...prev,
      control_number: control,
      stage: "oportunidades",
      executive_summary:
        item.executive_summary ||
        item.object_preview ||
        prev.executive_summary ||
        "",
      object_preview:
        item.object_preview ||
        item.executive_summary ||
        prev.object_preview ||
        "",
      agency_name: item.agency_name || prev.agency_name || "",
      uf: item.uf || prev.uf || "",
      municipality: item.municipality || prev.municipality || "",
      estimated_value:
        item.estimated_value != null
          ? item.estimated_value
          : prev.estimated_value != null
            ? prev.estimated_value
            : null,
      proposal_close_at:
        item.proposal_close_at || prev.proposal_close_at || "",
      low_logistics_cost: !!(
        item.low_logistics_cost || prev.low_logistics_cost
      ),
      logistics_badge: item.logistics_badge || prev.logistics_badge || "",
      detail_path:
        item.detail_path ||
        prev.detail_path ||
        `/bidding/${encodeURIComponent(control)}`,
    };
    pipelineCache = { ...map, [control]: entry };
    try {
      localStorage.setItem(PIPELINE_KEY, JSON.stringify(pipelineCache));
    } catch {
      /* ignore */
    }
    fetch("/api/pipeline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "upsert", ...entry }),
    })
      .then((r) => r.json())
      .then((payload) => {
        if (payload && payload.items) pipelineCache = payload.items;
      })
      .catch(() => {});
    return true;
  }

  function setPipelineStatus(message, kind) {
    if (!els.pipelineStatus) return;
    els.pipelineStatus.hidden = !message;
    els.pipelineStatus.textContent = message || "";
    els.pipelineStatus.className = `dispatch-status${kind ? ` ${kind}` : ""}`;
  }

  function syncActionButtons() {
    if (!notice) return;
    const control = notice.control_number;
    const starred = favCache.has(control);
    const inPipe = !!readPipeline()[control];
    if (els.favoriteBtn) {
      els.favoriteBtn.textContent = starred
        ? "Nas Favoritas"
        : "Adicionar às Favoritas";
      els.favoriteBtn.classList.toggle("is-on", starred);
    }
    if (els.pipelineAddBtn) {
      // Pipeline only after favorited (or already in pipeline).
      const show = starred || inPipe;
      els.pipelineAddBtn.hidden = !show;
      els.pipelineAddBtn.disabled = inPipe;
      els.pipelineAddBtn.textContent = inPipe
        ? "No Pipeline (Oportunidades)"
        : "Enviar ao Pipeline";
      els.pipelineAddBtn.classList.toggle("is-on", inPipe);
    }
  }

  function setPdfTrBadge(analyzed, title) {
    if (!els.pdfTrBadge) return;
    if (analyzed) {
      els.pdfTrBadge.hidden = false;
      const label = (title || "").trim();
      els.pdfTrBadge.textContent = label
        ? `📄 Termo de Referência (PDF) Analisado com Sucesso · ${label}`
        : "📄 Termo de Referência (PDF) Analisado com Sucesso";
    } else {
      els.pdfTrBadge.hidden = true;
      els.pdfTrBadge.textContent =
        "📄 Termo de Referência (PDF) Analisado com Sucesso";
    }
  }

  function renderItemsTable(lines) {
    if (!els.arbItemsTable || !els.arbItemsTbody) return;
    if (!lines.length) {
      els.arbItemsTable.hidden = true;
      els.arbItemsTbody.innerHTML = "";
      return;
    }
    els.arbItemsTable.hidden = false;
    els.arbItemsTbody.innerHTML = lines
      .map((item) => {
        const name = itemDisplayName(item);
        const short = truncate(name, 72);
        const qty = item.quantity != null ? item.quantity : "—";
        const organ = money(
          item.organ_unit_estimate != null
            ? item.organ_unit_estimate
            : item.estimated_unit_value
        );
        const market = money(item.unit_cost);
        const mPct = pct(item.margin_pct);
        const proportional = item.cost_basis === "proportional";
        return `<tr class="${proportional ? "is-estimated" : ""}">
          <td title="${escapeHtml(name)}">${escapeHtml(short)}</td>
          <td>${escapeHtml(String(qty))}</td>
          <td>${escapeHtml(organ)}</td>
          <td>${escapeHtml(market)}${
            proportional
              ? ' <span class="arb-est-tag" title="Custo Estimado por Proporção de Mercado">est.</span>'
              : ""
          }</td>
          <td>${escapeHtml(mPct)}</td>
        </tr>`;
      })
      .join("");
  }

  function renderItemAccordion(lines) {
    if (!els.arbLines) return;
    renderItemsTable(lines);
    if (!lines.length) {
      els.arbLines.innerHTML = "";
      return;
    }
    els.arbLines.innerHTML = lines
      .map((item, idx) => {
        const name = itemDisplayName(item);
        const short = truncate(name, 110);
        const qty = item.quantity != null ? item.quantity : "—";
        const organUnit = money(
          item.organ_unit_estimate != null
            ? item.organ_unit_estimate
            : item.estimated_unit_value
        );
        const organTotal = money(
          item.organ_line_total != null
            ? item.organ_line_total
            : item.estimated_line_value
        );
        const marketUnit = money(item.unit_cost);
        const marketTotal = money(item.line_total);
        const mPct = pct(item.margin_pct);
        const proportional = item.cost_basis === "proportional";
        const estimateBadge = proportional
          ? `<p class="arb-cost-estimate-flag">[Custo Estimado por Proporção de Mercado]</p>`
          : "";
        const open = idx === 0 ? " open" : "";
        return `<details class="arb-item${proportional ? " is-estimated" : ""}" role="listitem"${open}>
          <summary>
            <span class="arb-item-title" title="${escapeHtml(name)}">${escapeHtml(short)}</span>
            <span class="arb-item-meta">${escapeHtml(String(qty))} · margem ${escapeHtml(mPct)}${
              proportional ? " · estimado" : ""
            }</span>
          </summary>
          <div class="arb-item-body">
            <p class="arb-item-full">${escapeHtml(name)}</p>
            ${estimateBadge}
            <dl class="arb-item-kpis">
              <div><dt>Qtd</dt><dd>${escapeHtml(String(qty))}</dd></div>
              <div><dt>R$ Órgão</dt><dd>${escapeHtml(organUnit)}</dd></div>
              <div><dt>Total órgão</dt><dd>${escapeHtml(organTotal)}</dd></div>
              <div><dt>R$ Mercado</dt><dd>${escapeHtml(marketUnit)}</dd></div>
              <div><dt>Total mercado</dt><dd>${escapeHtml(marketTotal)}</dd></div>
              <div><dt>Margem Real (%)</dt><dd>${escapeHtml(mPct)}</dd></div>
            </dl>
          </div>
        </details>`;
      })
      .join("");
  }

  function setQuotesStatus(message, kind) {
    if (!els.quotesStatus) return;
    els.quotesStatus.hidden = !message;
    els.quotesStatus.textContent = message || "";
    els.quotesStatus.className = `dispatch-status${kind ? ` ${kind}` : ""}`;
  }

  function renderArbitration(panel) {
    arbitration = panel || null;
    const data = panel || {};
    els.arbMargin.textContent = pct(data.estimated_gross_margin_pct);
    if (notice && notice.control_number && data.estimated_gross_margin_pct != null) {
      storeMargin(notice.control_number, data.estimated_gross_margin_pct);
    }
    els.arbCost.textContent = money(data.estimated_acquisition_cost);
    if (els.arbMaxBid) {
      els.arbMaxBid.textContent = money(data.max_bid_value);
    }
    if (els.arbAnchor && data.max_bid_value != null) {
      els.arbAnchor.textContent = `Âncora: valor estimado do edital ${money(data.max_bid_value)}`;
    }
    const code = data.viability || "risco";
    const label = data.viability_label || "Risco";
    els.arbViability.textContent = label;
    els.arbViability.className = `viability-pill ${escapeHtml(code)}`;
    const noteBits = [];
    if (data.note) noteBits.push(data.note);
    if (data.has_proportional_estimates) {
      noteBits.push("[Custo Estimado por Proporção de Mercado] em um ou mais itens.");
    }
    els.arbNote.textContent = noteBits.join(" ");

    const lines = Array.isArray(data.line_items) ? data.line_items : [];
    const sources = Array.isArray(data.market_sources) ? data.market_sources : [];
    const hasBreakdown = lines.length > 0 || sources.length > 0;
    if (els.arbBreakdown) {
      els.arbBreakdown.hidden = !hasBreakdown;
    }
    renderItemAccordion(lines);
    if (els.arbSources) {
      els.arbSources.innerHTML = sources
        .map((src) => {
          const store = src.store_name || "Fonte";
          const price = money(src.unit_price_estimate);
          const href = src.url || "#";
          const q = src.query_string || src.product_key || "";
          return `<li>
            <a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(store)}</a>
            <span class="src-meta">${escapeHtml(q)} · est. ${escapeHtml(price)}</span>
          </li>`;
        })
        .join("");
    }
  }

  function renderDetail(item) {
    notice = item;
    document.title = `Apex Holding · ${item.control_number || "Edital"}`;
    els.control.textContent = item.control_number || "—";
    els.summary.textContent = item.executive_summary || item.object_text || "Edital";
    const bits = [];
    if (item.agency_name) bits.push(item.agency_name);
    if (item.municipality) bits.push(item.municipality);
    if (item.uf) bits.push(item.uf);
    if (item.source) bits.push(`fonte ${item.source}`);
    els.meta.textContent = bits.join(" · ");

    if (els.countdown) {
      const cd = (item.countdown_label || "").trim();
      if (cd && cd !== "—") {
        els.countdown.hidden = false;
        els.countdown.textContent = cd;
      } else {
        els.countdown.hidden = true;
      }
    }

    els.open.textContent = formatDt(item.proposal_open_at);
    els.close.textContent = formatDt(item.proposal_close_at);
    const statusLabel =
      item.status === "active"
        ? "Ativa"
        : item.status === "closed"
          ? "Encerrada"
          : item.status_name || "—";
    els.status.innerHTML = `<span class="badge ${item.status === "active" ? "active" : "closed"}">${escapeHtml(statusLabel)}</span>`;
    els.agency.textContent = item.agency_name || "—";
    els.uf.textContent = item.uf || "—";
    if (els.municipality) {
      els.municipality.textContent = item.municipality || "—";
    }
    if (els.logistics) {
      if (item.low_logistics_cost && item.logistics_badge) {
        const dist =
          item.distance_km != null
            ? ` · ${Number(item.distance_km).toLocaleString("pt-BR")} km de Muriaé/MG`
            : "";
        els.logistics.innerHTML = `<span class="badge logistics">${escapeHtml(item.logistics_badge)}</span><span class="muted">${escapeHtml(dist)}</span>`;
      } else if (item.distance_km != null) {
        els.logistics.textContent = `${Number(item.distance_km).toLocaleString("pt-BR")} km de Muriaé/MG`;
      } else {
        els.logistics.textContent = "Sem estimativa logística";
      }
    }
    els.modality.textContent = item.modality_name || "—";
    els.value.textContent = money(item.estimated_value);
    els.object.textContent = item.object_text || "—";
    if (item.complementary_info) {
      els.complement.hidden = false;
      els.complement.textContent = item.complementary_info;
    } else {
      els.complement.hidden = true;
    }
    if (item.source_url) {
      els.pncpLink.hidden = false;
      els.pncpLink.href = item.source_url;
    } else {
      els.pncpLink.hidden = true;
    }
    renderArbitration(item.arbitration || null);
    syncActionButtons();
  }

  function renderAudit(payload) {
    els.auditPanel.hidden = false;
    if (payload.pdf_analyzed) {
      setPdfTrBadge(true, payload.pdf_attachment_title || "");
    }
    if (!payload.ok) {
      const hint = payload.hint
        ? `<p class="muted">${escapeHtml(payload.hint)}</p>`
        : "";
      els.auditBody.innerHTML = `<p class="audit-error">${escapeHtml(payload.error || "Falha na auditoria.")}</p>${hint}`;
      return;
    }
    const alerts = Array.isArray(payload.risk_alerts) ? payload.risk_alerts : [];
    const alertsHtml = alerts.length
      ? `<ul class="risk-alerts">${alerts
          .map((a) => `<li>${escapeHtml(a)}</li>`)
          .join("")}</ul>`
      : "";
    const viability = payload.viability
      ? `<p class="audit-viability">Viabilidade Grok: <strong>${escapeHtml(payload.viability)}</strong></p>`
      : "";
    const priceHint =
      payload.price_suggestion_brl != null
        ? `<div><span class="label">Lance sugerido</span><strong>${escapeHtml(money(payload.price_suggestion_brl))}</strong></div>`
        : "";
    const localHint =
      payload.local_margin_pct != null
        ? `<p class="margin-note">Margem local (arbitrage): ${escapeHtml(pct(payload.local_margin_pct))}${
            payload.grok_margin_pct != null
              ? ` · Grok: ${escapeHtml(pct(payload.grok_margin_pct))}`
              : ""
          }</p>`
        : "";
    const pagamento = payload.condicoes_pagamento
      ? `<article>
          <h3>Condições de Pagamento</h3>
          <p>${escapeHtml(payload.condicoes_pagamento)}</p>
        </article>`
      : "";
    const localExec = payload.local_execucao
      ? `<article>
          <h3>Local de Execução</h3>
          <p>${escapeHtml(payload.local_execucao)}</p>
        </article>`
      : "";
    els.auditBody.innerHTML = `
      <div class="audit-grid">
        <article>
          <h3>Exigências Técnicas</h3>
          <p>${escapeHtml(payload.requisitos_tecnicos || "—")}</p>
        </article>
        <article>
          <h3>Prazos de Entrega</h3>
          <p>${escapeHtml(payload.prazos_entrega || "—")}</p>
        </article>
        ${pagamento}
        ${localExec}
        <article>
          <h3>Riscos Ocultos</h3>
          <p>${escapeHtml(payload.riscos || "—")}</p>
          ${alertsHtml}
        </article>
      </div>
      ${viability}
      <div class="margin-box">
        <div>
          <span class="label">Valor máximo do edital</span>
          <strong>${escapeHtml(money(payload.max_bid_value))}</strong>
        </div>
        <div>
          <span class="label">Estimativa de mercado</span>
          <strong>${escapeHtml(money(payload.market_estimate))}</strong>
        </div>
        <div>
          <span class="label">Margem estimada</span>
          <strong class="margin-pct">${escapeHtml(pct(payload.estimated_margin_pct))}</strong>
        </div>
        ${priceHint}
      </div>
      ${localHint}
      <p class="margin-note">${escapeHtml(payload.margin_note || "")}</p>
      ${
        payload.model
          ? `<p class="audit-meta"><code>${escapeHtml(payload.model)}</code> · <code>${escapeHtml(payload.completion_id || "")}</code>${
              payload.unified ? " · unificado" : ""
            }</p>`
          : ""
      }
    `;
    if (payload.arbitration) {
      renderArbitration(payload.arbitration);
    } else if (payload.estimated_margin_pct != null && notice) {
      storeMargin(notice.control_number, payload.estimated_margin_pct);
    }
  }

  async function runAudit() {
    if (!notice) return;
    els.auditPanel.hidden = false;
    els.auditBody.innerHTML = '<p class="empty">Consultando Grok…</p>';
    try {
      const response = await fetch("/api/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          control_number: notice.control_number,
          object_text: notice.object_text,
          complementary_info: notice.complementary_info,
          agency_name: notice.agency_name,
          uf: notice.uf,
          modality_name: notice.modality_name,
          status_name: notice.status_name,
          estimated_value: notice.estimated_value,
          source_url: notice.source_url,
          matched_terms: notice.matched_terms || [],
        }),
      });
      const payload = await response.json();
      if (response.status === 503 || payload.ok === false) {
        renderAudit({
          ok: false,
          error: payload.error || "Auditoria indisponível (503).",
          hint:
            payload.hint ||
            "Defina XAI_API_KEY no ambiente do Try Live — não é bug de UI.",
        });
        return;
      }
      if (!response.ok && payload.ok !== false) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      renderAudit({ ok: true, ...payload });
    } catch (err) {
      renderAudit({ ok: false, error: err.message || String(err) });
    }
  }

  async function refreshQuotes(control) {
    if (!control) return;
    setQuotesStatus("Atualizando cotações de mercado…", "pending");
    try {
      const response = await fetch(apiBidsPath(control, "quotes"));
      const payload = await response.json();
      if (!response.ok || payload.ok === false) {
        setQuotesStatus(
          payload.error || "Não foi possível atualizar as cotações.",
          "error"
        );
        return;
      }
      if (payload.arbitration) {
        renderArbitration(payload.arbitration);
      }
      if (payload.has_proportional_estimates) {
        setQuotesStatus(
          "Cotações prontas — alguns itens usam [Custo Estimado por Proporção de Mercado].",
          "ok"
        );
      } else {
        setQuotesStatus("Cotações de mercado atualizadas.", "ok");
      }
    } catch (err) {
      setQuotesStatus(err.message || String(err), "error");
    }
  }

  const COPILOT_AUDIT_KEY = "apex.dashboard.copilot_audit";

  function consumeCopilotStash(control) {
    try {
      const raw = sessionStorage.getItem(COPILOT_AUDIT_KEY);
      if (!raw) return null;
      const stash = JSON.parse(raw);
      if (!stash || stash.control_number !== control) return null;
      sessionStorage.removeItem(COPILOT_AUDIT_KEY);
      return stash;
    } catch (_err) {
      return null;
    }
  }

  function applyCopilotStash(stash) {
    if (!stash) return;
    if (els.backLink) {
      els.backLink.href = "/analise";
      els.backLink.textContent = "← Voltar à Análise de Edital";
    }
    const pdfOk =
      !!stash.pdf_analyzed ||
      !!(stash.audit && stash.audit.pdf_analyzed);
    const pdfTitle =
      stash.pdf_attachment_title ||
      (stash.audit && stash.audit.pdf_attachment_title) ||
      "";
    setPdfTrBadge(pdfOk, pdfTitle);
    if (stash.arbitration) {
      renderArbitration(stash.arbitration);
    }
    if (stash.audit) {
      renderAudit({ ...stash.audit, ok: stash.audit.ok !== false, arbitration: stash.arbitration });
    } else if (stash.grok_error) {
      renderAudit({
        ok: false,
        error: stash.grok_error,
        hint: "Cadastro e arbitragem local já estão no dossiê.",
      });
    }
  }

  async function loadDetail() {
    const control = controlFromPath();
    if (!control) {
      els.error.hidden = false;
      els.error.textContent = "Número de controle ausente na URL.";
      return;
    }
    const fromAnalise = /(?:\?|&)from=analise(?:&|$)/.test(location.search || "");
    const stash = consumeCopilotStash(control);
    try {
      // Metadados + margem preliminar (rápido); cotações em background.
      const response = await fetch(apiBidsPath(control));
      const payload = await response.json();
      if (!response.ok) {
        // Fallback: dossiê já processado pelo Copiloto (ainda não no cache de bids).
        if (stash && stash.detail) {
          renderDetail(stash.detail);
          applyCopilotStash(stash);
          refreshQuotes(control);
          return;
        }
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      renderDetail(payload);
      if (stash) applyCopilotStash(stash);
      else if (fromAnalise && els.backLink) {
        els.backLink.href = "/analise";
        els.backLink.textContent = "← Voltar à Análise de Edital";
      }
      // Assíncrono: não bloqueia a pintura inicial do dossiê.
      refreshQuotes(control);
    } catch (err) {
      if (stash && stash.detail) {
        renderDetail(stash.detail);
        applyCopilotStash(stash);
        refreshQuotes(control);
        return;
      }
      els.summary.textContent = "Edital não encontrado";
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
    }
  }

  function runFavoriteToggle() {
    if (!notice || !notice.control_number) return;
    const control = notice.control_number;
    if (favCache.has(control)) {
      favCache.delete(control);
      delete favMetaCache[control];
      persistLocalFavorites();
      fetch("/api/favorites", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "remove", control_number: control }),
      }).catch(() => {});
      setPipelineStatus("Removido das Favoritas.", "ok");
    } else {
      snapshotFavorite(notice);
      favCache.add(control);
      persistLocalFavorites();
      fetch("/api/favorites", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "add", ...favMetaCache[control] }),
      }).catch(() => {});
      setPipelineStatus("Adicionado às Favoritas.", "ok");
    }
    syncActionButtons();
  }

  function runPipelineAdd() {
    if (!notice) return;
    if (!favCache.has(notice.control_number) && !readPipeline()[notice.control_number]) {
      setPipelineStatus("Favoritize o edital antes de enviar ao Pipeline.", "error");
      return;
    }
    addNoticeToPipeline(notice);
    syncActionButtons();
    setPipelineStatus(
      "Edital enviado ao Pipeline · coluna Oportunidades.",
      "ok"
    );
  }

  if (els.auditBtn) {
    els.auditBtn.addEventListener("click", runAudit);
  }
  if (els.favoriteBtn) {
    els.favoriteBtn.addEventListener("click", runFavoriteToggle);
  }
  if (els.pipelineAddBtn) {
    els.pipelineAddBtn.addEventListener("click", runPipelineAdd);
  }
  Promise.all([refreshPipelineCache(), refreshFavoritesCache()]).finally(() => {
    loadDetail();
  });
})();
