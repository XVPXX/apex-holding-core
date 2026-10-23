(() => {
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";
  const PIPELINE_KEY = "apex.dashboard.pipeline";
  const DEFAULT_END_HORIZON_DAYS = 60;

  /** 27 UFs — espelho canônico do select (mantido se o HTML for alterado). */
  const BRAZIL_UFS = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
  ];

  const PIPELINE_STAGES = ["identificada", "cotada", "proposta"];

  const els = {
    search: document.getElementById("search"),
    uf: document.getElementById("uf"),
    dataInicial: document.getElementById("data_inicial"),
    dataFinal: document.getElementById("data_final"),
    status: document.getElementById("status"),
    minValue: document.getElementById("min_value"),
    maxValue: document.getElementById("max_value"),
    sort: document.getElementById("sort"),
    favoritesOnly: document.getElementById("favorites_only"),
    reload: document.getElementById("reload"),
    heroSearch: document.getElementById("hero-search"),
    body: document.getElementById("bids-body"),
    favoritesBody: document.getElementById("favorites-body"),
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
    clearFavorites: document.getElementById("clear-favorites"),
    navItems: document.querySelectorAll(".nav-item"),
    viewPanels: document.querySelectorAll(".view-panel"),
    kanbanIdentificada: document.getElementById("kanban-identificada"),
    kanbanCotada: document.getElementById("kanban-cotada"),
    kanbanProposta: document.getElementById("kanban-proposta"),
    slackStatus: document.getElementById("slack-status"),
    slackWebhook: document.getElementById("slack-webhook-masked"),
    slackDetail: document.getElementById("slack-detail"),
    alertThreshold: document.getElementById("alert-threshold"),
  };

  let lastItems = [];
  let hasLoaded = false;
  let activeView = "radar";

  /** YYYYMMDD → DD/MM/AAAA (exibição BR na UI). */
  function ymdToBr(ymd) {
    if (!ymd || ymd.length !== 8) return "";
    return `${ymd.slice(6, 8)}/${ymd.slice(4, 6)}/${ymd.slice(0, 4)}`;
  }

  /**
   * Converte valor do campo de data (DD/MM/AAAA, D/M/AAAA, YYYY-MM-DD ou YYYYMMDD)
   * para YYYYMMDD canônico enviado à API. Vazio → "".
   */
  function inputToYmd(value) {
    const text = (value || "").trim();
    if (!text) return "";
    if (/^\d{8}$/.test(text)) return text;
    const iso = text.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (iso) return `${iso[1]}${iso[2]}${iso[3]}`;
    const br = text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
    if (br) {
      const day = br[1].padStart(2, "0");
      const month = br[2].padStart(2, "0");
      return `${br[3]}${month}${day}`;
    }
    return text.replaceAll(/[^\d]/g, "").slice(0, 8);
  }

  /** Máscara leve DD/MM/AAAA enquanto digita. */
  function maskBrDate(raw) {
    const digits = String(raw || "").replaceAll(/\D/g, "").slice(0, 8);
    if (digits.length <= 2) return digits;
    if (digits.length <= 4) return `${digits.slice(0, 2)}/${digits.slice(2)}`;
    return `${digits.slice(0, 2)}/${digits.slice(2, 4)}/${digits.slice(4)}`;
  }

  /** Data final padrão = hoje + 60 dias (PNCP YYYYMMDD). */
  function defaultEndYmd() {
    const end = new Date();
    end.setDate(end.getDate() + DEFAULT_END_HORIZON_DAYS);
    return `${end.getFullYear()}${String(end.getMonth() + 1).padStart(2, "0")}${String(end.getDate()).padStart(2, "0")}`;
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
      ensurePipelineEntry(control, item || foundItem(control));
    }
    writeFavorites(set);
    return set.has(control);
  }

  function foundItem(control) {
    return (
      lastItems.find((row) => row.control_number === control) ||
      favoriteItemsFromStorage().find((row) => row.control_number === control) ||
      null
    );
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

  function readPipeline() {
    try {
      const raw = localStorage.getItem(PIPELINE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function writePipeline(map) {
    localStorage.setItem(PIPELINE_KEY, JSON.stringify(map));
  }

  function ensurePipelineEntry(control, item) {
    if (!control) return;
    const map = readPipeline();
    if (map[control]) return;
    map[control] = {
      control_number: control,
      stage: "identificada",
      executive_summary: (item && item.executive_summary) || "",
      agency_name: (item && item.agency_name) || "",
      uf: (item && item.uf) || "",
      estimated_value: item ? item.estimated_value : null,
      detail_path:
        (item && item.detail_path) ||
        `/bidding/${encodeURIComponent(control)}`,
    };
    writePipeline(map);
  }

  function setPipelineStage(control, stage) {
    if (!PIPELINE_STAGES.includes(stage)) return;
    const map = readPipeline();
    if (!map[control]) {
      ensurePipelineEntry(control, foundItem(control));
    }
    const next = readPipeline();
    if (!next[control]) return;
    next[control].stage = stage;
    writePipeline(next);
    renderPipeline();
  }

  function removePipelineEntry(control) {
    const map = readPipeline();
    delete map[control];
    writePipeline(map);
    renderPipeline();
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
    if (activeView === "favorites") {
      return "Nenhum favorito salvo. Marque ★ em um edital no Radar.";
    }
    return "Use a busca ou um atalho para carregar oportunidades no PNCP.";
  }

  function setSummary(text) {
    if (els.summary) els.summary.textContent = text;
  }

  function showIdleState() {
    hasLoaded = false;
    lastItems = [];
    zeroMetrics();
    setSummary(
      activeView === "favorites" ? "Favoritos locais" : "Pronto para buscar"
    );
    els.error.hidden = true;
    els.body.innerHTML = `<tr><td colspan="9" class="empty">${idleMessage()}</td></tr>`;
    setActiveChip(null);
  }

  function rowHtml(item, favs) {
    const control = item.control_number || "";
    const path =
      item.detail_path || `/bidding/${encodeURIComponent(control)}`;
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
  }

  function renderRows(items) {
    const favs = readFavorites();
    if (!items.length) {
      els.body.innerHTML = `<tr><td colspan="9" class="empty">${
        hasLoaded
          ? "Nenhuma licitação para os filtros atuais."
          : idleMessage()
      }</td></tr>`;
      return;
    }
    els.body.innerHTML = items.map((item) => rowHtml(item, favs)).join("");
  }

  function renderFavorites() {
    if (!els.favoritesBody) return;
    const rows = favoriteItemsFromStorage();
    const favs = readFavorites();
    if (!rows.length) {
      els.favoritesBody.innerHTML = `<tr><td colspan="9" class="empty">${idleMessage()}</td></tr>`;
      setSummary("0 favorito(s) · localStorage");
      return;
    }
    els.favoritesBody.innerHTML = rows.map((item) => rowHtml(item, favs)).join("");
    setSummary(`${rows.length} favorito(s) · localStorage`);
  }

  function renderPipeline() {
    const map = readPipeline();
    const byStage = { identificada: [], cotada: [], proposta: [] };
    Object.values(map).forEach((entry) => {
      const stage = PIPELINE_STAGES.includes(entry.stage)
        ? entry.stage
        : "identificada";
      byStage[stage].push(entry);
    });

    function cardsHtml(list, stage) {
      if (!list.length) {
        return '<p class="kanban-empty">Nenhum pregão nesta etapa.</p>';
      }
      return list
        .map((entry) => {
          const control = entry.control_number || "";
          const path =
            entry.detail_path ||
            `/bidding/${encodeURIComponent(control)}`;
          const moves = PIPELINE_STAGES.filter((s) => s !== stage)
            .map(
              (s) =>
                `<button type="button" class="ghost" data-pipe-move="${escapeHtml(control)}" data-stage="${s}">→ ${
                  s === "identificada"
                    ? "Identificada"
                    : s === "cotada"
                      ? "Cotada"
                      : "Proposta"
                }</button>`
            )
            .join("");
          return `<article class="kanban-card" data-control="${escapeHtml(control)}">
            <p class="kc-title">${escapeHtml(entry.executive_summary || control || "—")}</p>
            <p class="kc-meta">${escapeHtml(control)} · ${escapeHtml(entry.uf || "—")} · ${escapeHtml(money(entry.estimated_value))}</p>
            <div class="kc-actions">
              <a class="ghost-link" href="${escapeHtml(path)}">Abrir</a>
              ${moves}
              <button type="button" class="ghost" data-pipe-remove="${escapeHtml(control)}">Remover</button>
            </div>
          </article>`;
        })
        .join("");
    }

    if (els.kanbanIdentificada) {
      els.kanbanIdentificada.innerHTML = cardsHtml(
        byStage.identificada,
        "identificada"
      );
    }
    if (els.kanbanCotada) {
      els.kanbanCotada.innerHTML = cardsHtml(byStage.cotada, "cotada");
    }
    if (els.kanbanProposta) {
      els.kanbanProposta.innerHTML = cardsHtml(byStage.proposta, "proposta");
    }
    const total = Object.keys(map).length;
    setSummary(`${total} no pipeline · localStorage`);
  }

  async function loadIntegrations() {
    if (!els.slackStatus) return;
    try {
      const response = await fetch("/api/integrations");
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      const slack = payload.slack || {};
      els.slackStatus.textContent = slack.configured
        ? "Status: configurado"
        : `Status: ${slack.status || "ausente"}`;
      els.slackWebhook.textContent = slack.webhook_masked || "(não configurado)";
      if (els.slackDetail) els.slackDetail.textContent = slack.detail || "";
      const rules = payload.alert_rules || {};
      if (els.alertThreshold && rules.margin_threshold_pct != null) {
        els.alertThreshold.textContent = `> ${rules.margin_threshold_pct}%`;
      }
      setSummary("Integrações · status seguro");
    } catch (err) {
      els.slackStatus.textContent = "Status: erro ao carregar";
      if (els.slackDetail) {
        els.slackDetail.textContent = err.message || String(err);
      }
    }
  }

  function setActiveChip(query) {
    if (!els.chips) return;
    els.chips.querySelectorAll(".chip").forEach((chip) => {
      const active = query != null && chip.dataset.q === query;
      chip.classList.toggle("is-active", active);
    });
  }

  function setView(view) {
    const allowed = ["radar", "favorites", "pipeline", "settings"];
    activeView = allowed.includes(view) ? view : "radar";
    if (els.favoritesOnly) {
      els.favoritesOnly.checked = activeView === "favorites";
    }
    els.navItems.forEach((btn) => {
      const on = btn.dataset.view === activeView;
      btn.classList.toggle("is-active", on);
      if (on) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    els.viewPanels.forEach((panel) => {
      const on = panel.dataset.view === activeView;
      panel.hidden = !on;
      panel.classList.toggle("is-active", on);
    });

    if (activeView === "favorites") {
      renderFavorites();
    } else if (activeView === "pipeline") {
      renderPipeline();
    } else if (activeView === "settings") {
      loadIntegrations();
    } else if (hasLoaded) {
      renderRows(lastItems);
      setSummary("Radar · resultados em memória");
    } else {
      showIdleState();
    }
  }

  async function loadBids() {
    if (activeView !== "radar") {
      setView("radar");
    }
    els.error.hidden = true;
    setSummary("Consultando PNCP…");
    els.body.innerHTML =
      '<tr><td colspan="9" class="empty">Carregando…</td></tr>';

    const dataFinal =
      inputToYmd(els.dataFinal.value) || defaultEndYmd();
    const params = new URLSearchParams({
      data_inicial: inputToYmd(els.dataInicial.value),
      data_final: dataFinal,
      search: els.search.value.trim(),
      status: els.status.value,
      uf: els.uf.value.trim(),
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
      setSummary(
        `${payload.matched} · ${payload.scanned} lidas${truncated}${via}${source}${fallback}`
      );
      setActiveChip(q || null);
    } catch (err) {
      els.body.innerHTML =
        '<tr><td colspan="9" class="empty">Falha ao carregar.</td></tr>';
      setSummary("Erro na consulta");
      zeroMetrics();
      lastItems = [];
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
    }
  }

  let debounceTimer = null;
  function scheduleReload() {
    if (!hasLoaded && !(els.search.value || "").trim()) return;
    if (activeView !== "radar") return;
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(loadBids, 320);
  }

  function runChipSearch(query) {
    els.search.value = query;
    setActiveChip(query);
    loadBids();
  }

  function onFavClick(event, container) {
    const btn = event.target.closest(".fav-btn");
    if (!btn || !container.contains(btn)) return;
    event.preventDefault();
    const control = btn.getAttribute("data-fav") || "";
    if (!control) return;
    const item = foundItem(control);
    const on = toggleFavorite(control, item);
    btn.classList.toggle("is-on", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.title = on ? "Remover dos favoritos" : "Salvar favorito";
    btn.textContent = on ? "★" : "☆";
    if (activeView === "favorites") renderFavorites();
    if (activeView === "pipeline") renderPipeline();
  }

  // DATA INICIAL vazia; DATA FINAL = hoje + 60 dias (exibida DD/MM/AAAA).
  els.dataInicial.value = "";
  els.dataFinal.value = ymdToBr(defaultEndYmd());
  ensureUfSelect();

  function onDateInput(event) {
    const el = event.target;
    const start = el.selectionStart;
    const before = el.value;
    el.value = maskBrDate(el.value);
    if (typeof start === "number" && el.value.length >= before.length) {
      el.setSelectionRange(el.value.length, el.value.length);
    }
  }
  els.dataInicial.addEventListener("input", onDateInput);
  els.dataFinal.addEventListener("input", onDateInput);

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

  els.navItems.forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.dataset.view || "radar"));
  });

  if (els.clearFavorites) {
    els.clearFavorites.addEventListener("click", () => {
      writeFavorites(new Set());
      writeFavoritesMeta({});
      setView("favorites");
    });
  }

  if (els.chips) {
    els.chips.addEventListener("click", (event) => {
      const chip = event.target.closest(".chip");
      if (!chip || !els.chips.contains(chip)) return;
      runChipSearch(chip.dataset.q || "");
    });
  }

  els.body.addEventListener("click", (event) => onFavClick(event, els.body));
  if (els.favoritesBody) {
    els.favoritesBody.addEventListener("click", (event) =>
      onFavClick(event, els.favoritesBody)
    );
  }

  const kanbanBoard = document.getElementById("kanban-board");
  if (kanbanBoard) {
    kanbanBoard.addEventListener("click", (event) => {
      const move = event.target.closest("[data-pipe-move]");
      if (move) {
        setPipelineStage(
          move.getAttribute("data-pipe-move") || "",
          move.getAttribute("data-stage") || "identificada"
        );
        return;
      }
      const remove = event.target.closest("[data-pipe-remove]");
      if (remove) {
        removePipelineEntry(remove.getAttribute("data-pipe-remove") || "");
      }
    });
  }

  // Carga inicial limpa: sem fetch automático de /api/bids.
  setView("radar");
  showIdleState();
})();
