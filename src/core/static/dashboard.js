(() => {
  const els = {
    search: document.getElementById("search"),
    dataInicial: document.getElementById("data_inicial"),
    dataFinal: document.getElementById("data_final"),
    status: document.getElementById("status"),
    itOnly: document.getElementById("it_only"),
    reload: document.getElementById("reload"),
    body: document.getElementById("bids-body"),
    summary: document.getElementById("summary"),
    error: document.getElementById("error"),
    dialog: document.getElementById("audit-dialog"),
    auditTitle: document.getElementById("audit-title"),
    auditSubtitle: document.getElementById("audit-subtitle"),
    auditBody: document.getElementById("audit-body"),
  };

  /** @type {Map<string, object>} */
  const rowIndex = new Map();

  function ymdToInput(ymd) {
    if (!ymd || ymd.length !== 8) return "";
    return `${ymd.slice(0, 4)}-${ymd.slice(4, 6)}-${ymd.slice(6, 8)}`;
  }

  function inputToYmd(value) {
    return (value || "").replaceAll("-", "");
  }

  function defaultWindow() {
    const end = new Date();
    const start = new Date();
    start.setDate(end.getDate() - 20);
    const fmt = (d) =>
      `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}`;
    return { start: fmt(start), end: fmt(end) };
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

  function escapeHtml(text) {
    return String(text)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function renderRows(items) {
    rowIndex.clear();
    if (!items.length) {
      els.body.innerHTML =
        '<tr><td colspan="9" class="empty">Nenhuma licitação para os filtros atuais.</td></tr>';
      return;
    }
    els.body.innerHTML = items
      .map((item, index) => {
        const key = item.control_number || `row-${index}`;
        rowIndex.set(key, item);
        const control = item.source_url
          ? `<a href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.control_number || "—")}</a>`
          : escapeHtml(item.control_number || "—");
        const statusClass = item.status === "active" ? "active" : "closed";
        const statusLabel = item.status === "active" ? "Ativa" : "Encerrada";
        const terms = (item.matched_terms || []).join(", ") || "—";
        return `<tr data-control="${escapeHtml(key)}">
          <td>${control}</td>
          <td class="object">${escapeHtml(item.object_text || "—")}</td>
          <td>${escapeHtml(item.agency_name || "—")}</td>
          <td>${escapeHtml(item.uf || "—")}</td>
          <td>${escapeHtml(money(item.estimated_value))}</td>
          <td>${escapeHtml(item.proposal_close_at || "—")}</td>
          <td><span class="badge ${statusClass}">${statusLabel}</span></td>
          <td class="terms">${escapeHtml(terms)}</td>
          <td>
            <button
              type="button"
              class="row-action"
              data-audit="${escapeHtml(key)}"
            >Auditar Edital &amp; Margem</button>
          </td>
        </tr>`;
      })
      .join("");
  }

  function renderAudit(payload) {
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
  }

  async function auditRow(control) {
    const item = rowIndex.get(control);
    if (!item) return;
    els.auditTitle.textContent = item.control_number || "Edital";
    els.auditSubtitle.textContent = item.object_text || "";
    els.auditBody.innerHTML = '<p class="empty">Consultando Grok…</p>';
    if (typeof els.dialog.showModal === "function") {
      els.dialog.showModal();
    } else {
      els.dialog.setAttribute("open", "open");
    }

    try {
      const response = await fetch("/api/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          control_number: item.control_number,
          object_text: item.object_text,
          agency_name: item.agency_name,
          uf: item.uf,
          modality_name: item.modality_name,
          status_name: item.status_name,
          estimated_value: item.estimated_value,
          source_url: item.source_url,
          matched_terms: item.matched_terms || [],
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
      renderAudit({
        ok: false,
        error: err.message || String(err),
      });
    }
  }

  async function loadBids() {
    els.error.hidden = true;
    els.summary.textContent = "Consultando PNCP…";
    els.body.innerHTML =
      '<tr><td colspan="9" class="empty">Carregando…</td></tr>';

    const params = new URLSearchParams({
      data_inicial: inputToYmd(els.dataInicial.value),
      data_final: inputToYmd(els.dataFinal.value),
      search: els.search.value.trim(),
      status: els.status.value,
      it_only: els.itOnly.checked ? "1" : "0",
    });

    try {
      const response = await fetch(`/api/bids?${params.toString()}`);
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      renderRows(payload.items || []);
      const truncated = payload.truncated ? " · varredura truncada" : "";
      const q = els.search.value.trim();
      const via = q ? ` · busca nativa q=${q}` : " · período (sem q)";
      const source = payload.source ? ` · ${payload.source}` : "";
      const fallback = payload.fallback_reason
        ? ` · fallback: ${payload.fallback_reason}`
        : "";
      els.summary.textContent = `${payload.matched} exibidas · ${payload.scanned} lidas · ${payload.pages_read || 0} páginas${truncated}${via}${source}${fallback}`;
    } catch (err) {
      els.body.innerHTML =
        '<tr><td colspan="9" class="empty">Falha ao carregar.</td></tr>';
      els.summary.textContent = "Erro na consulta";
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
    }
  }

  let debounceTimer = null;
  function scheduleReload() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(loadBids, 320);
  }

  const win = defaultWindow();
  els.dataInicial.value = ymdToInput(win.start);
  els.dataFinal.value = ymdToInput(win.end);

  els.reload.addEventListener("click", loadBids);
  els.search.addEventListener("input", scheduleReload);
  els.status.addEventListener("change", loadBids);
  els.itOnly.addEventListener("change", loadBids);
  els.dataInicial.addEventListener("change", loadBids);
  els.dataFinal.addEventListener("change", loadBids);
  els.body.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    const control = target.getAttribute("data-audit");
    if (!control) return;
    auditRow(control);
  });

  loadBids();
})();
