(() => {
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
    auditBtn: document.getElementById("audit-btn"),
    dispatchBtn: document.getElementById("dispatch-btn"),
    pncpLink: document.getElementById("pncp-link"),
    auditPanel: document.getElementById("audit-panel"),
    auditBody: document.getElementById("audit-body"),
    arbMargin: document.getElementById("arb-margin"),
    arbCost: document.getElementById("arb-cost"),
    arbViability: document.getElementById("arb-viability"),
    arbNote: document.getElementById("arb-note"),
    arbBreakdown: document.getElementById("arb-breakdown"),
    arbLines: document.getElementById("arb-lines"),
    arbSources: document.getElementById("arb-sources"),
    dispatchStatus: document.getElementById("dispatch-status"),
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
    return path.slice(prefix.length).replace(/\/$/, "");
  }

  function renderArbitration(panel) {
    arbitration = panel || null;
    const data = panel || {};
    els.arbMargin.textContent = pct(data.estimated_gross_margin_pct);
    els.arbCost.textContent = money(data.estimated_acquisition_cost);
    const code = data.viability || "risco";
    const label = data.viability_label || "Risco";
    els.arbViability.textContent = label;
    els.arbViability.className = `viability-pill ${escapeHtml(code)}`;
    els.arbNote.textContent = data.note || "";

    const lines = Array.isArray(data.line_items) ? data.line_items : [];
    const sources = Array.isArray(data.market_sources) ? data.market_sources : [];
    const hasBreakdown = lines.length > 0 || sources.length > 0;
    if (els.arbBreakdown) {
      els.arbBreakdown.hidden = !hasBreakdown;
    }
    if (els.arbLines) {
      els.arbLines.innerHTML = lines
        .map((item) => {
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
          const label = item.query_string || item.product_key || "item";
          return `<li>
            <span>
              ${escapeHtml(label)} · qtd ${escapeHtml(String(qty))}
              <span class="src-meta">órgão ${escapeHtml(organUnit)}/un · total ${escapeHtml(organTotal)} · mercado ${escapeHtml(marketUnit)} · margem ${escapeHtml(mPct)}</span>
            </span>
            <strong>${escapeHtml(marketTotal)}</strong>
          </li>`;
        })
        .join("");
    }
    if (els.arbSources) {
      els.arbSources.innerHTML = sources
        .map((src) => {
          const store = src.store_name || "Fonte";
          const price = money(src.unit_price_estimate);
          const href = src.url || "#";
          return `<li>
            <a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(store)}</a>
            <span class="src-meta">${escapeHtml(src.product_key || "")} · est. ${escapeHtml(price)}</span>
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
    if (item.uf) bits.push(item.uf);
    if (item.source) bits.push(`fonte ${item.source}`);
    els.meta.textContent = bits.join(" · ");
    els.open.textContent = formatDt(item.proposal_open_at);
    const closeBase = formatDt(item.proposal_close_at);
    const cd = (item.countdown_label || "").trim();
    els.close.textContent =
      cd && cd !== "—" ? (closeBase !== "—" ? `${closeBase} · ${cd}` : cd) : closeBase;
    const statusLabel = item.status === "active" ? "Ativa" : item.status === "closed" ? "Encerrada" : item.status_name || "—";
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
        els.logistics.textContent = "Município fora do dataset / sem estimativa";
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
  }

  function renderAudit(payload) {
    els.auditPanel.hidden = false;
    if (!payload.ok) {
      els.auditBody.innerHTML = `<p class="audit-error">${escapeHtml(payload.error || "Falha na auditoria.")}</p>`;
      return;
    }
    els.auditBody.innerHTML = `
      <div class="audit-grid">
        <article>
          <h3>Requisitos Técnicos</h3>
          <p>${escapeHtml(payload.requisitos_tecnicos || "—")}</p>
        </article>
        <article>
          <h3>Prazos de Entrega</h3>
          <p>${escapeHtml(payload.prazos_entrega || "—")}</p>
        </article>
        <article>
          <h3>Riscos</h3>
          <p>${escapeHtml(payload.riscos || "—")}</p>
        </article>
      </div>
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
      </div>
      <p class="margin-note">${escapeHtml(payload.margin_note || "")}</p>
      ${
        payload.model
          ? `<p class="audit-meta"><code>${escapeHtml(payload.model)}</code> · <code>${escapeHtml(payload.completion_id || "")}</code></p>`
          : ""
      }
    `;
    if (payload.arbitration) {
      renderArbitration(payload.arbitration);
    }
  }

  function setDispatchStatus(message, kind) {
    els.dispatchStatus.hidden = !message;
    els.dispatchStatus.textContent = message || "";
    els.dispatchStatus.className = `dispatch-status${kind ? ` ${kind}` : ""}`;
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
      if (!response.ok && payload.ok !== false) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      if (payload.ok === false) {
        renderAudit({ ok: false, error: payload.error || "Auditoria indisponível." });
        return;
      }
      renderAudit({ ok: true, ...payload });
    } catch (err) {
      renderAudit({ ok: false, error: err.message || String(err) });
    }
  }

  async function runDispatch() {
    if (!notice) return;
    els.dispatchBtn.disabled = true;
    setDispatchStatus("Enviando para o Slack…", "pending");
    try {
      const body = {
        control_number: notice.control_number,
        object_text: notice.object_text,
        complementary_info: notice.complementary_info,
        agency_name: notice.agency_name,
        uf: notice.uf,
        modality_name: notice.modality_name,
        status_name: notice.status_name,
        estimated_value: notice.estimated_value,
        proposal_open_at: notice.proposal_open_at,
        proposal_close_at: notice.proposal_close_at,
        source_url: notice.source_url,
        matched_terms: notice.matched_terms || [],
        public_base_url: window.location.origin,
      };
      if (arbitration && arbitration.estimated_acquisition_cost != null) {
        body.estimated_acquisition_cost = arbitration.estimated_acquisition_cost;
      }
      const response = await fetch("/api/dispatch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const payload = await response.json();
      if (!response.ok || payload.ok === false) {
        setDispatchStatus(
          payload.error || "Não foi possível despachar para o Slack.",
          "error"
        );
        return;
      }
      setDispatchStatus("Oportunidade despachada para o Slack.", "ok");
    } catch (err) {
      setDispatchStatus(err.message || String(err), "error");
    } finally {
      els.dispatchBtn.disabled = false;
    }
  }

  async function loadDetail() {
    const control = controlFromPath();
    if (!control) {
      els.error.hidden = false;
      els.error.textContent = "Número de controle ausente na URL.";
      return;
    }
    try {
      const response = await fetch(`/api/bids/${encodeURIComponent(control)}`);
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      renderDetail(payload);
    } catch (err) {
      els.summary.textContent = "Edital não encontrado";
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
    }
  }

  els.auditBtn.addEventListener("click", runAudit);
  els.dispatchBtn.addEventListener("click", runDispatch);
  loadDetail();
})();
