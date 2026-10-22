(() => {
  const els = {
    search: document.getElementById("search"),
    uf: document.getElementById("uf"),
    dataInicial: document.getElementById("data_inicial"),
    dataFinal: document.getElementById("data_final"),
    status: document.getElementById("status"),
    itOnly: document.getElementById("it_only"),
    reload: document.getElementById("reload"),
    body: document.getElementById("bids-body"),
    summary: document.getElementById("summary"),
    error: document.getElementById("error"),
    metricMatched: document.getElementById("metric-matched"),
    metricActive: document.getElementById("metric-active"),
    metricUfs: document.getElementById("metric-ufs"),
    metricValue: document.getElementById("metric-value"),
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

  function formatClose(value) {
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

  function populateUfs(available, selected) {
    const current = selected || els.uf.value || "";
    const options = ['<option value="">Todas</option>'];
    (available || []).forEach((uf) => {
      const sel = uf === current ? " selected" : "";
      options.push(
        `<option value="${escapeHtml(uf)}"${sel}>${escapeHtml(uf)}</option>`
      );
    });
    if (current && !(available || []).includes(current)) {
      options.push(
        `<option value="${escapeHtml(current)}" selected>${escapeHtml(current)}</option>`
      );
    }
    els.uf.innerHTML = options.join("");
  }

  function renderMetrics(metrics) {
    const m = metrics || {};
    els.metricMatched.textContent =
      m.matched != null ? String(m.matched) : "—";
    els.metricActive.textContent = m.active != null ? String(m.active) : "—";
    els.metricUfs.textContent = m.uf_count != null ? String(m.uf_count) : "—";
    els.metricValue.textContent = money(m.total_estimated_value);
  }

  function renderRows(items) {
    if (!items.length) {
      els.body.innerHTML =
        '<tr><td colspan="8" class="empty">Nenhuma licitação para os filtros atuais.</td></tr>';
      return;
    }
    els.body.innerHTML = items
      .map((item) => {
        const path =
          item.detail_path ||
          `/bidding/${encodeURIComponent(item.control_number || "")}`;
        const statusClass = item.status === "active" ? "active" : "closed";
        const statusLabel = item.status === "active" ? "Ativa" : "Encerrada";
        const summary = item.executive_summary || "—";
        return `<tr>
          <td class="control">
            <a class="control-link" href="${escapeHtml(path)}">${escapeHtml(item.control_number || "—")}</a>
          </td>
          <td class="summary">
            <a class="control-link" href="${escapeHtml(path)}">${escapeHtml(summary)}</a>
          </td>
          <td>${escapeHtml(item.agency_name || "—")}</td>
          <td>${escapeHtml(item.uf || "—")}</td>
          <td>${escapeHtml(money(item.estimated_value))}</td>
          <td>${escapeHtml(formatClose(item.proposal_close_at))}</td>
          <td><span class="badge ${statusClass}">${statusLabel}</span></td>
          <td>
            <a class="ghost-link row-action" href="${escapeHtml(path)}">Abrir</a>
          </td>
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
      uf: els.uf.value.trim(),
      it_only: els.itOnly.checked ? "1" : "0",
    });

    try {
      const response = await fetch(`/api/bids?${params.toString()}`);
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      populateUfs(payload.available_ufs || [], els.uf.value);
      renderMetrics(payload.metrics);
      renderRows(payload.items || []);
      const truncated = payload.truncated ? " · truncado" : "";
      const q = els.search.value.trim();
      const via = q ? ` · q=${q}` : " · período";
      const source = payload.source ? ` · ${payload.source}` : "";
      const fallback = payload.fallback_reason
        ? ` · fallback`
        : "";
      els.summary.textContent = `${payload.matched} · ${payload.scanned} lidas${truncated}${via}${source}${fallback}`;
    } catch (err) {
      els.body.innerHTML =
        '<tr><td colspan="8" class="empty">Falha ao carregar.</td></tr>';
      els.summary.textContent = "Erro na consulta";
      renderMetrics({});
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
  els.uf.addEventListener("change", loadBids);
  els.status.addEventListener("change", loadBids);
  els.itOnly.addEventListener("change", loadBids);
  els.dataInicial.addEventListener("change", loadBids);
  els.dataFinal.addEventListener("change", loadBids);

  loadBids();
})();
