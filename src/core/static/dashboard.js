(() => {
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";

  /** 27 UFs — espelho canônico do select (mantido se o HTML for alterado). */
  const BRAZIL_UFS = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
  ];

  const els = {
    search: document.getElementById("search"),
    uf: document.getElementById("uf"),
    dataInicial: document.getElementById("data_inicial"),
    dataFinal: document.getElementById("data_final"),
    status: document.getElementById("status"),
    itOnly: document.getElementById("it_only"),
    minValue: document.getElementById("min_value"),
    maxValue: document.getElementById("max_value"),
    sort: document.getElementById("sort"),
    favoritesOnly: document.getElementById("favorites_only"),
    reload: document.getElementById("reload"),
    heroSearch: document.getElementById("hero-search"),
    body: document.getElementById("bids-body"),
    summary: document.getElementById("summary"),
    error: document.getElementById("error"),
    metricMatched: document.getElementById("metric-matched"),
    metricActive: document.getElementById("metric-active"),
    metricUfs: document.getElementById("metric-ufs"),
    metricValue: document.getElementById("metric-value"),
    chips: document.getElementById("search-chips"),
    chipsPanel: document.getElementById("chips-panel"),
    filtersPanel: document.getElementById("filters-panel"),
    heroBanner: document.getElementById("hero-banner"),
    favoritesBanner: document.getElementById("favorites-banner"),
    tabExplore: document.getElementById("tab-explore"),
    tabFavorites: document.getElementById("tab-favorites"),
    clearFavorites: document.getElementById("clear-favorites"),
  };

  let lastItems = [];
  let hasLoaded = false;
  let activeTab = "explore";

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

  function ensureUfSelect() {
    const current = els.uf.value || "";
    const options = ['<option value="">Todas as UFs</option>'];
    BRAZIL_UFS.forEach((uf) => {
      const sel = uf === current ? " selected" : "";
      options.push(`<option value="${uf}"${sel}>${uf}</option>`);
    });
    els.uf.innerHTML = options.join("");
  }

  function readFavorites() {
    try {
      const raw = localStorage.getItem(FAVORITES_KEY);
      if (!raw) return new Set();
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return new Set();
      return new Set(parsed.map((item) => String(item)));
    } catch {
      return new Set();
    }
  }

  function writeFavorites(set) {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify([...set]));
  }

  function readFavoritesMeta() {
    try {
      const raw = localStorage.getItem(FAVORITES_META_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function writeFavoritesMeta(meta) {
    localStorage.setItem(FAVORITES_META_KEY, JSON.stringify(meta));
  }

  function snapshotFavorite(item) {
    const control = item.control_number || "";
    if (!control) return;
    const meta = readFavoritesMeta();
    meta[control] = {
      control_number: control,
      executive_summary: item.executive_summary || "",
      agency_name: item.agency_name || "",
      uf: item.uf || "",
      estimated_value: item.estimated_value,
      proposal_close_at: item.proposal_close_at || "",
      status: item.status || "active",
      detail_path: item.detail_path || `/bidding/${encodeURIComponent(control)}`,
    };
    writeFavoritesMeta(meta);
  }

  function removeFavoriteMeta(control) {
    const meta = readFavoritesMeta();
    delete meta[control];
    writeFavoritesMeta(meta);
  }

  function toggleFavorite(control, item) {
    const set = readFavorites();
    if (set.has(control)) {
      set.delete(control);
      removeFavoriteMeta(control);
    } else {
      set.add(control);
      if (item) snapshotFavorite(item);
      else {
        const found = lastItems.find((row) => row.control_number === control);
        if (found) snapshotFavorite(found);
      }
    }
    writeFavorites(set);
    return set.has(control);
  }

  function favoriteItemsFromStorage() {
    const favs = readFavorites();
    const meta = readFavoritesMeta();
    const fromLast = lastItems.filter((item) => favs.has(item.control_number || ""));
    const seen = new Set(fromLast.map((i) => i.control_number));
    const extras = [...favs]
      .filter((c) => !seen.has(c) && meta[c])
      .map((c) => meta[c]);
    return [...fromLast, ...extras];
  }

  function zeroMetrics() {
    els.metricMatched.textContent = "0";
    els.metricActive.textContent = "0";
    els.metricUfs.textContent = "0";
    els.metricValue.textContent = money(0);
  }

  function renderMetrics(metrics) {
    const m = metrics || {};
    els.metricMatched.textContent =
      m.matched != null ? String(m.matched) : "0";
    els.metricActive.textContent = m.active != null ? String(m.active) : "0";
    els.metricUfs.textContent = m.uf_count != null ? String(m.uf_count) : "0";
    els.metricValue.textContent =
      m.total_estimated_value != null
        ? money(m.total_estimated_value)
        : money(0);
  }

  function idleMessage() {
    if (activeTab === "favorites") {
      return "Nenhum favorito salvo. Marque ★ em um edital na aba Explorar.";
    }
    return "Use a busca ou um atalho para carregar oportunidades no PNCP.";
  }

  function showIdleState() {
    hasLoaded = false;
    lastItems = [];
    zeroMetrics();
    els.summary.textContent =
      activeTab === "favorites" ? "Favoritos locais" : "Pronto para buscar";
    els.error.hidden = true;
    els.body.innerHTML = `<tr><td colspan="9" class="empty">${idleMessage()}</td></tr>`;
    setActiveChip(null);
  }

  function renderRows(items) {
    const rows =
      activeTab === "favorites" ? favoriteItemsFromStorage() : items;
    if (!rows.length) {
      els.body.innerHTML = `<tr><td colspan="9" class="empty">${
        activeTab === "favorites"
          ? idleMessage()
          : hasLoaded
            ? "Nenhuma licitação para os filtros atuais."
            : idleMessage()
      }</td></tr>`;
      return;
    }
    const favs = readFavorites();
    els.body.innerHTML = rows
      .map((item) => {
        const control = item.control_number || "";
        const path =
          item.detail_path ||
          `/bidding/${encodeURIComponent(control)}`;
        const statusClass = item.status === "active" ? "active" : "closed";
        const statusLabel = item.status === "active" ? "Ativa" : "Encerrada";
        const summary = item.executive_summary || "—";
        const starred = favs.has(control);
        return `<tr data-control="${escapeHtml(control)}">
          <td class="fav-col">
            <button
              type="button"
              class="fav-btn${starred ? " is-on" : ""}"
              data-fav="${escapeHtml(control)}"
              aria-pressed="${starred ? "true" : "false"}"
              title="${starred ? "Remover dos favoritos" : "Salvar favorito"}"
            >${starred ? "★" : "☆"}</button>
          </td>
          <td class="control">
            <a class="control-link" href="${escapeHtml(path)}">${escapeHtml(control || "—")}</a>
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

  function setActiveChip(query) {
    if (!els.chips) return;
    els.chips.querySelectorAll(".chip").forEach((chip) => {
      const active = query != null && chip.dataset.q === query;
      chip.classList.toggle("is-active", active);
    });
  }

  function setTab(tab) {
    activeTab = tab === "favorites" ? "favorites" : "explore";
    els.favoritesOnly.checked = activeTab === "favorites";
    els.tabExplore.classList.toggle("is-active", activeTab === "explore");
    els.tabFavorites.classList.toggle("is-active", activeTab === "favorites");
    els.tabExplore.setAttribute("aria-selected", activeTab === "explore" ? "true" : "false");
    els.tabFavorites.setAttribute(
      "aria-selected",
      activeTab === "favorites" ? "true" : "false"
    );
    const showExplore = activeTab === "explore";
    if (els.heroBanner) els.heroBanner.hidden = !showExplore;
    if (els.filtersPanel) els.filtersPanel.hidden = !showExplore;
    if (els.chipsPanel) els.chipsPanel.hidden = !showExplore;
    if (els.favoritesBanner) els.favoritesBanner.hidden = showExplore;

    if (activeTab === "favorites") {
      const favs = favoriteItemsFromStorage();
      els.summary.textContent = `${favs.length} favorito(s) · localStorage`;
      els.metricMatched.textContent = String(favs.length);
      renderRows(favs);
    } else if (hasLoaded) {
      renderRows(lastItems);
    } else {
      showIdleState();
    }
  }

  async function loadBids() {
    if (activeTab === "favorites") {
      setTab("explore");
    }
    els.error.hidden = true;
    els.summary.textContent = "Consultando PNCP…";
    els.body.innerHTML =
      '<tr><td colspan="9" class="empty">Carregando…</td></tr>';

    const params = new URLSearchParams({
      data_inicial: inputToYmd(els.dataInicial.value),
      data_final: inputToYmd(els.dataFinal.value),
      search: els.search.value.trim(),
      status: els.status.value,
      uf: els.uf.value.trim(),
      it_only: els.itOnly.checked ? "1" : "0",
      sort: els.sort.value || "close_asc",
    });
    const minVal = (els.minValue.value || "").trim();
    const maxVal = (els.maxValue.value || "").trim();
    if (minVal) params.set("min_value", minVal);
    if (maxVal) params.set("max_value", maxVal);

    try {
      const response = await fetch(`/api/bids?${params.toString()}`);
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      hasLoaded = true;
      lastItems = payload.items || [];
      // Mantém as 27 UFs explícitas; não substitui pelo subset do payload.
      ensureUfSelect();
      if (params.get("uf")) els.uf.value = params.get("uf");
      renderMetrics(payload.metrics);
      renderRows(lastItems);
      const truncated = payload.truncated ? " · truncado" : "";
      const q = els.search.value.trim();
      const uf = els.uf.value.trim();
      const via = q ? ` · q=${q}` : uf ? ` · uf=${uf}` : " · período";
      const source = payload.source ? ` · ${payload.source}` : "";
      const fallback = payload.fallback_reason ? " · fallback" : "";
      els.summary.textContent = `${payload.matched} · ${payload.scanned} lidas${truncated}${via}${source}${fallback}`;
      setActiveChip(q || null);
    } catch (err) {
      els.body.innerHTML =
        '<tr><td colspan="9" class="empty">Falha ao carregar.</td></tr>';
      els.summary.textContent = "Erro na consulta";
      zeroMetrics();
      lastItems = [];
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
    }
  }

  let debounceTimer = null;
  function scheduleReload() {
    if (!hasLoaded && !(els.search.value || "").trim()) return;
    if (activeTab === "favorites") return;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(loadBids, 320);
  }

  function runChipSearch(query) {
    els.search.value = query;
    setActiveChip(query);
    loadBids();
  }

  const win = defaultWindow();
  els.dataInicial.value = ymdToInput(win.start);
  els.dataFinal.value = ymdToInput(win.end);
  ensureUfSelect();

  if (els.heroSearch) {
    els.heroSearch.addEventListener("submit", (event) => {
      event.preventDefault();
      clearTimeout(debounceTimer);
      loadBids();
    });
  }
  els.reload.addEventListener("click", (event) => {
    event.preventDefault();
    clearTimeout(debounceTimer);
    loadBids();
  });
  els.search.addEventListener("input", scheduleReload);
  els.search.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      clearTimeout(debounceTimer);
      loadBids();
    }
  });
  els.uf.addEventListener("change", () => {
    if (hasLoaded || els.uf.value) loadBids();
  });
  els.status.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });
  els.itOnly.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });
  els.dataInicial.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });
  els.dataFinal.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });
  els.minValue.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });
  els.maxValue.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });
  els.sort.addEventListener("change", () => {
    if (hasLoaded) loadBids();
  });

  els.tabExplore.addEventListener("click", () => setTab("explore"));
  els.tabFavorites.addEventListener("click", () => setTab("favorites"));
  if (els.clearFavorites) {
    els.clearFavorites.addEventListener("click", () => {
      writeFavorites(new Set());
      writeFavoritesMeta({});
      setTab("favorites");
    });
  }

  if (els.chips) {
    els.chips.addEventListener("click", (event) => {
      const chip = event.target.closest(".chip");
      if (!chip || !els.chips.contains(chip)) return;
      runChipSearch(chip.dataset.q || "");
    });
  }

  els.body.addEventListener("click", (event) => {
    const btn = event.target.closest(".fav-btn");
    if (!btn || !els.body.contains(btn)) return;
    event.preventDefault();
    const control = btn.getAttribute("data-fav") || "";
    if (!control) return;
    const item =
      lastItems.find((row) => row.control_number === control) ||
      favoriteItemsFromStorage().find((row) => row.control_number === control);
    const on = toggleFavorite(control, item);
    btn.classList.toggle("is-on", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.title = on ? "Remover dos favoritos" : "Salvar favorito";
    btn.textContent = on ? "★" : "☆";
    if (activeTab === "favorites") renderRows([]);
  });

  // Carga inicial limpa: sem fetch automático de /api/bids.
  showIdleState();
})();
