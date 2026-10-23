(() => {
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";
  const PIPELINE_KEY = "apex.dashboard.pipeline";

  /** 27 UFs — espelho canônico do select (mantido se o HTML for alterado). */
  const BRAZIL_UFS = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
  ];

  const PIPELINE_STAGES = [
    "oportunidades",
    "em_cotacao",
    "proposta_enviada",
    "vencidas_ganhas",
  ];

  const PIPELINE_LABELS = {
    oportunidades: "Oportunidades",
    em_cotacao: "Em Cotação",
    proposta_enviada: "Proposta Enviada",
    vencidas_ganhas: "Vencidas/Ganhas",
  };

  const PIPELINE_STAGE_ALIASES = {
    identificada: "oportunidades",
    cotada: "em_cotacao",
    proposta: "proposta_enviada",
  };

  const KANBAN_DOM_IDS = {
    oportunidades: "kanban-oportunidades",
    em_cotacao: "kanban-em-cotacao",
    proposta_enviada: "kanban-proposta-enviada",
    vencidas_ganhas: "kanban-vencidas-ganhas",
  };

  const TABLE_COLSPAN = 10;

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
    slackStatus: document.getElementById("slack-status"),
    slackWebhook: document.getElementById("slack-webhook-masked"),
    slackDetail: document.getElementById("slack-detail"),
    alertThreshold: document.getElementById("alert-threshold"),
  };

  let lastItems = [];
  let hasLoaded = false;
  let activeView = "radar";
  let dragControl = null;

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

  function formatClose(value, countdownLabel) {
    if (!value && !countdownLabel) return "—";
    let when = "";
    if (value) {
      try {
        const d = new Date(value);
        if (!Number.isNaN(d.getTime())) {
          when = d.toLocaleString("pt-BR", {
            day: "2-digit",
            month: "2-digit",
            year: "numeric",
            hour: "2-digit",
            minute: "2-digit",
          });
        } else {
          when = value;
        }
      } catch {
        when = value;
      }
    }
    const cd = (countdownLabel || "").trim();
    if (cd && cd !== "—") {
      return when ? `${when} · ${cd}` : cd;
    }
    return when || "—";
  }

  function ensureUfSelect() {
    if (!els.uf) return;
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
      municipality: item.municipality || "",
      estimated_value: item.estimated_value,
      proposal_close_at: item.proposal_close_at || "",
      status: item.status || "active",
      detail_path: item.detail_path || `/bidding/${encodeURIComponent(control)}`,
      low_logistics_cost: !!item.low_logistics_cost,
      logistics_badge: item.logistics_badge || "",
      distance_km: item.distance_km != null ? item.distance_km : null,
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
        const found = foundItem(control);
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

  function normalizePipelineStage(stage) {
    const raw = String(stage || "").trim().toLowerCase();
    if (PIPELINE_STAGES.includes(raw)) return raw;
    if (PIPELINE_STAGE_ALIASES[raw]) return PIPELINE_STAGE_ALIASES[raw];
    return "oportunidades";
  }

  function readPipeline() {
    try {
      const raw = localStorage.getItem(PIPELINE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return {};
      const migrated = {};
      Object.keys(parsed).forEach((key) => {
        const entry = parsed[key];
        if (!entry || typeof entry !== "object") {
          migrated[key] = {
            control_number: key,
            stage: "oportunidades",
          };
          return;
        }
        migrated[key] = {
          ...entry,
          control_number: entry.control_number || key,
          stage: normalizePipelineStage(entry.stage),
        };
      });
      return migrated;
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
      stage: "oportunidades",
      executive_summary: (item && item.executive_summary) || "",
      agency_name: (item && item.agency_name) || "",
      uf: (item && item.uf) || "",
      municipality: (item && item.municipality) || "",
      estimated_value: item ? item.estimated_value : null,
      low_logistics_cost: !!(item && item.low_logistics_cost),
      logistics_badge: (item && item.logistics_badge) || "",
      detail_path:
        (item && item.detail_path) ||
        `/bidding/${encodeURIComponent(control)}`,
    };
    writePipeline(map);
  }

  function syncFavoritesIntoPipeline() {
    const favs = readFavorites();
    favs.forEach((control) => {
      ensurePipelineEntry(control, foundItem(control));
    });
  }

  function setPipelineStage(control, stage) {
    const canonical = normalizePipelineStage(stage);
    if (!control) return;
    const map = readPipeline();
    if (!map[control]) {
      ensurePipelineEntry(control, foundItem(control));
    }
    const next = readPipeline();
    if (!next[control]) return;
    next[control].stage = canonical;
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
    if (els.metricMatched) els.metricMatched.textContent = "0";
    if (els.metricActive) els.metricActive.textContent = "0";
    if (els.metricUfs) els.metricUfs.textContent = "0";
    if (els.metricValue) els.metricValue.textContent = money(0);
  }

  /**
   * Atualiza cards de métrica imediatamente a partir do payload da API.
   * Fallback: top-level matched + agregação dos items quando `metrics` vier incompleto.
   */
  function renderMetrics(payload) {
    const data = payload && typeof payload === "object" ? payload : {};
    const m = data.metrics && typeof data.metrics === "object" ? data.metrics : {};
    const items = Array.isArray(data.items) ? data.items : [];

    let matched =
      m.matched != null
        ? Number(m.matched)
        : data.matched != null
          ? Number(data.matched)
          : items.length;
    if (Number.isNaN(matched)) matched = items.length;

    let active =
      m.active != null
        ? Number(m.active)
        : items.filter((row) => row.status === "active").length;
    if (Number.isNaN(active)) active = 0;

    let ufCount = m.uf_count != null ? Number(m.uf_count) : NaN;
    if (Number.isNaN(ufCount)) {
      ufCount = new Set(
        items.map((row) => String(row.uf || "").trim().toUpperCase()).filter(Boolean)
      ).size;
    }

    let totalValue = m.total_estimated_value;
    if (totalValue == null || totalValue === "") {
      let sum = 0;
      let has = false;
      items.forEach((row) => {
        const n = Number(row.estimated_value);
        if (!Number.isNaN(n)) {
          sum += n;
          has = true;
        }
      });
      totalValue = has ? sum : null;
    }

    if (els.metricMatched) els.metricMatched.textContent = String(matched);
    if (els.metricActive) els.metricActive.textContent = String(active);
    if (els.metricUfs) els.metricUfs.textContent = String(ufCount);
    if (els.metricValue) {
      els.metricValue.textContent =
        totalValue != null && totalValue !== "" ? money(totalValue) : money(0);
    }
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
    if (els.error) els.error.hidden = true;
    if (els.body) {
      els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">${idleMessage()}</td></tr>`;
    }
    setActiveChip(null);
  }

  function logisticsCell(item) {
    if (item.low_logistics_cost && item.logistics_badge) {
      const dist =
        item.distance_km != null
          ? ` title="${escapeHtml(String(item.distance_km))} km de Muriaé/MG"`
          : "";
      return `<span class="badge logistics"${dist}>${escapeHtml(item.logistics_badge)}</span>`;
    }
    if (item.municipality) {
      return `<span class="badge logistics-muted">${escapeHtml(item.municipality)}</span>`;
    }
    return `<span class="badge logistics-muted">—</span>`;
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
      <td class="control col-control">
        <a class="control-link" href="${escapeHtml(path)}">${escapeHtml(control || "—")}</a>
      </td>
      <td class="summary col-summary">
        <a class="control-link" href="${escapeHtml(path)}" title="${escapeHtml(summary)}">${escapeHtml(summary)}</a>
      </td>
      <td class="agency-cell col-agency" title="${escapeHtml(item.agency_name || "")}">${escapeHtml(item.agency_name || "—")}</td>
      <td class="col-uf">${escapeHtml(item.uf || "—")}</td>
      <td class="col-logistics">${logisticsCell(item)}</td>
      <td class="col-value">${escapeHtml(money(item.estimated_value))}</td>
      <td class="col-close">${escapeHtml(formatClose(item.proposal_close_at, item.countdown_label))}</td>
      <td class="col-status"><span class="badge ${statusClass}">${statusLabel}</span></td>
      <td class="col-action">
        <a class="ghost-link row-action" href="${escapeHtml(path)}">Abrir</a>
      </td>
    </tr>`;
  }

  function renderRows(items) {
    if (!els.body) return;
    const favs = readFavorites();
    if (!items.length) {
      els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">${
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
      els.favoritesBody.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">${idleMessage()}</td></tr>`;
      setSummary("0 favorito(s) · localStorage");
      return;
    }
    els.favoritesBody.innerHTML = rows.map((item) => rowHtml(item, favs)).join("");
    setSummary(`${rows.length} favorito(s) · localStorage`);
  }

  function renderPipeline() {
    syncFavoritesIntoPipeline();
    const map = readPipeline();
    const byStage = {
      oportunidades: [],
      em_cotacao: [],
      proposta_enviada: [],
      vencidas_ganhas: [],
    };
    Object.values(map).forEach((entry) => {
      const stage = normalizePipelineStage(entry.stage);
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
                `<button type="button" class="ghost" data-pipe-move="${escapeHtml(control)}" data-stage="${s}">→ ${escapeHtml(PIPELINE_LABELS[s] || s)}</button>`
            )
            .join("");
          const badge =
            entry.low_logistics_cost && entry.logistics_badge
              ? `<span class="badge logistics">${escapeHtml(entry.logistics_badge)}</span>`
              : "";
          return `<article class="kanban-card" draggable="true" data-control="${escapeHtml(control)}">
            <p class="kc-title">${escapeHtml(entry.executive_summary || control || "—")}</p>
            <p class="kc-meta">${escapeHtml(control)} · ${escapeHtml(entry.uf || "—")} · ${escapeHtml(money(entry.estimated_value))}</p>
            ${badge}
            <div class="kc-actions">
              <a class="ghost-link" href="${escapeHtml(path)}">Abrir</a>
              ${moves}
              <button type="button" class="ghost" data-pipe-remove="${escapeHtml(control)}">Remover</button>
            </div>
          </article>`;
        })
        .join("");
    }

    PIPELINE_STAGES.forEach((stage) => {
      const node = document.getElementById(KANBAN_DOM_IDS[stage]);
      if (node) node.innerHTML = cardsHtml(byStage[stage], stage);
    });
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
      if (els.slackWebhook) {
        els.slackWebhook.textContent = slack.webhook_masked || "(não configurado)";
      }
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

  const LIVE_PNCP_MSG =
    "Consultando Portal do Governo Federal em Tempo Real...";

  function mayHitLivePncp() {
    const q = (els.search && els.search.value ? els.search.value : "").trim();
    const uf = (els.uf && els.uf.value ? els.uf.value : "").trim();
    return Boolean(q || uf);
  }

  function showLiveLoadingState() {
    setSummary(LIVE_PNCP_MSG);
    if (!els.body) return;
    els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">
      <div class="live-fetch" role="status" aria-live="polite">
        <span class="live-fetch-spinner" aria-hidden="true"></span>
        <span class="live-fetch-label">${LIVE_PNCP_MSG}</span>
      </div>
    </td></tr>`;
  }

  async function loadBids() {
    if (activeView !== "radar") {
      setView("radar");
    }
    if (els.error) {
      els.error.hidden = true;
      els.error.classList.remove("is-soft");
    }
    const expectLive = mayHitLivePncp();
    if (expectLive) {
      showLiveLoadingState();
    } else {
      setSummary("Consultando cache local…");
      if (els.body) {
        els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">Carregando…</td></tr>`;
      }
    }

    const params = new URLSearchParams({
      data_inicial: inputToYmd(els.dataInicial.value),
      data_final: inputToYmd(els.dataFinal.value),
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
      // Métricas imediatamente do response (metrics + matched + items)
      renderMetrics(payload);
      renderRows(lastItems);
      const truncated = payload.truncated ? " · truncado" : "";
      const q = els.search.value.trim();
      const uf = els.uf.value.trim();
      const via = q ? ` · q=${q}` : uf ? ` · uf=${uf}` : " · período";
      const source = payload.source ? ` · ${payload.source}` : "";
      const liveTag =
        payload.live_fetch || payload.hydrated_from_live
          ? " · live"
          : "";
      const fallback = payload.fallback_reason ? " · fallback" : "";
      const matchedCount =
        payload.metrics && payload.metrics.matched != null
          ? payload.metrics.matched
          : payload.matched;
      setSummary(
        `${matchedCount} · ${payload.scanned} lidas${truncated}${via}${source}${liveTag}${fallback}`
      );
      setActiveChip(q || null);
      if (payload.fallback_reason && els.error) {
        els.error.hidden = false;
        els.error.classList.add("is-soft");
        els.error.textContent = payload.fallback_reason;
      }
    } catch (err) {
      if (els.body) {
        els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">Falha ao carregar.</td></tr>`;
      }
      setSummary("Erro na consulta");
      zeroMetrics();
      lastItems = [];
      if (els.error) {
        els.error.hidden = false;
        els.error.classList.remove("is-soft");
        els.error.textContent = err.message || String(err);
      }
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

  // Data Inicial e Data Final vazias — filtro de data só se o usuário digitar.
  if (els.dataInicial) els.dataInicial.value = "";
  if (els.dataFinal) els.dataFinal.value = "";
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
  if (els.dataInicial) els.dataInicial.addEventListener("input", onDateInput);
  if (els.dataFinal) els.dataFinal.addEventListener("input", onDateInput);

  if (els.heroSearch) {
    els.heroSearch.addEventListener("submit", (event) => {
      event.preventDefault();
      clearTimeout(debounceTimer);
      loadBids();
    });
  }
  if (els.reload) {
    els.reload.addEventListener("click", (event) => {
      event.preventDefault();
      clearTimeout(debounceTimer);
      loadBids();
    });
  }
  if (els.search) {
    els.search.addEventListener("input", scheduleReload);
    els.search.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        clearTimeout(debounceTimer);
        loadBids();
      }
    });
  }
  if (els.uf) {
    els.uf.addEventListener("change", () => {
      if (hasLoaded || els.uf.value) loadBids();
    });
  }
  if (els.status) {
    els.status.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }
  if (els.dataInicial) {
    els.dataInicial.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }
  if (els.dataFinal) {
    els.dataFinal.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }
  if (els.minValue) {
    els.minValue.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }
  if (els.maxValue) {
    els.maxValue.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }
  if (els.sort) {
    els.sort.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }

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

  if (els.body) {
    els.body.addEventListener("click", (event) => onFavClick(event, els.body));
  }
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
          move.getAttribute("data-stage") || "oportunidades"
        );
        return;
      }
      const remove = event.target.closest("[data-pipe-remove]");
      if (remove) {
        removePipelineEntry(remove.getAttribute("data-pipe-remove") || "");
      }
    });

    kanbanBoard.addEventListener("dragstart", (event) => {
      const card = event.target.closest(".kanban-card");
      if (!card || !kanbanBoard.contains(card)) return;
      dragControl = card.getAttribute("data-control") || "";
      card.classList.add("is-dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", dragControl);
      }
    });

    kanbanBoard.addEventListener("dragend", (event) => {
      const card = event.target.closest(".kanban-card");
      if (card) card.classList.remove("is-dragging");
      kanbanBoard.querySelectorAll(".kanban-col.is-drag-over").forEach((col) => {
        col.classList.remove("is-drag-over");
      });
      dragControl = null;
    });

    kanbanBoard.addEventListener("dragover", (event) => {
      const col = event.target.closest(".kanban-col");
      if (!col || !kanbanBoard.contains(col)) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      kanbanBoard.querySelectorAll(".kanban-col.is-drag-over").forEach((node) => {
        if (node !== col) node.classList.remove("is-drag-over");
      });
      col.classList.add("is-drag-over");
    });

    kanbanBoard.addEventListener("dragleave", (event) => {
      const col = event.target.closest(".kanban-col");
      if (!col) return;
      if (!col.contains(event.relatedTarget)) {
        col.classList.remove("is-drag-over");
      }
    });

    kanbanBoard.addEventListener("drop", (event) => {
      const col = event.target.closest(".kanban-col");
      if (!col || !kanbanBoard.contains(col)) return;
      event.preventDefault();
      col.classList.remove("is-drag-over");
      const control =
        dragControl ||
        (event.dataTransfer && event.dataTransfer.getData("text/plain")) ||
        "";
      const stage = col.getAttribute("data-stage") || "oportunidades";
      if (control) setPipelineStage(control, stage);
      dragControl = null;
    });
  }

  // Carga inicial limpa: sem fetch automático de /api/bids.
  setView("radar");
  showIdleState();
})();
