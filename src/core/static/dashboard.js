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
  };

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

  function escapeHtml(text) {
    return String(text)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function renderRows(items) {
    if (!items.length) {
      els.body.innerHTML =
        '<tr><td colspan="8" class="empty">Nenhuma licitação para os filtros atuais.</td></tr>';
      return;
    }
    els.body.innerHTML = items
      .map((item) => {
        const control = item.source_url
          ? `<a href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.control_number || "—")}</a>`
          : escapeHtml(item.control_number || "—");
        const statusClass = item.status === "active" ? "active" : "closed";
        const statusLabel = item.status === "active" ? "Ativa" : "Encerrada";
        const terms = (item.matched_terms || []).join(", ") || "—";
        return `<tr>
          <td>${control}</td>
          <td class="object">${escapeHtml(item.object_text || "—")}</td>
          <td>${escapeHtml(item.agency_name || "—")}</td>
          <td>${escapeHtml(item.uf || "—")}</td>
          <td>${escapeHtml(money(item.estimated_value))}</td>
          <td>${escapeHtml(item.proposal_close_at || "—")}</td>
          <td><span class="badge ${statusClass}">${statusLabel}</span></td>
          <td class="terms">${escapeHtml(terms)}</td>
        </tr>`;
      })
      .join("");
  }

  async function loadBids() {
    els.error.hidden = true;
    els.summary.textContent = "Consultando PNCP…";
    els.body.innerHTML =
      '<tr><td colspan="8" class="empty">Carregando…</td></tr>';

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
      els.summary.textContent = `${payload.matched} exibidas · ${payload.scanned} lidas · ${payload.pages_read || 0} páginas${truncated}`;
    } catch (err) {
      els.body.innerHTML =
        '<tr><td colspan="8" class="empty">Falha ao carregar.</td></tr>';
      els.summary.textContent = "Erro na consulta";
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
    }
  }

  let debounceTimer = null;
  function scheduleReload() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(loadBids, 280);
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

  loadBids();
})();
