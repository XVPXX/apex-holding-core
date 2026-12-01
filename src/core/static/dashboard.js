(() => {
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";
  const PIPELINE_KEY = "apex.dashboard.pipeline";
  const MIGRATE_KEY = "apex.dashboard.serverMigrated.v1";
  const SIDEBAR_KEY = "apex.dashboard.sidebar.collapsed";
  const ALERT_RULES_KEY = "apex.dashboard.alertRules";
  const MARGINS_KEY = "apex.dashboard.margins";
  const INTERESTS_KEY = "apex.dashboard.interestChips";
  const CAPITAL_KEY = "apex.dashboard.capitalFilter";
  const HOME_UF_KEY = "apex.dashboard.homeUf";
  const OFFER_KIND_KEY = "apex.dashboard.offerKind";
  const MODALITY_KEY = "apex.dashboard.modality";
  const MG_STATIC_PATH = "/static/data/mg-municipalities.json";
  const UF_CHUNK_PATH = "/static/data/uf_municipalities";
  const MUNI_SUGGEST_LIMIT = 18;

  /** @type {Set<string>} */
  let favCache = new Set();
  /** @type {Record<string, object>} */
  let favMetaCache = {};
  /** @type {Record<string, object>} */
  let pipelineCache = {};
  let serverReady = false;
  /** @type {AbortController | null} */
  let bidsAbort = null;
  /** @type {Record<string, string[]>} */
  const ufCitiesCache = {};

  const BRAZIL_UFS = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
  ];

  const PIPELINE_STAGES = [
    "oportunidades",
    "analise_edital",
    "em_cotacao",
    "proposta_enviada",
    "vencidas_ganhas",
  ];

  const PIPELINE_LABELS = {
    oportunidades: "Oportunidades",
    analise_edital: "Análise de Edital",
    em_cotacao: "Em Cotação",
    proposta_enviada: "Proposta Enviada",
    vencidas_ganhas: "Vencidas / Ganhas",
  };

  const CAPITAL_PRESETS = {
    all: null,
    "100000": 100000,
    "500000": 500000,
    "1000000": 1000000,
    custom: "custom",
  };

  const PIPELINE_STAGE_ALIASES = {
    identificada: "oportunidades",
    cotada: "em_cotacao",
    proposta: "proposta_enviada",
    analise: "analise_edital",
    homologado: "vencidas_ganhas",
  };

  const KANBAN_DOM_IDS = {
    oportunidades: "kanban-oportunidades",
    analise_edital: "kanban-analise-edital",
    em_cotacao: "kanban-em-cotacao",
    proposta_enviada: "kanban-proposta-enviada",
    vencidas_ganhas: "kanban-vencidas-ganhas",
  };

  const INTEREST_LABELS = {
    tecnologia: "Tecnologia & TI",
    obra: "Obras & Engenharia",
    veiculo: "Veículos & Autopeças",
    saude: "Saúde & Insumos",
    servicos: "Serviços Gerais",
  };
  const OFFER_KIND_LABELS = {
    all: "Ambos",
    produto: "Só produto",
    servico: "Só serviço",
  };
  const MODALITY_LABELS = {
    all: "Todas",
    pregao_eletronico: "Pregão eletrônico",
    dispensa: "Dispensa",
    credenciamento: "Credenciamento",
    concorrencia_eletronica: "Concorrência",
  };

  const DEFAULT_ALERT_RULES = {
    enabled: true,
    margin_threshold_pct: 20,
    keywords: "",
    ufs: "",
  };

  const TABLE_COLSPAN = 11;

  const els = {
    search: document.getElementById("search"),
    uf: document.getElementById("uf"),
    municipality: document.getElementById("municipality"),
    municipalitySuggest: document.getElementById("municipality-suggest"),
    municipalityDatalist: null,
    dataInicial: document.getElementById("data_inicial"),
    dataFinal: document.getElementById("data_final"),
    status: document.getElementById("status"),
    minValue: document.getElementById("min_value"),
    maxValue: document.getElementById("max_value"),
    maxValueVisible: document.getElementById("max_value_visible"),
    registroPreco: document.getElementById("registro_preco"),
    moreFiltersBtn: document.getElementById("radar-more-filters-btn"),
    moreFiltersPanel: document.getElementById("radar-more-filters"),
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
    clearFavorites: document.getElementById("clear-favorites"),
    navItems: document.querySelectorAll(".nav-item"),
    viewPanels: document.querySelectorAll(".view-panel"),
    slackStatus: document.getElementById("slack-status"),
    slackWebhook: document.getElementById("slack-webhook-masked"),
    slackDetail: document.getElementById("slack-detail"),
    slackConnPill: document.getElementById("slack-conn-pill"),
    slackConnectBtn: document.getElementById("slack-connect-btn"),
    slackWebhookCreateBtn: document.getElementById("slack-webhook-create-btn"),
    slackDocsBtn: document.getElementById("slack-docs-btn"),
    slackSteps: document.getElementById("slack-steps"),
    alertThreshold: document.getElementById("alert-threshold"),
    alertEnabled: document.getElementById("alert-enabled"),
    alertMargin: document.getElementById("alert-margin"),
    alertKeywords: document.getElementById("alert-keywords"),
    alertUfs: document.getElementById("alert-ufs"),
    alertForm: document.getElementById("alert-rules-form"),
    alertSaveStatus: document.getElementById("alert-save-status"),
    alertReset: document.getElementById("alert-reset"),
    appShell: document.getElementById("app-shell"),
    sidebar: document.getElementById("sidebar"),
    sidebarToggle: document.getElementById("sidebar-toggle"),
    homeTotal: document.getElementById("home-total"),
    homeActive: document.getElementById("home-active"),
    homeValue: document.getElementById("home-value"),
    homeFavorites: document.getElementById("home-favorites"),
    homeClosing: document.getElementById("home-closing"),
    homeClosingMeta: document.getElementById("home-closing-meta"),
    homeGrokAudits: document.getElementById("home-grok-audits"),
    homeGrokAuditsMeta: document.getElementById("home-grok-audits-meta"),
    homePropostas: document.getElementById("home-propostas"),
    homePropostasMeta: document.getElementById("home-propostas-meta"),
    homeSync: document.getElementById("home-sync"),
    homeHighlights: document.getElementById("home-highlights"),
    homeHighlightsSub: document.getElementById("home-highlights-sub"),
    homeRefresh: document.getElementById("home-refresh"),
    homeFunnelBars: document.getElementById("home-funnel-bars"),
    homeFavList: document.getElementById("home-fav-list"),
    interestChips: document.getElementById("interest-chips"),
    capitalChips: document.getElementById("capital-chips"),
    capitalCustomWrap: document.getElementById("capital-custom-wrap"),
    capitalCustomMax: document.getElementById("capital-custom-max"),
    offerKindChips: document.getElementById("offer-kind-chips"),
    modalityChips: document.getElementById("modality-chips"),
    homeUf: document.getElementById("home-uf"),
    muniStatus: document.getElementById("muni-status"),
    radarStatus: document.getElementById("radar-status"),
    radarError: document.getElementById("radar-error"),
    radarCards: document.getElementById("radar-cards"),
    radarFeed: document.getElementById("radar-feed"),
    radarFeedSub: document.getElementById("radar-feed-sub"),
    radarFeedTitle: document.getElementById("radar-feed-title"),
    radarFeedKicker: document.getElementById("radar-feed-kicker"),
    radarRefreshFeed: document.getElementById("radar-refresh-feed"),
    ufTrigger: document.getElementById("uf-trigger"),
    ufSuggest: document.getElementById("uf-suggest"),
    ufCombo: document.getElementById("uf-combo"),
  };

  let lastItems = [];
  let lastHighlights = [];
  let lastMunicipalities = [];
  let mgMunicipalities = null;
  let hasLoaded = false;
  let activeView = "home";
  let dragControl = null;
  let muniSuggestIndex = -1;

  function ymdToBr(ymd) {
    if (!ymd || ymd.length !== 8) return "";
    return `${ymd.slice(6, 8)}/${ymd.slice(4, 6)}/${ymd.slice(0, 4)}`;
  }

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

  function maskBrDate(raw) {
    const digits = String(raw || "").replaceAll(/\D/g, "").slice(0, 8);
    if (digits.length <= 2) return digits;
    if (digits.length <= 4) return `${digits.slice(0, 2)}/${digits.slice(2)}`;
    return `${digits.slice(0, 2)}/${digits.slice(2, 4)}/${digits.slice(4)}`;
  }

  const SIGILOSO_LABEL = "Sigiloso (Lei 14.133)";

  function isBudgetSecret(item) {
    if (!item) return false;
    if (item.budget_secret === true) return true;
    const raw = item.estimated_value;
    if (typeof raw === "string" && /sigilos/i.test(raw)) return true;
    const num = Number(raw);
    return Number.isFinite(num) && num === 0;
  }

  function money(value) {
    if (value == null || value === "") return "—";
    if (typeof value === "string" && /sigilos/i.test(value)) return SIGILOSO_LABEL;
    const num = Number(value);
    if (Number.isNaN(num)) return value;
    return num.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  }

  function estimatedValueHtml(item) {
    if (isBudgetSecret(item)) {
      return `<span class="sigiloso-badge" title="Orçamento oculto no PNCP">${SIGILOSO_LABEL}</span>`;
    }
    const raw = item && item.estimated_value;
    if (raw == null || raw === "") return escapeHtml("—");
    return escapeHtml(money(raw));
  }

  function sumPublicEstimated(rows) {
    return (Array.isArray(rows) ? rows : []).reduce((sum, row) => {
      if (isBudgetSecret(row)) return sum;
      const n = Number(row && row.estimated_value);
      return Number.isFinite(n) && n > 0 ? sum + n : sum;
    }, 0);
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

  function isCriticalClose(item) {
    const secs = Number(item && item.seconds_remaining);
    if (Number.isFinite(secs) && secs >= 0) return secs > 0 && secs < 86400;
    // Fallback only when API omits seconds: "1d 6h" must NOT look critical.
    const label = String((item && item.countdown_label) || "").toLowerCase();
    if (!label || label === "—" || label === "encerrado") return false;
    if (/\b\d+\s*d\b/.test(label)) return false;
    return (
      /\b\d+\s*h\b/.test(label) ||
      /\b\d+\s*m\b/.test(label) ||
      /menos de|hoje|amanh[ãa]|minut/.test(label)
    );
  }

  function countdownBadgeHtml(item) {
    const label = String((item && item.countdown_label) || "").trim();
    if (!label || label === "—") return "";
    const critical = isCriticalClose(item);
    return `<span class="countdown-badge${critical ? " is-critical" : ""}">${escapeHtml(
      label
    )}</span>`;
  }

  function formatSync(iso) {
    if (!iso) return "Última atualização: —";
    const text = String(iso).trim();
    const match = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
    if (!match) return `Última atualização: ${text}`;
    const date = `${match[3]}/${match[2]}/${match[1]}`;
    const clock = match[4] ? ` ${match[4]}:${match[5]}` : "";
    return `Última atualização: ${date}${clock}`;
  }

  /* —— Sidebar collapse —— */
  function readSidebarCollapsed() {
    try {
      return localStorage.getItem(SIDEBAR_KEY) === "1";
    } catch {
      return false;
    }
  }

  function writeSidebarCollapsed(collapsed) {
    try {
      localStorage.setItem(SIDEBAR_KEY, collapsed ? "1" : "0");
    } catch {
      /* ignore */
    }
  }

  function applySidebarCollapsed(collapsed) {
    if (!els.appShell) return;
    els.appShell.classList.toggle("sidebar-collapsed", collapsed);
    if (els.sidebarToggle) {
      els.sidebarToggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
      els.sidebarToggle.title = collapsed ? "Expandir menu" : "Recolher menu";
      const icon = els.sidebarToggle.querySelector("[aria-hidden]");
      if (icon) icon.textContent = collapsed ? "›" : "‹";
    }
  }

  function toggleSidebar() {
    const next = !els.appShell.classList.contains("sidebar-collapsed");
    applySidebarCollapsed(next);
    writeSidebarCollapsed(next);
  }

  /* —— Alert rules: espelho local + perfil SQLite (o scanner lê o perfil). —— */
  function readAlertRules() {
    try {
      const raw = localStorage.getItem(ALERT_RULES_KEY);
      if (!raw) return { ...DEFAULT_ALERT_RULES };
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return { ...DEFAULT_ALERT_RULES };
      return {
        enabled: parsed.enabled !== false,
        margin_threshold_pct:
          Number(parsed.margin_threshold_pct) >= 0
            ? Number(parsed.margin_threshold_pct)
            : DEFAULT_ALERT_RULES.margin_threshold_pct,
        keywords: String(parsed.keywords || ""),
        ufs: String(parsed.ufs || ""),
      };
    } catch {
      return { ...DEFAULT_ALERT_RULES };
    }
  }

  function writeAlertRules(rules) {
    localStorage.setItem(ALERT_RULES_KEY, JSON.stringify(rules));
    fetch("/api/profile")
      .then((response) => response.json())
      .then((payload) => {
        const profile = payload.profile || {};
        const alerts = { ...(profile.alerts || {}) };
        alerts.enabled = rules.enabled !== false;
        alerts.margin_threshold_pct = rules.margin_threshold_pct;
        alerts.keywords = rules.keywords || "";
        alerts.ufs = String(rules.ufs || "")
          .split(",")
          .map((part) => part.trim().toUpperCase())
          .filter(Boolean);
        profile.alerts = alerts;
        return fetch("/api/profile", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(profile),
        });
      })
      .catch(() => {});
  }

  function fillAlertForm(rules) {
    if (els.alertEnabled) els.alertEnabled.checked = !!rules.enabled;
    if (els.alertMargin) els.alertMargin.value = String(rules.margin_threshold_pct);
    if (els.alertKeywords) els.alertKeywords.value = rules.keywords || "";
    if (els.alertUfs) els.alertUfs.value = rules.ufs || "";
  }

  function ensureUfSelect() {
    if (!els.uf) return;
    const selected = new Set(
      Array.from(els.uf.selectedOptions || [])
        .map((opt) => (opt.value || "").trim().toUpperCase())
        .filter(Boolean)
    );
    if (!els.uf.multiple) {
      els.uf.multiple = true;
      els.uf.setAttribute("aria-label", "UFs (multi-seleção; vazio = Brasil)");
    }
    els.uf.hidden = true;
    els.uf.innerHTML = BRAZIL_UFS.map((uf) => {
      const sel = selected.has(uf) ? " selected" : "";
      return `<option value="${uf}"${sel}>${uf}</option>`;
    }).join("");
    syncUfTriggerLabel();
    renderUfSuggest();
  }

  function selectedUfs() {
    if (!els.uf) return [];
    const values = Array.from(els.uf.selectedOptions || [])
      .map((opt) => (opt.value || "").trim().toUpperCase())
      .filter(Boolean);
    if (!values.length) return [];
    if (values.includes("BR") || values.includes("BRASIL")) return [];
    return values;
  }

  function setSelectedUfs(ufs) {
    if (!els.uf) return;
    const wanted = new Set(
      (ufs || []).map((u) => String(u || "").trim().toUpperCase()).filter(Boolean)
    );
    Array.from(els.uf.options).forEach((opt) => {
      opt.selected = wanted.has((opt.value || "").trim().toUpperCase());
    });
    syncUfTriggerLabel();
    renderUfSuggest();
  }

  function syncUfTriggerLabel() {
    if (!els.ufTrigger) return;
    const ufs = selectedUfs();
    if (!ufs.length) {
      els.ufTrigger.textContent = "Brasil (todas)";
      return;
    }
    if (ufs.length <= 3) {
      els.ufTrigger.textContent = ufs.join(", ");
      return;
    }
    els.ufTrigger.textContent = `${ufs.slice(0, 2).join(", ")} +${ufs.length - 2}`;
  }

  function renderUfSuggest() {
    if (!els.ufSuggest) return;
    const selected = new Set(selectedUfs());
    const rows = BRAZIL_UFS.map((uf) => {
      const checked = selected.has(uf) ? "checked" : "";
      const active = selected.has(uf) ? " is-active" : "";
      return `<li role="option" aria-selected="${selected.has(uf) ? "true" : "false"}">
        <button type="button" class="uf-option${active}" data-uf="${uf}">
          <input type="checkbox" tabindex="-1" ${checked} aria-hidden="true" />
          <span>${uf}</span>
        </button>
      </li>`;
    }).join("");
    els.ufSuggest.innerHTML = `
      <li>
        <button type="button" class="uf-clear" data-uf-clear="1">Brasil (todas)</button>
      </li>
      ${rows}`;
  }

  function hideUfSuggest() {
    if (!els.ufSuggest) return;
    els.ufSuggest.hidden = true;
    if (els.ufTrigger) els.ufTrigger.setAttribute("aria-expanded", "false");
  }

  function showUfSuggest() {
    if (!els.ufSuggest) return;
    renderUfSuggest();
    els.ufSuggest.hidden = false;
    if (els.ufTrigger) els.ufTrigger.setAttribute("aria-expanded", "true");
  }

  function toggleUfSuggest() {
    if (!els.ufSuggest) return;
    if (els.ufSuggest.hidden) showUfSuggest();
    else hideUfSuggest();
  }

  function readInterests() {
    try {
      const raw = localStorage.getItem(INTERESTS_KEY);
      // Sem chave: não força "Tecnologia". O perfil (CNAEs) dirige a busca.
      if (raw == null) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      if (parsed.some((k) => String(k || "").trim().toLowerCase() === "none")) {
        return [];
      }
      return parsed
        .map((k) => String(k || "").trim().toLowerCase())
        .filter((k) => INTEREST_LABELS[k]);
    } catch {
      return [];
    }
  }

  function writeInterests(keys) {
    const clean = (keys || [])
      .map((k) => String(k || "").trim().toLowerCase())
      .filter((k) => INTEREST_LABELS[k]);
    localStorage.setItem(INTERESTS_KEY, JSON.stringify(clean));
  }

  function syncInterestChips() {
    if (!els.interestChips) return;
    const active = readInterests();
    const noneOn = active.length === 0;
    els.interestChips.querySelectorAll(".interest-chip").forEach((chip) => {
      const key = chip.getAttribute("data-interest") || "";
      const on = key === "none" ? noneOn : active.includes(key);
      chip.classList.toggle("is-active", on);
      chip.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function toggleInterest(key) {
    const k = String(key || "").trim().toLowerCase();
    if (k === "none") {
      writeInterests([]);
      syncInterestChips();
      onStickyPrefsChanged();
      return;
    }
    if (!INTEREST_LABELS[k]) return;
    const current = readInterests();
    const next = current.includes(k)
      ? current.filter((item) => item !== k)
      : [...current, k];
    // Permitir lista vazia (= Nenhum); não forçar manter um chip.
    writeInterests(next);
    syncInterestChips();
    onStickyPrefsChanged();
  }

  function readOfferKind() {
    try {
      const raw = (localStorage.getItem(OFFER_KIND_KEY) || "all").trim().toLowerCase();
      return raw in OFFER_KIND_LABELS ? raw : "all";
    } catch {
      return "all";
    }
  }

  function writeOfferKind(kind) {
    const next = String(kind || "all").trim().toLowerCase();
    const clean = next in OFFER_KIND_LABELS ? next : "all";
    localStorage.setItem(OFFER_KIND_KEY, clean);
    return clean;
  }

  function syncOfferKindChips() {
    if (!els.offerKindChips) return;
    const active = readOfferKind();
    els.offerKindChips.querySelectorAll(".offer-kind-chip").forEach((chip) => {
      const key = chip.getAttribute("data-kind") || "";
      const on = key === active;
      chip.classList.toggle("is-active", on);
      chip.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function setOfferKind(kind) {
    writeOfferKind(kind);
    syncOfferKindChips();
    onStickyPrefsChanged();
  }

  function readModality() {
    try {
      const raw = (localStorage.getItem(MODALITY_KEY) || "all").trim().toLowerCase();
      return raw in MODALITY_LABELS ? raw : "all";
    } catch {
      return "all";
    }
  }

  function writeModality(modality) {
    const next = String(modality || "all").trim().toLowerCase();
    const clean = next in MODALITY_LABELS ? next : "all";
    localStorage.setItem(MODALITY_KEY, clean);
    return clean;
  }

  function syncModalityChips() {
    if (!els.modalityChips) return;
    const active = readModality();
    els.modalityChips.querySelectorAll(".modality-chip").forEach((chip) => {
      const key = chip.getAttribute("data-modality") || "";
      const on = key === active;
      chip.classList.toggle("is-active", on);
      chip.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function setModality(modality) {
    writeModality(modality);
    syncModalityChips();
    onStickyPrefsChanged();
  }

  function formatPoolCounts(kindCounts, modalityCounts) {
    const bits = [];
    if (kindCounts && typeof kindCounts === "object") {
      const p = Number(kindCounts.produto) || 0;
      const s = Number(kindCounts.servico) || 0;
      if (p || s) bits.push(`pool ${p} produto · ${s} serviço`);
    }
    if (modalityCounts && typeof modalityCounts === "object") {
      const entries = Object.entries(modalityCounts)
        .sort((a, b) => Number(b[1]) - Number(a[1]))
        .slice(0, 3);
      if (entries.length) {
        bits.push(
          entries.map(([name, n]) => `${name} ${n}`).join(" · ")
        );
      }
    }
    return bits.join(" · ");
  }

  function syncCapitalToMaxInput() {
    // Valor máximo nativo: input visível em Mais Filtros prevalece.
    if (els.maxValueVisible && els.maxValue) {
      const typed = (els.maxValueVisible.value || "").trim();
      els.maxValue.value = typed;
      if (typed) {
        writeCapitalFilter({ preset: "custom", max: Number(typed) });
        return;
      }
    }
    const capital = readCapitalFilter();
    if (!els.maxValue) return;
    els.maxValue.value =
      capital.max != null && Number.isFinite(Number(capital.max))
        ? String(capital.max)
        : "";
    if (els.maxValueVisible && els.maxValue.value && !els.maxValueVisible.value) {
      els.maxValueVisible.value = els.maxValue.value;
    }
  }

  function onStickyPrefsChanged() {
    syncCapitalToMaxInput();
    // Sticky prefs drive the cache feed. Interesse/capital/UF mudam o
    // overview; modalidade PNCP / só-produto escalam para live (loadBids
    // agora envia `interests` para o filtro estrito no backend).
    if (activeView === "radar") {
      const modality = readModality();
      const offerKind = readOfferKind();
      if ((modality && modality !== "all") || offerKind === "produto") {
        loadBids();
        return;
      }
      hasLoaded = false;
      loadRadarFeed();
    } else {
      loadHomeOverview();
    }
  }

  function readCapitalFilter() {
    try {
      const raw = localStorage.getItem(CAPITAL_KEY);
      if (!raw) return { preset: "all", max: null };
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return { preset: "all", max: null };
      const preset = String(parsed.preset || "all");
      if (!(preset in CAPITAL_PRESETS)) return { preset: "all", max: null };
      if (preset === "custom") {
        const max = Number(parsed.max);
        return {
          preset: "custom",
          max: Number.isFinite(max) && max > 0 ? max : null,
        };
      }
      if (preset === "all") return { preset: "all", max: null };
      return { preset, max: Number(CAPITAL_PRESETS[preset]) };
    } catch {
      return { preset: "all", max: null };
    }
  }

  function writeCapitalFilter(next) {
    const payload = {
      preset: next.preset || "all",
      max: next.max != null && Number(next.max) > 0 ? Number(next.max) : null,
    };
    localStorage.setItem(CAPITAL_KEY, JSON.stringify(payload));
  }

  function syncCapitalChips() {
    const filter = readCapitalFilter();
    if (els.capitalChips) {
      els.capitalChips.querySelectorAll(".capital-chip").forEach((chip) => {
        const key = chip.getAttribute("data-capital") || "";
        const on = key === filter.preset;
        chip.classList.toggle("is-active", on);
        chip.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }
    if (els.capitalCustomWrap) {
      els.capitalCustomWrap.hidden = filter.preset !== "custom";
    }
    if (els.capitalCustomMax && filter.preset === "custom" && filter.max != null) {
      els.capitalCustomMax.value = String(filter.max);
    }
  }

  function setCapitalPreset(preset) {
    const key = String(preset || "all");
    if (!(key in CAPITAL_PRESETS)) return;
    if (key === "custom") {
      const typed = Number(els.capitalCustomMax && els.capitalCustomMax.value);
      writeCapitalFilter({
        preset: "custom",
        max: Number.isFinite(typed) && typed > 0 ? typed : null,
      });
    } else if (key === "all") {
      writeCapitalFilter({ preset: "all", max: null });
    } else {
      writeCapitalFilter({ preset: key, max: Number(CAPITAL_PRESETS[key]) });
    }
    syncCapitalChips();
    onStickyPrefsChanged();
  }

  function foldCity(value) {
    return String(value || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/\s+/g, " ")
      .trim();
  }

  async function loadMgMunicipalities() {
    if (Array.isArray(mgMunicipalities) && mgMunicipalities.length >= 853) {
      return mgMunicipalities;
    }
    try {
      const response = await fetch("/api/geo/municipalities?uf=MG");
      const payload = await response.json();
      if (response.ok && Array.isArray(payload.names) && payload.names.length >= 853) {
        mgMunicipalities = payload.names;
        return mgMunicipalities;
      }
    } catch {
      /* fall through to static */
    }
    try {
      const response = await fetch(MG_STATIC_PATH);
      const payload = await response.json();
      const names = Array.isArray(payload.names) ? payload.names : [];
      if (names.length >= 853) {
        mgMunicipalities = names;
        return mgMunicipalities;
      }
    } catch {
      /* ignore */
    }
    mgMunicipalities = mgMunicipalities || [];
    return mgMunicipalities;
  }

  function filterCityNames(names, query, limit) {
    const needle = foldCity(query);
    let list = Array.isArray(names) ? names.slice() : [];
    if (needle) {
      list = list.filter((name) => foldCity(name).includes(needle));
    }
    if (limit != null && limit >= 0) list = list.slice(0, limit);
    return list;
  }

  function hideMunicipalitySuggest() {
    if (!els.municipalitySuggest) return;
    els.municipalitySuggest.hidden = true;
    els.municipalitySuggest.innerHTML = "";
    if (els.municipality) {
      els.municipality.setAttribute("aria-expanded", "false");
    }
    muniSuggestIndex = -1;
  }

  function showMunicipalitySuggest(names) {
    if (!els.municipalitySuggest) return;
    const list = names || [];
    if (!list.length) {
      els.municipalitySuggest.innerHTML =
        '<li class="muni-empty">Nenhum município encontrado</li>';
    } else {
      els.municipalitySuggest.innerHTML = list
        .map(
          (name, idx) =>
            `<li role="option"><button type="button" data-muni="${escapeHtml(name)}" data-idx="${idx}">${escapeHtml(name)}</button></li>`
        )
        .join("");
    }
    els.municipalitySuggest.hidden = false;
    if (els.municipality) {
      els.municipality.setAttribute("aria-expanded", "true");
    }
    muniSuggestIndex = -1;
  }

  function fillMunicipalityDatalist(_names) {
    // Native <datalist> removed — it painted a white column outside the layout.
    // Autocomplete uses only #municipality-suggest (custom popover).
  }

  function setMunicipalityStatus(uf, count) {
    if (!els.muniStatus) return;
    const code = (uf || "").trim().toUpperCase();
    if (!code || !count) {
      els.muniStatus.hidden = true;
      els.muniStatus.textContent = "";
      if (els.municipality) {
        els.municipality.placeholder = "Cidade…";
      }
      return;
    }
    els.muniStatus.hidden = false;
    els.muniStatus.textContent =
      code === "MG"
        ? `${count} municípios de MG — digite para filtrar`
        : `${count} municípios de ${code} — digite para filtrar`;
    if (els.municipality) {
      els.municipality.placeholder =
        code === "MG"
          ? `Município em MG (ex.: Belo Horizonte)…`
          : `Município em ${code}…`;
    }
  }

  async function ensureMunicipalityOptions(list) {
    if (!els.municipality) return;
    const ufs = selectedUfs();
    const uf = ufs.length === 1 ? ufs[0] : "";
    if (uf === "MG") {
      const mg = await loadMgMunicipalities();
      lastMunicipalities = mg;
      setMunicipalityStatus("MG", mg.length);
      return;
    }
    if (uf) {
      const names = await loadMunicipalitiesForUf(uf);
      lastMunicipalities = names;
      setMunicipalityStatus(uf, names.length);
      return;
    }
    const cities = Array.isArray(list) ? list : lastMunicipalities;
    lastMunicipalities = cities;
    setMunicipalityStatus("", 0);
  }

  /** @deprecated alias — keep call sites working */
  function ensureMunicipalitySelect(list) {
    ensureMunicipalityOptions(list);
  }

  async function loadMunicipalitiesForUf(uf) {
    const code = (uf || "").trim().toUpperCase();
    if (!code) return lastMunicipalities || [];
    if (code === "MG") return loadMgMunicipalities();
    if (Array.isArray(ufCitiesCache[code]) && ufCitiesCache[code].length) {
      lastMunicipalities = ufCitiesCache[code];
      return lastMunicipalities;
    }
    // Full UF list (no low limit) — chunk on-demand via API.
    try {
      const response = await fetch(
        `/api/geo/municipalities?uf=${encodeURIComponent(code)}`
      );
      const payload = await response.json();
      if (response.ok && Array.isArray(payload.names) && payload.names.length) {
        ufCitiesCache[code] = payload.names;
        lastMunicipalities = payload.names;
        return lastMunicipalities;
      }
    } catch {
      /* fall through to static chunk */
    }
    try {
      const response = await fetch(
        `${UF_CHUNK_PATH}/${encodeURIComponent(code.toLowerCase())}.json`
      );
      const payload = await response.json();
      if (Array.isArray(payload.names) && payload.names.length) {
        ufCitiesCache[code] = payload.names;
        lastMunicipalities = payload.names;
        return lastMunicipalities;
      }
    } catch {
      /* ignore */
    }
    return lastMunicipalities || [];
  }

  async function refreshMunicipalitySuggest() {
    if (!els.municipality) return;
    const ufs = selectedUfs();
    const uf =
      ufs.length === 1 ? ufs[0] : ufs.includes("MG") ? "MG" : ufs[0] || "";
    const query = els.municipality.value || "";
    let pool = lastMunicipalities;
    if (uf) {
      pool = await loadMunicipalitiesForUf(uf);
      lastMunicipalities = pool;
      setMunicipalityStatus(uf, pool.length);
    }
    const matches = filterCityNames(pool, query, MUNI_SUGGEST_LIMIT);
    // With a UF selected, always surface matches (or empty-state) so the
    // autocomplete visibly refreshes after UF change — not only after typing.
    if (!uf && !query.trim() && !matches.length) {
      hideMunicipalitySuggest();
      return;
    }
    if (!pool.length && uf) {
      showMunicipalitySuggest([]);
      return;
    }
    if (!query.trim() && !matches.length) {
      hideMunicipalitySuggest();
      return;
    }
    showMunicipalitySuggest(matches);
  }

  function readLocalFavoritesLegacy() {
    try {
      const raw = localStorage.getItem(FAVORITES_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.map(String) : [];
    } catch {
      return [];
    }
  }

  function readLocalFavoritesMetaLegacy() {
    try {
      const raw = localStorage.getItem(FAVORITES_META_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function readLocalPipelineLegacy() {
    try {
      const raw = localStorage.getItem(PIPELINE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function readFavorites() {
    return new Set(favCache);
  }

  function readFavoritesMeta() {
    return favMetaCache;
  }

  function readPipeline() {
    return pipelineCache;
  }

  function applyFavoritesPayload(payload) {
    const items = Array.isArray(payload && payload.items) ? payload.items : [];
    favCache = new Set(items.map((row) => String(row.control_number || "")).filter(Boolean));
    favMetaCache = {};
    items.forEach((row) => {
      if (row && row.control_number) favMetaCache[row.control_number] = row;
    });
  }

  function applyPipelinePayload(payload) {
    const items = (payload && payload.items) || {};
    pipelineCache = items && typeof items === "object" ? { ...items } : {};
  }

  async function migrateLocalStorageOnce() {
    if (localStorage.getItem(MIGRATE_KEY) === "1") return;
    const controls = readLocalFavoritesLegacy();
    const meta = readLocalFavoritesMetaLegacy();
    const favItems = controls.map((control) => ({
      control_number: control,
      ...(meta[control] || {}),
    }));
    const pipeline = readLocalPipelineLegacy();
    try {
      if (favItems.length) {
        await fetch("/api/favorites/migrate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: favItems, controls }),
        });
      }
      if (pipeline && Object.keys(pipeline).length) {
        await fetch("/api/pipeline/migrate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: pipeline }),
        });
      }
      localStorage.setItem(MIGRATE_KEY, "1");
    } catch {
      /* keep local until next boot */
    }
  }

  async function refreshFavoritesFromServer() {
    const response = await fetch("/api/favorites");
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    applyFavoritesPayload(payload);
    return payload;
  }

  async function refreshPipelineFromServer() {
    const response = await fetch("/api/pipeline");
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
    applyPipelinePayload(payload);
    return payload;
  }

  async function bootstrapServerState() {
    await migrateLocalStorageOnce();
    try {
      await Promise.all([refreshFavoritesFromServer(), refreshPipelineFromServer()]);
      serverReady = true;
    } catch (err) {
      console.warn("server funnel unavailable", err);
      // Soft degrade: seed cache from localStorage so UI still works
      const controls = readLocalFavoritesLegacy();
      favCache = new Set(controls);
      favMetaCache = readLocalFavoritesMetaLegacy();
      pipelineCache = readLocalPipelineLegacy();
    }
  }

  function snapshotFavorite(item) {
    const control = item.control_number || "";
    if (!control) return;
    favMetaCache[control] = {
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
  }

  function toggleFavorite(control, item) {
    const on = favCache.has(control);
    if (on) {
      favCache.delete(control);
      delete favMetaCache[control];
      fetch("/api/favorites", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "remove", control_number: control }),
      })
        .then((r) => r.json())
        .then((payload) => {
          if (payload && payload.items) applyFavoritesPayload(payload);
        })
        .catch(() => {});
      return false;
    }
    const source = item || foundItem(control) || { control_number: control };
    snapshotFavorite(source);
    favCache.add(control);
    fetch("/api/favorites", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "add", ...favMetaCache[control] }),
    })
      .then((r) => r.json())
      .then((payload) => {
        if (payload && payload.items) applyFavoritesPayload(payload);
      })
      .catch(() => {});
    return true;
  }

  function foundItem(control) {
    return (
      lastItems.find((row) => row.control_number === control) ||
      lastHighlights.find((row) => row.control_number === control) ||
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

  function ensurePipelineEntry(control, item) {
    if (!control) return;
    if (pipelineCache[control]) return;
    addToPipeline(control, item);
  }

  function addToPipeline(control, item) {
    if (!control) return false;
    const source = item || foundItem(control) || {};
    const prev = pipelineCache[control] || {};
    const entry = {
      ...prev,
      control_number: control,
      stage: "oportunidades",
      executive_summary:
        source.executive_summary ||
        source.object_preview ||
        prev.executive_summary ||
        "",
      object_preview:
        source.object_preview ||
        source.executive_summary ||
        prev.object_preview ||
        "",
      agency_name: source.agency_name || prev.agency_name || "",
      uf: source.uf || prev.uf || "",
      municipality: source.municipality || prev.municipality || "",
      estimated_value:
        source.estimated_value != null
          ? source.estimated_value
          : prev.estimated_value != null
            ? prev.estimated_value
            : null,
      budget_secret: Boolean(
        source.budget_secret != null
          ? source.budget_secret
          : prev.budget_secret != null
            ? prev.budget_secret
            : isBudgetSecret(source) || isBudgetSecret(prev)
      ),
      proposal_close_at:
        source.proposal_close_at || prev.proposal_close_at || "",
      low_logistics_cost: !!(
        source.low_logistics_cost || prev.low_logistics_cost
      ),
      logistics_badge:
        source.logistics_badge || prev.logistics_badge || "",
      detail_path:
        source.detail_path ||
        prev.detail_path ||
        `/bidding/${encodeURIComponent(control)}`,
    };
    pipelineCache[control] = entry;
    fetch("/api/pipeline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "upsert", ...entry }),
    })
      .then((r) => r.json())
      .then((payload) => {
        if (payload && payload.items) applyPipelinePayload(payload);
      })
      .catch(() => {});
    return true;
  }

  function markPropostaEnviada(control) {
    if (!control) return;
    ensurePipelineEntry(control, foundItem(control));
    setPipelineStage(control, "proposta_enviada");
    setSummary(`Proposta Enviada · ${control}`);
  }

  function isInPipeline(control) {
    if (!control) return false;
    return !!pipelineCache[control];
  }

  function readMargins() {
    try {
      const raw = localStorage.getItem(MARGINS_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch {
      return {};
    }
  }

  function averageStoredMargin() {
    const map = readMargins();
    const values = Object.values(map)
      .map((entry) => {
        if (entry == null) return NaN;
        if (typeof entry === "number") return entry;
        if (typeof entry === "object") return Number(entry.margin_pct);
        return Number(entry);
      })
      .filter((n) => !Number.isNaN(n));
    if (!values.length) return null;
    const sum = values.reduce((acc, n) => acc + n, 0);
    return sum / values.length;
  }

  function countAlertOpportunities(highlights) {
    const rules = readAlertRules();
    const margins = readMargins();
    const threshold =
      Number(rules.margin_threshold_pct) >= 0
        ? Number(rules.margin_threshold_pct)
        : 20;
    const keywords = String(rules.keywords || "")
      .split(/[,;]+/)
      .map((part) => foldCity(part))
      .filter(Boolean);
    const ufs = String(rules.ufs || "")
      .split(/[,;\s]+/)
      .map((part) => part.trim().toUpperCase())
      .filter(Boolean);
    const rows = Array.isArray(highlights) ? highlights : [];
    let count = 0;
    const seen = new Set();
    Object.keys(margins).forEach((control) => {
      const entry = margins[control];
      const pct =
        typeof entry === "number"
          ? entry
          : entry && typeof entry === "object"
            ? Number(entry.margin_pct)
            : Number(entry);
      if (!Number.isNaN(pct) && pct > threshold) {
        seen.add(control);
        count += 1;
      }
    });
    if (!rules.enabled) return count;
    rows.forEach((row) => {
      const control = row.control_number || "";
      if (!control || seen.has(control)) return;
      const uf = String(row.uf || "").trim().toUpperCase();
      if (ufs.length && uf && !ufs.includes(uf)) return;
      const hay = foldCity(
        `${row.object_preview || ""} ${row.agency_name || ""} ${row.executive_summary || ""}`
      );
      const keywordHit =
        !keywords.length || keywords.some((kw) => hay.includes(kw));
      if (!keywordHit) return;
      // Sem keywords configuradas: alertar só se valor alto no top.
      if (!keywords.length && !ufs.length) return;
      seen.add(control);
      count += 1;
    });
    return count;
  }

  function syncFavoritesIntoPipeline() {
    // Favoritas → Pipeline is explicit via "Enviar ao Pipeline".
  }

  function setPipelineStage(control, stage) {
    const canonical = normalizePipelineStage(stage);
    if (!control) return;
    ensurePipelineEntry(control, foundItem(control));
    if (!pipelineCache[control]) return;
    pipelineCache[control] = { ...pipelineCache[control], stage: canonical };
    fetch("/api/pipeline", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ control_number: control, stage: canonical }),
    })
      .then((r) => r.json())
      .then((payload) => {
        if (payload && payload.items) applyPipelinePayload(payload);
        renderPipeline();
      })
      .catch(() => renderPipeline());
    renderPipeline();
  }

  function removePipelineEntry(control) {
    delete pipelineCache[control];
    fetch("/api/pipeline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "remove", control_number: control }),
    })
      .then((r) => r.json())
      .then((payload) => {
        if (payload && payload.items) applyPipelinePayload(payload);
        renderPipeline();
      })
      .catch(() => renderPipeline());
    renderPipeline();
  }

  function zeroMetrics() {
    if (els.metricMatched) els.metricMatched.textContent = "0";
    if (els.metricActive) els.metricActive.textContent = "0";
    if (els.metricUfs) els.metricUfs.textContent = "0";
    if (els.metricValue) els.metricValue.textContent = money(0);
  }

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
      const sum = sumPublicEstimated(items);
      totalValue = sum > 0 ? sum : null;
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
      activeView === "favorites"
        ? "Favoritos locais"
        : activeView === "home"
          ? "Painel analítico"
          : "Radar · pronto"
    );
    if (els.error) els.error.hidden = true;
    if (els.body) {
      els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">${idleMessage()}</td></tr>`;
    }
    if (els.radarCards && activeView === "radar") {
      els.radarCards.innerHTML = `<p class="empty">${idleMessage()}</p>`;
    }
    setActiveChip(null);
  }

  function logisticsCell(item) {
    if (item.low_logistics_cost && item.logistics_badge) {
      const dist =
        item.distance_km != null
          ? ` title="${escapeHtml(String(item.distance_km))} km"`
          : "";
      return `<span class="badge logistics"${dist}>${escapeHtml(item.logistics_badge)}</span>`;
    }
    return `<span class="badge logistics-muted">—</span>`;
  }

  function rowActionsHtml(item, favs, variant) {
    const control = item.control_number || "";
    const path =
      item.detail_path || `/bidding/${encodeURIComponent(control)}`;
    const starred = favs.has(control);
    const inPipe = isInPipeline(control);
    // Stacked cluster: primary Abrir, secondary Favoritar / Pipeline.
    // Short labels + title keep text readable in the narrow action column.
    const open = `<a class="row-cta primary gold-interactive" href="${escapeHtml(path)}" title="Abrir edital"><span class="cta-label">Abrir edital</span></a>`;
    if (variant === "favorites") {
      const send = inPipe
        ? `<button type="button" class="row-cta secondary is-on" data-pipe-add="${escapeHtml(control)}" disabled title="Já está no Pipeline"><span class="cta-ico" aria-hidden="true">▤</span><span class="cta-label">No Pipeline</span></button>`
        : `<button type="button" class="row-cta secondary gold-interactive" data-pipe-add="${escapeHtml(control)}" title="Enviar à coluna Oportunidades"><span class="cta-ico" aria-hidden="true">▤</span><span class="cta-label">Pipeline</span></button>`;
      return `${open}${send}`;
    }
    const favTitle = starred ? "Remover das Favoritas" : "Adicionar às Favoritas";
    const favLabel = starred ? "Favorita" : "Favoritar";
    const fav = `<button type="button" class="row-cta secondary${starred ? " is-on" : ""}" data-fav="${escapeHtml(control)}" aria-pressed="${starred ? "true" : "false"}" title="${favTitle}"><span class="cta-ico" aria-hidden="true">${starred ? "★" : "☆"}</span><span class="cta-label">${favLabel}</span></button>`;
    return `${open}${fav}`;
  }

  function rowHtml(item, favs, variant) {
    const control = item.control_number || "";
    const path =
      item.detail_path || `/bidding/${encodeURIComponent(control)}`;
    const statusClass = item.status === "active" ? "active" : "closed";
    const statusLabel = item.status === "active" ? "Ativa" : "Encerrada";
    const summary = item.executive_summary || "—";
    const starred = favs.has(control);
    const muni = item.municipality || "—";
    const mode = variant || "radar";
    return `<tr data-control="${escapeHtml(control)}">
      <td class="fav-col">
        <button
          type="button"
          class="fav-btn${starred ? " is-on" : ""}"
          data-fav="${escapeHtml(control)}"
          aria-pressed="${starred ? "true" : "false"}"
          title="${starred ? "Remover das Favoritas" : "Adicionar às Favoritas"}"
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
      <td class="col-muni" title="${escapeHtml(muni)}">${escapeHtml(muni)}</td>
      <td class="col-logistics">${logisticsCell(item)}</td>
      <td class="col-value">${estimatedValueHtml(item)}</td>
      <td class="col-close">${escapeHtml(formatClose(item.proposal_close_at, item.countdown_label))}</td>
      <td class="col-status"><span class="badge ${statusClass}">${statusLabel}</span></td>
      <td class="col-action">
        <div class="row-actions">${rowActionsHtml(item, favs, mode)}</div>
      </td>
    </tr>`;
  }

  function truncateText(value, max) {
    const text = String(value || "").trim();
    if (!text) return "";
    if (text.length <= max) return text;
    return `${text.slice(0, Math.max(0, max - 1))}…`;
  }

  function categoryTagHtml(item) {
    const tag = String(item.category_tag || "").trim();
    if (!tag) return "";
    const isConcession =
      item.skip_goods_cogs ||
      /loca[cç][aã]o|im[oó]vel|concess/i.test(tag) ||
      item.object_nature === "concession" ||
      item.object_nature === "rental";
    return `<span class="radar-category-tag${
      isConcession ? " is-concession" : ""
    }" title="${escapeHtml(
      isConcession
        ? "Locação/concessão — sem cotação de mercadoria"
        : "Categoria semântica (pós-PNCP)"
    )}">${escapeHtml(tag)}</span>`;
  }

  function opportunityCardHtml(item, favs) {
    const control = item.control_number || "";
    const path =
      item.detail_path || `/bidding/${encodeURIComponent(control)}`;
    const place =
      [item.municipality, item.uf].filter(Boolean).join(" – ") || "—";
    const agency = item.agency_name || "Órgão não informado";
    const preview = truncateText(
      item.object_preview || item.executive_summary || item.object_text || "",
      110
    );
    const badge = countdownBadgeHtml(item);
    const cat = categoryTagHtml(item);
    const modality = item.modality_name
      ? `<span class="badge badge-modality">${escapeHtml(item.modality_name)}</span>`
      : "";
    const relevance = item.relevance_score
      ? `<span class="badge badge-relevance" data-band="${escapeHtml(item.relevance_band || "")}">Relevância ${escapeHtml(String(item.relevance_score))}</span>`
      : "";
    return `<article class="opp-card" data-control="${escapeHtml(control)}">
      <div class="opp-main">
        <a class="opp-summary" href="${escapeHtml(path)}">${
          preview
            ? escapeHtml(preview)
            : '<span class="muted">Sem resumo — abrir edital</span>'
        }</a>
        <p class="opp-agency">${escapeHtml(agency)} · ${escapeHtml(place)}</p>
        <div class="opp-badges">${relevance}${modality}${badge}${cat}</div>
      </div>
      <div class="opp-value">${estimatedValueHtml(item)}</div>
      <div class="opp-actions row-actions">${rowActionsHtml(item, favs, "radar")}</div>
    </article>`;
  }

  function setRadarFeedMode(mode, meta) {
    const isSearch = mode === "search";
    if (els.radarFeed) {
      els.radarFeed.dataset.feedMode = isSearch ? "search" : "cache";
    }
    if (els.radarFeedKicker) {
      els.radarFeedKicker.textContent = isSearch
        ? "Busca PNCP"
        : "Cache local";
    }
    if (els.radarFeedTitle) {
      els.radarFeedTitle.textContent =
        (meta && meta.title) ||
        (isSearch ? "Resultados da busca PNCP" : "Feed do cache");
    }
  }

  function renderRadarCards(items, meta) {
    if (!els.radarCards) return;
    const favs = readFavorites();
    const rows = Array.isArray(items) ? items : [];
    if (els.radarFeedSub) {
      els.radarFeedSub.textContent =
        (meta && meta.subtitle) ||
        (rows.length
          ? `${rows.length} oportunidade(s)`
          : "Ajuste os filtros ou busque no PNCP");
    }
    setRadarFeedMode(
      (meta && meta.mode) || (hasLoaded ? "search" : "cache"),
      meta
    );
    if (!rows.length) {
      els.radarCards.innerHTML = `<p class="empty">${
        hasLoaded
          ? "Nenhuma oportunidade para os filtros atuais."
          : "Nenhum edital no cache alinhado aos filtros. Busque no PNCP ou alargue capital/UF."
      }</p>`;
      return;
    }
    els.radarCards.innerHTML = rows
      .map((item) => opportunityCardHtml(item, favs))
      .join("");
  }

  function renderRows(items) {
    const favs = readFavorites();
    renderRadarCards(items, {
      mode: hasLoaded ? "search" : "cache",
      title: hasLoaded ? "Resultados da busca PNCP" : "Feed do cache",
      subtitle: hasLoaded
        ? `${(items || []).length} resultado(s) da busca — separado do feed do cache`
        : undefined,
    });
    // Stash shells for instant detail paint.
    (items || []).forEach((item) => {
      if (!item || !item.control_number) return;
      try {
        const key = "apex.dashboard.detail_cache";
        const raw = JSON.parse(sessionStorage.getItem(key) || "{}");
        const map = raw && typeof raw === "object" ? raw : {};
        map[item.control_number] = {
          ...item,
          arbitration: item.arbitration || {},
          _cached_at: new Date().toISOString(),
        };
        sessionStorage.setItem(key, JSON.stringify(map));
      } catch {
        /* ignore */
      }
    });
    if (!els.body) return;
    if (!items.length) {
      els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">${
        hasLoaded ? "Nenhuma licitação para os filtros atuais." : idleMessage()
      }</td></tr>`;
      return;
    }
    els.body.innerHTML = items.map((item) => rowHtml(item, favs, "radar")).join("");
  }

  async function loadRadarFeed() {
    syncInterestChips();
    syncCapitalChips();
    syncOfferKindChips();
    syncModalityChips();
    syncHomeUfSelect();
    syncCapitalToMaxInput();
    const interests = readInterests();
    const capital = readCapitalFilter();
    const offerKind = readOfferKind();
    const modality = readModality();
    const homeUf = readHomeUf();
    const minVal = els.minValue ? (els.minValue.value || "").trim() : "";
    if (homeUf) {
      setSelectedUfs([homeUf]);
      // Warm municipality typeahead for the sticky UF (placeholder + status).
      try {
        const names = await loadMunicipalitiesForUf(homeUf);
        lastMunicipalities = names;
        setMunicipalityStatus(homeUf, names.length);
        await ensureMunicipalityOptions(names);
      } catch {
        setMunicipalityStatus(homeUf, 0);
      }
    } else if (selectedUfs().length === 0) {
      setSelectedUfs([]);
    }
    const params = new URLSearchParams();
    if (interests.length) params.set("interests", interests.join(","));
    if (capital.max != null) params.set("max_value", String(capital.max));
    if (minVal) params.set("min_value", minVal);
    if (offerKind && offerKind !== "all") params.set("offer_kind", offerKind);
    if (modality && modality !== "all") params.set("modality", modality);
    if (homeUf) params.set("uf", homeUf);
    const qs = params.toString() ? `?${params.toString()}` : "";
    if (els.radarCards) {
      els.radarCards.innerHTML = '<p class="empty">Carregando feed do cache…</p>';
    }
    try {
      const response = await fetch(`/api/cache/overview${qs}`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      const rows = (payload.highlights || []).map((row) => ({
        ...row,
        status: "active",
        executive_summary: row.executive_summary || row.object_preview || "",
      }));
      hasLoaded = false;
      lastHighlights = rows;
      const bits = [];
      if (interests.length) {
        bits.push(interests.map((k) => INTEREST_LABELS[k] || k).join(" · "));
      } else {
        bits.push("sem interesse");
      }
      if (modality && modality !== "all") {
        bits.push(MODALITY_LABELS[modality] || modality);
      }
      if (offerKind && offerKind !== "all") {
        bits.push(OFFER_KIND_LABELS[offerKind] || offerKind);
      }
      if (minVal) bits.push(`mín. ${money(minVal)}`);
      if (capital.max != null) bits.push(capitalFilterLabel(capital));
      if (homeUf) bits.push(`UF ${homeUf}`);
      const poolHint = formatPoolCounts(payload.kind_counts, payload.modality_counts);
      renderRadarCards(rows, {
        mode: "cache",
        title: "Feed do cache",
        subtitle: [
          bits.length
            ? `Filtrado: ${bits.join(" · ")} · ${rows.length} destaque(s)`
            : `${rows.length} destaque(s) salvos — ajuste os filtros`,
          poolHint,
        ]
          .filter(Boolean)
          .join(" · "),
      });
      renderMetrics({
        items: rows,
        matched: rows.length,
        metrics: {
          matched: rows.length,
          active: rows.filter((row) => row.status !== "closed").length,
          uf_count: homeUf
            ? 1
            : new Set(
                rows.map((row) => String(row.uf || "").trim().toUpperCase()).filter(Boolean)
              ).size,
          total_estimated_value: sumPublicEstimated(rows),
        },
      });
      setSummary(
        `Radar · feed cache · ${rows.length} destaque(s)${homeUf ? ` · ${homeUf}` : ""}`
      );
    } catch (err) {
      if (els.radarCards) {
        els.radarCards.innerHTML = `<p class="empty">Falha ao carregar feed: ${escapeHtml(
          err.message || String(err)
        )}</p>`;
      }
      setSummary("Radar · feed indisponível");
    }
  }

  function renderFavorites() {
    if (!els.favoritesBody) return;
    const rows = favoriteItemsFromStorage();
    const favs = readFavorites();
    const emptyEl = document.getElementById("favorites-empty");
    const tableWrap = document.getElementById("favorites-table-wrap");
    if (!rows.length) {
      els.favoritesBody.innerHTML = "";
      if (emptyEl) emptyEl.hidden = false;
      if (tableWrap) tableWrap.hidden = true;
      setSummary("0 favorito(s)");
      return;
    }
    if (emptyEl) emptyEl.hidden = true;
    if (tableWrap) tableWrap.hidden = false;
    els.favoritesBody.innerHTML = rows
      .map((item) => favoritesRowHtml(item, favs))
      .join("");
    setSummary(`${rows.length} favorito(s)`);
  }

  function favoritesRowHtml(item, favs) {
    const control = item.control_number || "";
    const path =
      item.detail_path || `/bidding/${encodeURIComponent(control)}`;
    const summary = truncateText(
      item.executive_summary || item.object_preview || item.object_text || "",
      96
    );
    const starred = favs.has(control);
    const place = item.municipality || "—";
    const badge = countdownBadgeHtml(item);
    return `<tr data-control="${escapeHtml(control)}">
      <td class="fav-col">
        <button type="button" class="fav-btn${starred ? " is-on" : ""}" data-fav="${escapeHtml(control)}" aria-pressed="${starred ? "true" : "false"}">${starred ? "★" : "☆"}</button>
      </td>
      <td class="summary col-summary">
        <a class="control-link" href="${escapeHtml(path)}">${escapeHtml(summary || "—")}</a>
      </td>
      <td class="agency-cell col-agency" title="${escapeHtml(item.agency_name || "")}">${escapeHtml(item.agency_name || "—")}</td>
      <td class="col-uf">${escapeHtml(item.uf || "—")}</td>
      <td class="col-muni">${escapeHtml(place)}</td>
      <td class="col-value">${estimatedValueHtml(item)}</td>
      <td class="col-close">${badge || escapeHtml(formatClose(item.proposal_close_at, item.countdown_label))}</td>
      <td class="col-action"><div class="row-actions">${rowActionsHtml(item, favs, "favorites")}</div></td>
    </tr>`;
  }

  function pipelineStageOptions(current) {
    return PIPELINE_STAGES.map((stage) => {
      const selected = stage === current ? " selected" : "";
      return `<option value="${escapeHtml(stage)}"${selected}>${escapeHtml(
        PIPELINE_LABELS[stage] || stage
      )}</option>`;
    }).join("");
  }

  function renderPipeline() {
    syncFavoritesIntoPipeline();
    const map = readPipeline();
    const byStage = {
      oportunidades: [],
      analise_edital: [],
      em_cotacao: [],
      proposta_enviada: [],
      vencidas_ganhas: [],
    };
    Object.values(map).forEach((entry) => {
      const stage = normalizePipelineStage(entry.stage);
      if (!byStage[stage]) byStage[stage] = [];
      byStage[stage].push(entry);
    });

    function cardsHtml(list, stage) {
      if (!list.length) {
        return '<p class="kanban-empty">Vazio</p>';
      }
      return list
        .map((entry) => {
          const control = entry.control_number || "";
          const path =
            entry.detail_path || `/bidding/${encodeURIComponent(control)}`;
          const place =
            [entry.municipality, entry.uf].filter(Boolean).join(" – ") || "—";
          const resumo = truncateText(
            entry.executive_summary ||
              entry.object_preview ||
              entry.agency_name ||
              control ||
              "—",
            72
          );
          const agency = entry.agency_name || "Órgão";
          const badge = countdownBadgeHtml(entry);
          const prazoBits = [
            entry.proposal_deadline ? `proposta ${formatBrDateTime(entry.proposal_deadline)}` : "",
            entry.session_date ? `sessão ${formatBrDateTime(entry.session_date)}` : "",
            entry.delivery_deadline ? `entrega ${formatBrDateTime(entry.delivery_deadline)}` : "",
            entry.expected_payment ? `pagamento ${formatBrDateTime(entry.expected_payment)}` : "",
          ].filter(Boolean);
          const prazoHtml = prazoBits.length
            ? `<p class="kc-deadlines">${prazoBits
                .map((bit) => `<span>${escapeHtml(bit)}</span>`)
                .join("")}</p>`
            : "";
          return `<article class="kanban-card" draggable="true" data-control="${escapeHtml(control)}">
            <a class="kc-title" href="${escapeHtml(path)}">${escapeHtml(resumo)}</a>
            <p class="kc-agency">${escapeHtml(agency)}</p>
            <p class="kc-meta">${escapeHtml(place)} · <strong>${estimatedValueHtml(
              entry
            )}</strong></p>
            ${prazoHtml}
            ${badge ? `<div class="kc-badge-row">${badge}</div>` : ""}
            <div class="kc-actions">
              <a class="row-cta secondary" href="${escapeHtml(path)}">Abrir</a>
              <label class="kc-stage-label">
                <span class="sr-only">Estágio</span>
                <select class="kc-stage-select" data-pipe-stage="${escapeHtml(control)}" aria-label="Mover estágio">
                  ${pipelineStageOptions(stage)}
                </select>
              </label>
              <button type="button" class="ghost kc-remove" data-pipe-remove="${escapeHtml(control)}" title="Remover">✕</button>
            </div>
          </article>`;
        })
        .join("");
    }

    PIPELINE_STAGES.forEach((stage) => {
      const node = document.getElementById(KANBAN_DOM_IDS[stage]);
      if (node) node.innerHTML = cardsHtml(byStage[stage] || [], stage);
    });
    setSummary(`${Object.keys(map).length} no pipeline`);
  }

  function brDateToIso(value) {
    const text = String(value || "").trim();
    const br = text.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
    if (br) return `${br[3]}-${br[2]}-${br[1]}`;
    return text;
  }

  function formatBrDateTime(value) {
    if (!value) return "";
    const text = String(value).trim();
    const match = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
    if (!match) return text;
    const date = `${match[3]}/${match[2]}/${match[1]}`;
    return match[4] ? `${date} ${match[4]}:${match[5]}` : date;
  }

  function countGrokAudits(payload) {
    if (payload && payload.grok_audit_count != null) {
      return Number(payload.grok_audit_count) || 0;
    }
    return 0;
  }

  function renderHomeExecutiveCards(payload) {
    if (els.homeFavorites) {
      const serverFavs =
        payload && payload.favorites_count != null
          ? Number(payload.favorites_count)
          : readFavorites().size;
      els.homeFavorites.textContent = String(serverFavs);
    }
    if (els.homeTotal) els.homeTotal.textContent = String((payload && payload.total_count) || 0);
    if (els.homeActive) {
      els.homeActive.textContent = String((payload && payload.active_count) || 0);
    }
    if (els.homeValue) {
      els.homeValue.textContent = money(
        (payload && (payload.active_pipeline_value || payload.estimated_pipeline_value)) || 0
      );
    }
    if (els.homeCacheMeta || document.getElementById("home-cache-meta")) {
      const secretN = Number(
        (payload &&
          (payload.budget_secret_active_count != null
            ? payload.budget_secret_active_count
            : payload.budget_secret_count)) ||
          0
      );
      const metaEl = document.getElementById("home-value-secret-hint");
      if (metaEl) {
        metaEl.hidden = !(secretN > 0);
        metaEl.textContent =
          secretN > 0
            ? `${secretN} edital(is) com valor sigiloso excluído(s) da soma`
            : "";
      }
    }

    const todayCount = Number((payload && payload.closing_today_count) || 0);
    const tomorrowCount = Number((payload && payload.closing_tomorrow_count) || 0);
    if (els.homeClosing) {
      els.homeClosing.textContent = `${todayCount} / ${tomorrowCount}`;
    }
    if (els.homeClosingMeta) {
      els.homeClosingMeta.textContent =
        todayCount + tomorrowCount > 0
          ? "Hoje · amanhã (ativas no cache)"
          : "Nenhum pregão encerrando nas próximas 48h";
    }

    const audits = countGrokAudits(payload);
    if (els.homeGrokAudits) els.homeGrokAudits.textContent = String(audits);
    if (els.homeGrokAuditsMeta) {
      els.homeGrokAuditsMeta.textContent =
        audits > 0
          ? `${audits} análise(s) concluída(s) do edital`
          : "Nenhuma análise concluída ainda";
    }

    const propostas =
      payload && payload.propostas_pendentes_count != null
        ? Number(payload.propostas_pendentes_count)
        : Object.values(readPipeline()).filter(
            (entry) =>
              normalizePipelineStage(entry.stage) === "proposta_enviada"
          ).length;
    if (els.homePropostas) els.homePropostas.textContent = String(propostas);
    if (els.homePropostasMeta) {
      els.homePropostasMeta.textContent =
        "Estágio Proposta Enviada / Aguardando Pregão";
    }
  }

  function capitalFilterLabel(filter) {
    if (!filter || filter.preset === "all" || filter.max == null) return "";
    return `até ${money(filter.max)}`;
  }

  function readHomeUf() {
    try {
      const raw = (localStorage.getItem(HOME_UF_KEY) || "").trim().toUpperCase();
      if (!raw || raw === "BR" || raw === "BRASIL") return "";
      return BRAZIL_UFS.includes(raw) ? raw : "";
    } catch {
      return "";
    }
  }

  function writeHomeUf(uf) {
    const code = String(uf || "").trim().toUpperCase();
    const next = BRAZIL_UFS.includes(code) ? code : "";
    try {
      if (next) localStorage.setItem(HOME_UF_KEY, next);
      else localStorage.removeItem(HOME_UF_KEY);
    } catch {
      /* ignore */
    }
    if (els.homeUf) els.homeUf.value = next;
    return next;
  }

  function syncHomeUfSelect() {
    if (!els.homeUf) return;
    els.homeUf.value = readHomeUf();
  }

  function renderHomeAnalytics(payload) {
    const map = readPipeline();
    const counts = {
      oportunidades: 0,
      analise_edital: 0,
      em_cotacao: 0,
      proposta_enviada: 0,
      vencidas_ganhas: 0,
    };
    Object.values(map).forEach((entry) => {
      const stage = normalizePipelineStage(entry.stage);
      if (counts[stage] != null) counts[stage] += 1;
    });
    if (els.homeFunnelBars) {
      els.homeFunnelBars.querySelectorAll("[data-stage-count]").forEach((node) => {
        const stage = node.getAttribute("data-stage-count") || "";
        node.textContent = String(counts[stage] || 0);
      });
    }
    if (els.homeFavList) {
      const favs = favoriteItemsFromStorage().slice(0, 4);
      if (!favs.length) {
        els.homeFavList.innerHTML =
          '<p class="empty muted">Nenhuma favorita ainda — marque no Radar.</p>';
      } else {
        els.homeFavList.innerHTML = `<ul class="home-fav-mini">${favs
          .map((row) => {
            const place =
              [row.municipality, row.uf].filter(Boolean).join(" · ") || "—";
            const path =
              row.detail_path ||
              `/bidding/${encodeURIComponent(row.control_number || "")}`;
            return `<li>
              <a href="${escapeHtml(path)}">${escapeHtml(place)}</a>
              <span class="muted">${estimatedValueHtml(row)}</span>
            </li>`;
          })
          .join("")}</ul>`;
      }
    }
    const pipeTotal = Object.values(counts).reduce((a, b) => a + b, 0);
    const favCount =
      payload && payload.favorites_count != null
        ? payload.favorites_count
        : readFavorites().size;
    setSummary(
      `Carteira · ${favCount} favorita(s) · ${pipeTotal} no funil · cache ${
        (payload && payload.total_count) || 0
      }`
    );
  }

  function renderOpsWarnings(payload) {
    const box = document.getElementById("ops-warnings");
    const syncLine = document.getElementById("sync-status-line");
    const sync = payload.sync_status || {};
    if (syncLine) {
      syncLine.textContent = sync.finished_at
        ? `Última atualização do PNCP: ${formatBrDateTime(sync.finished_at)} · ${sync.ok ? "concluída" : "com erro"}`
        : "Nenhuma atualização do PNCP ainda. Rode scripts/sync_pncp.sh.";
    }
    if (els.homeSync && sync.finished_at) {
      els.homeSync.textContent = `PNCP atualizado em ${formatBrDateTime(sync.finished_at)}`;
    }
    if (!box) return;
    const bits = [];
    (payload.compliance_warnings || []).forEach((doc) => {
      const when = formatBrDateTime(doc.expires_on);
      if (doc.status === "expired") bits.push(`Documento vencido: ${doc.label}${when ? ` (${when})` : ""}`);
      else if (doc.status === "soon") bits.push(`Documento vence em breve: ${doc.label}${when ? ` (${when})` : ""}`);
    });
    (payload.deadline_warnings || []).forEach((row) => {
      bits.push(`${row.status === "overdue" ? "Prazo vencido" : "Prazo próximo"}: ${row.label} em ${formatBrDateTime(row.date)}`);
    });
    if (!bits.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.innerHTML = bits.map((text) => `<p>${escapeHtml(text)}</p>`).join("");
  }

  async function loadSuppliersAdmin() {
    const list = document.getElementById("supplier-list");
    if (!list) return;
    const response = await fetch("/api/suppliers");
    const payload = await response.json().catch(() => ({}));
    list.innerHTML = (payload.items || [])
      .map(
        (row) =>
          `<li><strong>${escapeHtml(row.name)}</strong> ${escapeHtml(row.cnpj || "")} · ${escapeHtml(row.contact || "")}</li>`
      )
      .join("") || "<li>Nenhum fornecedor cadastrado.</li>";
  }

  async function loadComplianceAdmin() {
    const box = document.getElementById("compliance-list");
    if (!box) return;
    const response = await fetch("/api/compliance");
    const payload = await response.json().catch(() => ({}));
    box.innerHTML = (payload.items || [])
      .map(
        (doc) => `<form class="compliance-row" data-code="${escapeHtml(doc.code)}">
          <strong>${escapeHtml(doc.label)}</strong>
          <span class="badge">${escapeHtml(doc.status === "expired" ? "vencido" : doc.status === "soon" ? "vence em breve" : doc.status === "ok" ? "em dia" : "faltando")}</span>
          <label>Validade <input name="expires_on" type="text" inputmode="numeric" placeholder="DD/MM/AAAA" maxlength="10" value="${escapeHtml(formatBrDateTime(doc.expires_on || ""))}"></label>
          <label>Arquivo <input name="file" type="file" accept=".pdf,.png,.jpg,.jpeg,.webp"></label>
          ${doc.file_ref ? `<a href="/api/compliance/file?code=${encodeURIComponent(doc.code)}">Arquivo enviado</a>` : `<span class="muted">Nenhum arquivo enviado</span>`}
          <button type="submit" class="row-cta secondary">Salvar</button>
        </form>`
      )
      .join("");
    box.querySelectorAll("form").forEach((form) => {
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const data = new FormData(form);
        await fetch("/api/compliance", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            code: form.dataset.code,
            expires_on: brDateToIso(data.get("expires_on")),
          }),
        });
        const file = data.get("file");
        if (file && file.size) {
          if (file.size > 8 * 1024 * 1024) {
            window.alert("O arquivo passa de 8 MB.");
            return;
          }
          const content_base64 = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || "").split(",").pop());
            reader.onerror = () => reject(reader.error);
            reader.readAsDataURL(file);
          });
          await fetch("/api/compliance/file", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              code: form.dataset.code,
              filename: file.name,
              content_base64,
            }),
          });
        }
        loadComplianceAdmin().catch(() => {});
      });
    });
  }

  async function loadHomeRelevant() {
    if (!els.homeHighlights) return;
    els.homeHighlights.innerHTML = `<p class="state-loading">Carregando oportunidades do cache…</p>`;
    const uf = typeof readHomeUf === "function" ? readHomeUf() : "";
    const params = new URLSearchParams({ status: "active", sort: "value_desc" });
    if (uf) params.set("uf", uf);
    try {
      const response = await fetch(`/api/bids?${params.toString()}`);
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      const rows = (payload.items || [])
        .slice()
        .sort((a, b) => Number(b.relevance_score || 0) - Number(a.relevance_score || 0))
        .slice(0, 6);
      if (!rows.length) {
        els.homeHighlights.innerHTML = `<div class="state-empty"><p class="state-title">Cache sem editais ativos</p><p>Abra o Radar e busque no PNCP para a UF do perfil.</p></div>`;
        return;
      }
      const favs = readFavorites();
      els.homeHighlights.innerHTML = rows.map((row) => opportunityCardHtml(row, favs)).join("");
    } catch (err) {
      els.homeHighlights.innerHTML = `<div class="state-error"><p class="state-title">Não foi possível ler o cache</p><p>${escapeHtml(err.message || String(err))}</p></div>`;
    }
  }

  async function loadHomeOverview() {
    try {
      const response = await fetch("/api/cache/overview");
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      renderHomeExecutiveCards(payload);
      if (els.homeSync) els.homeSync.textContent = formatSync(payload.last_sync);
      renderHomeAnalytics(payload);
      renderOpsWarnings(payload);
      loadHomeRelevant().catch(() => {});
    } catch (err) {
      renderHomeExecutiveCards({});
      renderHomeAnalytics({});
      setSummary("Dashboard · cache indisponível");
    }
  }

  function renderHomeHighlights(rows, interests, capital, homeUf) {
    if (!els.homeHighlights) return;
    lastHighlights = Array.isArray(rows) ? rows.slice() : [];
    const favs = readFavorites();
    const labels = (interests || readInterests())
      .map((k) => INTEREST_LABELS[k] || k)
      .filter(Boolean);
    const capLabel = capitalFilterLabel(capital || readCapitalFilter());
    const ufLabel = (homeUf || readHomeUf() || "").trim().toUpperCase();
    if (els.homeHighlightsSub) {
      const bits = [];
      if (labels.length) bits.push(labels.join(" · "));
      if (capLabel) bits.push(capLabel);
      if (ufLabel) bits.push(`UF ${ufLabel}`);
      els.homeHighlightsSub.textContent = bits.length
        ? `Filtrado por: ${bits.join(" · ")}`
        : "Escolha o que você vende, o valor e o estado acima";
    }
    if (!rows.length) {
      els.homeHighlights.innerHTML =
        '<p class="empty">Nenhuma oportunidade alinhada aos interesses e ao teto no cache. Ajuste os filtros ou abra o Radar.</p>';
      return;
    }
    els.homeHighlights.innerHTML = `
      <ul class="home-top-list">
        ${rows
          .map((row) => {
            const control = row.control_number || "";
            const path =
              row.detail_path ||
              `/bidding/${encodeURIComponent(control)}`;
            const place =
              [row.municipality, row.uf].filter(Boolean).join(" · ") || "—";
            const agency = row.agency_name || "Órgão não informado";
            const preview = (row.object_preview || row.executive_summary || "").trim();
            const shortPreview = preview
              ? preview.length > 96
                ? `${preview.slice(0, 93)}…`
                : preview
              : "";
            const starred = favs.has(control);
            return `<li class="home-top-card">
              <div class="top-copy">
                <p class="top-agency">${escapeHtml(agency)}</p>
                <p class="top-meta">${escapeHtml(place)}${
                  shortPreview ? ` · ${escapeHtml(shortPreview)}` : ""
                }</p>
                <p class="top-value">${estimatedValueHtml(row)}</p>
              </div>
              <div class="top-actions">
                <a href="${escapeHtml(path)}" class="row-cta primary gold-interactive" title="Abrir edital"><span class="cta-label">Abrir edital</span></a>
                <button
                  type="button"
                  class="row-cta secondary${starred ? " is-on" : ""}"
                  data-fav="${escapeHtml(control)}"
                  aria-pressed="${starred ? "true" : "false"}"
                  title="${starred ? "Remover das Favoritas" : "Adicionar às Favoritas"}"
                ><span class="cta-ico" aria-hidden="true">${starred ? "★" : "☆"}</span><span class="cta-label">${starred ? "Favorita" : "Favoritar"}</span></button>
              </div>
            </li>`;
          })
          .join("")}
      </ul>`;
  }

  async function loadIntegrations() {
    if (!els.slackStatus) return;
    fillAlertForm(readAlertRules());
    try {
      const response = await fetch("/api/integrations");
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      const slack = payload.slack || {};
      const connected = !!slack.configured;
      els.slackStatus.textContent = connected
        ? "Status: conectado (env)"
        : `Status: ${slack.status || "ausente"}`;
      if (els.slackWebhook) {
        els.slackWebhook.textContent = slack.webhook_masked || "(não configurado)";
      }
      if (els.slackDetail) els.slackDetail.textContent = slack.detail || "";
      if (els.slackConnPill) {
        els.slackConnPill.dataset.state = connected ? "ok" : "off";
        els.slackConnPill.textContent = connected ? "Connected" : "Not connected";
      }
      if (els.slackConnectBtn && slack.connect_url) {
        els.slackConnectBtn.href = slack.connect_url;
      }
      if (els.slackWebhookCreateBtn && slack.webhook_create_url) {
        els.slackWebhookCreateBtn.href = slack.webhook_create_url;
      }
      if (els.slackDocsBtn && slack.docs_url) {
        els.slackDocsBtn.href = slack.docs_url;
      }
      if (els.slackSteps && Array.isArray(slack.setup_steps)) {
        els.slackSteps.innerHTML = slack.setup_steps
          .map((step) => `<li>${escapeHtml(step)}</li>`)
          .join("");
      }
      const rules = payload.alert_rules || {};
      if (els.alertThreshold && rules.margin_threshold_pct != null) {
        els.alertThreshold.textContent = String(rules.margin_threshold_pct);
      }
      setSummary("Configurações · status seguro");
    } catch (err) {
      els.slackStatus.textContent = "Status: erro ao carregar";
      if (els.slackDetail) els.slackDetail.textContent = err.message || String(err);
      if (els.slackConnPill) {
        els.slackConnPill.dataset.state = "err";
        els.slackConnPill.textContent = "Erro";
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

  function setDocumentTitle(view) {
    const titles = {
      home: "Dashboard · Apex Holding",
      analise: "Análise de Edital · Apex Holding",
      radar: "Radar de Oportunidades · Apex Holding",
      favorites: "Favoritas · Apex Holding",
      pipeline: "Pipeline · Apex Holding",
      settings: "Configurações · Apex Holding",
    };
    document.title = titles[view] || titles.home;
  }

  function setView(view) {
    const allowed = ["home", "analise", "radar", "favorites", "pipeline", "settings"];
    activeView = allowed.includes(view) ? view : "home";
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
    setDocumentTitle(activeView);
    // Keep URL hash aligned (detail "Voltar ao Radar" uses /#radar).
    try {
      const nextHash = `#${activeView}`;
      if (window.location.hash !== nextHash) {
        history.replaceState(null, "", nextHash);
      }
    } catch {
      /* ignore */
    }

    if (activeView === "home") {
      loadHomeOverview();
    } else if (activeView === "favorites") {
      renderFavorites();
    } else if (activeView === "pipeline") {
      renderPipeline();
    } else if (activeView === "settings") {
      loadIntegrations();
      loadCompanyProfile();
      loadSuppliersAdmin().catch(() => {});
      loadComplianceAdmin().catch(() => {});
      fetch("/api/sync/status").then((r) => r.json()).then((payload) => renderOpsWarnings({ sync_status: payload.sync })).catch(() => {});
    } else if (activeView === "analise") {
      setSummary("Análise de Edital");
    } else if (activeView === "radar") {
      syncInterestChips();
      syncCapitalChips();
      syncOfferKindChips();
      syncModalityChips();
      syncHomeUfSelect();
      syncCapitalToMaxInput();
      if (hasLoaded) {
        renderRows(lastItems);
        setSummary("Radar · resultados em memória");
      } else {
        loadRadarFeed();
      }
    }
  }

  const LIVE_PNCP_MSG =
    "Consultando Portal do Governo Federal em Tempo Real...";
  /** Hard abort do fetch — varredura portal páginas 1–3 (tam_pagina=50). */
  const LIVE_FETCH_CLIENT_TIMEOUT_MS = 25000;

  function mayHitLivePncp() {
    const q = (els.search && els.search.value ? els.search.value : "").trim();
    const ufs = selectedUfs();
    const stickyUf = readHomeUf();
    const muni = (els.municipality && els.municipality.value
      ? els.municipality.value
      : ""
    ).trim();
    // Município sozinho não força live — só termo/UF (evita hang sem critério PNCP).
    return Boolean(q || ufs.length || stickyUf);
  }

  function stopLiveLoading() {
    if (els.radarStatus) {
      els.radarStatus.hidden = true;
      els.radarStatus.className = "radar-status";
      els.radarStatus.innerHTML = "";
    }
  }

  function clearRadarMessages() {
    if (els.radarStatus) {
      els.radarStatus.hidden = true;
      els.radarStatus.innerHTML = "";
      els.radarStatus.className = "radar-status";
    }
    if (els.radarError) {
      els.radarError.hidden = true;
      els.radarError.innerHTML = "";
      els.radarError.className = "error radar-error";
    }
    if (els.error) {
      els.error.hidden = true;
      els.error.classList.remove("is-soft");
      els.error.textContent = "";
    }
  }

  function showRadarSoft(message) {
    if (!els.radarError) return;
    els.radarError.hidden = false;
    els.radarError.className = "error radar-error is-soft";
    els.radarError.innerHTML = `${escapeHtml(message)}
      <button type="button" class="ghost gold-interactive radar-retry" data-radar-retry>Tentar novamente</button>`;
  }

  function showRadarHard(message) {
    if (!els.radarError) return;
    els.radarError.hidden = false;
    els.radarError.className = "error radar-error";
    els.radarError.innerHTML = `${escapeHtml(message)}
      <button type="button" class="ghost gold-interactive radar-retry" data-radar-retry>Tentar novamente</button>`;
  }

  function showLiveLoadingState() {
    setSummary(LIVE_PNCP_MSG);
    if (els.radarStatus) {
      els.radarStatus.hidden = false;
      els.radarStatus.className = "radar-status is-loading";
      const ufLabel = (readHomeUf && readHomeUf()) || "";
      const progress = ufLabel
        ? ` Buscando em ${ufLabel}. Se a página não tiver esse estado, seguimos até 8 páginas.`
        : "";
      els.radarStatus.innerHTML = `<span class="live-fetch-spinner" aria-hidden="true"></span>
        <span>${LIVE_PNCP_MSG}${progress}</span>`;
    }
    // Não limpa o feed do cache: evita sobrepor/apagar o espaço principal.
    if (els.radarFeed) {
      els.radarFeed.dataset.feedMode = "cache";
    }
    if (els.radarFeedKicker) {
      els.radarFeedKicker.textContent = "Cache local (aguardando PNCP)";
    }
    if (!els.body) return;
    els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">
      <div class="live-fetch" role="status" aria-live="polite">
        <span class="live-fetch-spinner" aria-hidden="true"></span>
        <span class="live-fetch-label">${LIVE_PNCP_MSG}</span>
      </div>
    </td></tr>`;
  }

  async function paintPartialCacheResults(signal) {
    /** Resultados parciais instantâneos do SQLite enquanto o PNCP live corre. */
    try {
      const interests = readInterests();
      const capital = readCapitalFilter();
      const offerKind = readOfferKind();
      const modality = readModality();
      const homeUf = readHomeUf();
      const minVal = els.minValue ? (els.minValue.value || "").trim() : "";
      const params = new URLSearchParams();
      if (interests.length) params.set("interests", interests.join(","));
      if (capital.max != null) params.set("max_value", String(capital.max));
      if (minVal) params.set("min_value", minVal);
      if (offerKind && offerKind !== "all") params.set("offer_kind", offerKind);
      if (modality && modality !== "all") params.set("modality", modality);
      if (homeUf) params.set("uf", homeUf);
      const qs = params.toString() ? `?${params.toString()}` : "";
      const response = await fetch(`/api/cache/overview${qs}`, { signal });
      if (!response.ok || signal.aborted) return;
      const payload = await response.json();
      if (signal.aborted) return;
      const rows = (payload.highlights || []).map((row) => ({
        ...row,
        status: "active",
        executive_summary: row.executive_summary || row.object_preview || "",
        agency_name: row.agency_name || "",
        modality_name: row.modality_name || "",
        countdown_label: row.countdown_label || "",
        detail_path: row.detail_path || `/bidding/${row.control_number}`,
      }));
      if (!rows.length) return;
      lastHighlights = rows;
      // Tabela parcial: não marca hasLoaded (ainda aguarda /api/bids).
      renderRows(rows);
      setSummary(
        `${rows.length} resultado(s) parciais do cache · consultando PNCP…`
      );
      if (els.radarFeedKicker) {
        els.radarFeedKicker.textContent = "Parcial (cache) · PNCP em curso";
      }
    } catch {
      /* ignore — live segue */
    }
  }

  async function loadBids() {
    if (activeView !== "radar") {
      setView("radar");
    }
    clearRadarMessages();
    if (bidsAbort) {
      try {
        bidsAbort.abort();
      } catch {
        /* ignore */
      }
    }
    bidsAbort = new AbortController();
    const signal = bidsAbort.signal;
    let timedOutByClient = false;
    const clientTimeout = setTimeout(() => {
      timedOutByClient = true;
      try {
        bidsAbort.abort();
      } catch {
        /* ignore */
      }
    }, LIVE_FETCH_CLIENT_TIMEOUT_MS);

    const expectLive = mayHitLivePncp();
    if (expectLive) {
      showLiveLoadingState();
      // Pintura imediata do cache (não bloqueia o fetch live).
      void paintPartialCacheResults(signal);
    } else {
      setSummary("Consultando cache local…");
      if (els.radarStatus) {
        els.radarStatus.hidden = false;
        els.radarStatus.className = "radar-status is-loading";
        els.radarStatus.innerHTML =
          '<span class="live-fetch-spinner" aria-hidden="true"></span><span>Consultando cache local…</span>';
      }
      if (els.body) {
        els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">Carregando…</td></tr>`;
      }
    }

    // Sticky UF is canonical; keep hidden multi-select aligned.
    const stickyUf = readHomeUf();
    if (stickyUf) setSelectedUfs([stickyUf]);
    else if (!selectedUfs().length) setSelectedUfs([]);
    const ufs = selectedUfs();
    const params = new URLSearchParams({
      data_inicial: inputToYmd(els.dataInicial ? els.dataInicial.value : ""),
      data_final: inputToYmd(els.dataFinal ? els.dataFinal.value : ""),
      search: els.search ? els.search.value.trim() : "",
      status: els.status ? els.status.value : "active",
      municipality: els.municipality ? els.municipality.value.trim() : "",
      sort: (els.sort && els.sort.value) || "close_asc",
    });
    if (ufs.length === 1) {
      params.set("uf", ufs[0]);
    } else if (ufs.length > 1) {
      params.set("ufs", ufs.join(","));
      params.set("uf", ufs.join(","));
    } else if (stickyUf) {
      params.set("uf", stickyUf);
    }
    const minVal = els.minValue ? (els.minValue.value || "").trim() : "";
    syncCapitalToMaxInput();
    const maxVal = els.maxValue ? (els.maxValue.value || "").trim() : "";
    if (minVal) params.set("min_value", minVal);
    if (maxVal) params.set("max_value", maxVal);
    const modality = readModality();
    if (modality && modality !== "all") params.set("modality", modality);
    if (els.registroPreco && els.registroPreco.checked) {
      params.set("registro_preco", "1");
    }
    // Busca agnóstica: `q` = termo digitado; filtros nativos; live forçado.
    params.set("live", "1");

    try {
      const response = await fetch(`/api/bids?${params.toString()}`, { signal });
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      hasLoaded = true;
      lastItems = payload.items || [];
      const keepUfs = new Set(ufs);
      ensureUfSelect();
      if (els.uf && keepUfs.size) {
        setSelectedUfs([...keepUfs]);
      } else {
        syncUfTriggerLabel();
      }
      const focusUf = ufs.length === 1 ? ufs[0] : "";
      if (focusUf) {
        await ensureMunicipalityOptions(await loadMunicipalitiesForUf(focusUf));
      } else {
        ensureMunicipalitySelect(payload.available_municipalities || []);
      }
      if (params.get("municipality") && els.municipality) {
        els.municipality.value = params.get("municipality");
      }
      renderMetrics(payload);
      renderRows(lastItems);
      stopLiveLoading();
      const truncated = payload.truncated ? " · truncado" : "";
      const live =
        payload.live_fetch || payload.hydrated_from_live
          ? " · live PNCP"
          : payload.source
            ? ` · ${payload.source}`
            : "";
      const modalityHint =
        payload.live_modality_code != null
          ? ` · modalidade PNCP ${payload.live_modality_code}`
          : modality && modality !== "all"
            ? ` · ${MODALITY_LABELS[modality] || modality}`
            : "";
      const poolHint = formatPoolCounts(payload.kind_counts, payload.modality_counts);
      const poolSuffix = poolHint ? ` · ${poolHint}` : "";
      const emptyFilter = payload.filter_empty_reason
        ? ` · ${payload.filter_empty_reason}`
        : "";
      setSummary(
        `${payload.matched || lastItems.length} resultado(s)${live}${modalityHint}${truncated}${poolSuffix}${emptyFilter}`
      );
      if (!(lastItems && lastItems.length)) {
        const emptyMsg =
          payload.filter_empty_reason ||
          "Nenhum edital encontrado no PNCP para os filtros selecionados";
        if (els.body) {
          els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">${escapeHtml(
            emptyMsg
          )}</td></tr>`;
        }
        if (payload.filter_empty_reason || payload.live_fetch) {
          showRadarSoft(emptyMsg);
        }
        if (els.radarCards) {
          els.radarCards.innerHTML = `<div class="state-empty"><p class="state-title">Nada encontrado</p><p>${escapeHtml(emptyMsg)}</p></div>`;
        }
      } else if (payload.fallback_reason) {
        const soft =
          /timeout|indispon|sqlite|cache|PNCP/i.test(
            String(payload.fallback_reason)
          )
            ? payload.fallback_reason
            : `${payload.fallback_reason} · resultados do cache local (SQLite).`;
        showRadarSoft(soft);
      }
    } catch (err) {
      if (err && err.name === "AbortError") {
        stopLiveLoading();
        if (!timedOutByClient) return; // abort por nova busca — silencioso
        hasLoaded = false;
        // Timeout do cliente: tenta cache parcial já pintado; senão aviso claro.
        if (lastHighlights && lastHighlights.length) {
          renderRows(lastHighlights);
          setSummary(
            `${lastHighlights.length} resultado(s) do cache · API do PNCP indisponível ou lenta`
          );
          showRadarSoft(
            "API do PNCP indisponível no momento — exibindo dados salvos no cache."
          );
        } else {
          if (els.body) {
            els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">
              <div class="radar-empty-error">
                <p>API do PNCP indisponível no momento — nenhum resultado no cache.</p>
                <button type="button" class="row-cta primary gold-interactive" data-radar-retry>Tentar novamente</button>
              </div>
            </td></tr>`;
          }
          showRadarSoft(
            "API do PNCP indisponível no momento — exibindo dados salvos no cache."
          );
          setSummary("PNCP indisponível");
        }
        return;
      }
      hasLoaded = false;
      zeroMetrics();
      stopLiveLoading();
      if (els.body) {
        els.body.innerHTML = `<tr><td colspan="${TABLE_COLSPAN}" class="empty">
          <div class="radar-empty-error">
            <p>Falha na busca — PNCP pode ter estourado o tempo.</p>
            <button type="button" class="row-cta primary gold-interactive" data-radar-retry>Tentar novamente</button>
          </div>
        </td></tr>`;
      }
      const msg = err.message || String(err);
      const softTimeout = /timeout|timed out|504|503|indispon/i.test(msg);
      if (softTimeout) {
        showRadarSoft(
          "API do PNCP indisponível no momento — exibindo dados salvos no cache."
        );
      } else {
        showRadarHard(msg);
      }
      setSummary("Erro na busca");
    } finally {
      clearTimeout(clientTimeout);
      stopLiveLoading();
    }
  }

  function runChipSearch(query) {
    if (els.search) els.search.value = query || "";
    setActiveChip(query || null);
    loadBids();
  }

  function onFavClick(event, root) {
    const btn = event.target.closest("[data-fav]");
    if (!btn || !root.contains(btn)) return;
    const control = btn.getAttribute("data-fav") || "";
    if (!control) return;
    const on = toggleFavorite(control, foundItem(control));
    btn.classList.toggle("is-on", on);
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    if (btn.classList.contains("fav-btn")) {
      btn.textContent = on ? "★" : "☆";
    } else {
      const ico = btn.querySelector(".cta-ico");
      const label = btn.querySelector(".cta-label");
      if (ico) ico.textContent = on ? "★" : "☆";
      if (label) label.textContent = on ? "Favorita" : "Favoritar";
      else btn.textContent = on ? "Favorita" : "Favoritar";
      btn.title = on ? "Remover das Favoritas" : "Adicionar às Favoritas";
    }
    if (activeView === "favorites") renderFavorites();
    if (activeView === "home") loadHomeOverview();
    else if (activeView === "radar") renderRows(lastItems);
  }

  function onPipeAddClick(event, root) {
    const btn = event.target.closest("[data-pipe-add]");
    if (!btn || (root && !root.contains(btn))) return;
    if (btn.disabled) return;
    event.preventDefault();
    const control = btn.getAttribute("data-pipe-add") || "";
    if (!control) return;
    addToPipeline(control, foundItem(control));
    btn.classList.add("is-on");
    btn.disabled = true;
    const label = btn.querySelector(".cta-label");
    if (label) label.textContent = "No Pipeline";
    else btn.textContent = "No Pipeline";
    btn.title = "Já está no Pipeline";
    btn.disabled = true;
    if (activeView === "pipeline") renderPipeline();
    else if (activeView === "favorites") renderFavorites();
    else if (activeView === "radar") renderRows(lastItems);
    setSummary(`Enviado ao Pipeline · Oportunidades · ${control}`);
  }

  /* —— Events —— */
  if (els.sidebarToggle) {
    els.sidebarToggle.addEventListener("click", toggleSidebar);
  }
  applySidebarCollapsed(readSidebarCollapsed());

  if (els.heroSearch) {
    els.heroSearch.addEventListener("submit", (event) => {
      event.preventDefault();
      loadBids();
    });
  }
  if (els.reload) {
    els.reload.addEventListener("click", (event) => {
      event.preventDefault();
      loadBids();
    });
  }

  ["dataInicial", "dataFinal"].forEach((key) => {
    const node = els[key];
    if (!node) return;
    node.addEventListener("input", () => {
      node.value = maskBrDate(node.value);
    });
    node.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  });

  if (els.status) {
    els.status.addEventListener("change", () => {
      if (hasLoaded) loadBids();
    });
  }
  async function onUfSelectionChanged() {
    syncUfTriggerLabel();
    renderUfSuggest();
    if (els.municipality) els.municipality.value = "";
    hideMunicipalitySuggest();
    setMunicipalityStatus("", 0);
    const ufs = selectedUfs();
    // Prefer the sole selected UF; if multi includes MG, still load MG list
    // so autocomplete is not stuck on a previous UF's cities.
    const focusUf =
      ufs.length === 1 ? ufs[0] : ufs.includes("MG") ? "MG" : ufs[0] || "";
    if (focusUf) {
      // Bust in-memory cache for the focus UF so switching back to MG
      // always re-pulls the full list (853) instead of a stale partial.
      if (focusUf === "MG") {
        mgMunicipalities = null;
      } else if (ufCitiesCache[focusUf]) {
        delete ufCitiesCache[focusUf];
      }
      const names = await loadMunicipalitiesForUf(focusUf);
      lastMunicipalities = names;
      setMunicipalityStatus(focusUf, names.length);
      await ensureMunicipalityOptions(names);
      // Only open typeahead when focused — never dump the full UF list.
      if (els.municipality && document.activeElement === els.municipality) {
        const q = els.municipality.value || "";
        showMunicipalitySuggest(
          filterCityNames(names, q, MUNI_SUGGEST_LIMIT)
        );
      }
    } else {
      lastMunicipalities = [];
      setMunicipalityStatus("", 0);
      await ensureMunicipalityOptions([]);
    }
    if (hasLoaded) loadBids();
  }

  if (els.ufTrigger) {
    els.ufTrigger.addEventListener("click", (event) => {
      event.preventDefault();
      toggleUfSuggest();
    });
  }
  if (els.ufSuggest) {
    els.ufSuggest.addEventListener("click", (event) => {
      const clear = event.target.closest("[data-uf-clear]");
      if (clear) {
        setSelectedUfs([]);
        onUfSelectionChanged();
        return;
      }
      const btn = event.target.closest("button[data-uf]");
      if (!btn) return;
      const uf = (btn.getAttribute("data-uf") || "").toUpperCase();
      const current = new Set(selectedUfs());
      if (current.has(uf)) current.delete(uf);
      else current.add(uf);
      setSelectedUfs([...current]);
      onUfSelectionChanged();
    });
  }
  if (els.uf) {
    els.uf.addEventListener("change", () => {
      onUfSelectionChanged();
    });
  }
  if (els.interestChips) {
    els.interestChips.addEventListener("click", (event) => {
      const chip = event.target.closest(".interest-chip");
      if (!chip || !els.interestChips.contains(chip)) return;
      toggleInterest(chip.getAttribute("data-interest") || "");
    });
  }
  if (els.offerKindChips) {
    els.offerKindChips.addEventListener("click", (event) => {
      const chip = event.target.closest(".offer-kind-chip");
      if (!chip || !els.offerKindChips.contains(chip)) return;
      setOfferKind(chip.getAttribute("data-kind") || "all");
    });
  }
  if (els.modalityChips) {
    els.modalityChips.addEventListener("click", (event) => {
      const chip = event.target.closest(".modality-chip");
      if (!chip || !els.modalityChips.contains(chip)) return;
      setModality(chip.getAttribute("data-modality") || "all");
    });
  }
  if (els.capitalChips) {
    els.capitalChips.addEventListener("click", (event) => {
      const chip = event.target.closest(".capital-chip");
      if (!chip || !els.capitalChips.contains(chip)) return;
      setCapitalPreset(chip.getAttribute("data-capital") || "all");
    });
  }
  if (els.capitalCustomMax) {
    els.capitalCustomMax.addEventListener("change", () => {
      const typed = Number(els.capitalCustomMax.value);
      writeCapitalFilter({
        preset: "custom",
        max: Number.isFinite(typed) && typed > 0 ? typed : null,
      });
      syncCapitalChips();
      onStickyPrefsChanged();
    });
  }
  if (els.homeUf) {
    els.homeUf.addEventListener("change", async () => {
      writeHomeUf(els.homeUf.value || "");
      const uf = readHomeUf();
      // Sticky UF is the single geo source of truth — keep multi-UF in sync
      // for /api/bids without exposing a second picker.
      if (uf) setSelectedUfs([uf]);
      else setSelectedUfs([]);
      if (els.municipality) els.municipality.value = "";
      hideMunicipalitySuggest();
      if (uf) {
        if (uf === "MG") mgMunicipalities = null;
        else if (ufCitiesCache[uf]) delete ufCitiesCache[uf];
        const names = await loadMunicipalitiesForUf(uf);
        lastMunicipalities = names;
        setMunicipalityStatus(uf, names.length);
        await ensureMunicipalityOptions(names);
      } else {
        lastMunicipalities = [];
        setMunicipalityStatus("", 0);
        await ensureMunicipalityOptions([]);
      }
      onStickyPrefsChanged();
    });
  }
  if (els.radarRefreshFeed) {
    els.radarRefreshFeed.addEventListener("click", () => {
      hasLoaded = false;
      loadRadarFeed();
    });
  }
  if (els.moreFiltersBtn && els.moreFiltersPanel) {
    els.moreFiltersBtn.addEventListener("click", () => {
      const open = !els.moreFiltersPanel.open;
      els.moreFiltersPanel.open = open;
      els.moreFiltersBtn.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }
  if (els.maxValueVisible) {
    els.maxValueVisible.addEventListener("change", () => {
      syncCapitalToMaxInput();
    });
  }
  if (els.radarCards) {
    els.radarCards.addEventListener("click", (event) => {
      onFavClick(event, els.radarCards);
    });
  }
  if (els.municipality) {
    els.municipality.addEventListener("input", () => {
      refreshMunicipalitySuggest();
    });
    els.municipality.addEventListener("focus", () => {
      refreshMunicipalitySuggest();
    });
    els.municipality.addEventListener("keydown", (event) => {
      if (!els.municipalitySuggest || els.municipalitySuggest.hidden) return;
      const buttons = [
        ...els.municipalitySuggest.querySelectorAll("button[data-muni]"),
      ];
      if (!buttons.length) return;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        muniSuggestIndex = Math.min(muniSuggestIndex + 1, buttons.length - 1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        muniSuggestIndex = Math.max(muniSuggestIndex - 1, 0);
      } else if (event.key === "Enter" && muniSuggestIndex >= 0) {
        event.preventDefault();
        buttons[muniSuggestIndex].click();
        return;
      } else if (event.key === "Escape") {
        hideMunicipalitySuggest();
        return;
      } else {
        return;
      }
      buttons.forEach((btn, idx) => {
        btn.classList.toggle("is-active", idx === muniSuggestIndex);
      });
    });
    els.municipality.addEventListener("change", () => {
      hideMunicipalitySuggest();
      if (hasLoaded) loadBids();
    });
  }
  if (els.municipalitySuggest) {
    els.municipalitySuggest.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-muni]");
      if (!btn) return;
      const name = btn.getAttribute("data-muni") || "";
      if (els.municipality) els.municipality.value = name;
      hideMunicipalitySuggest();
      if (hasLoaded) loadBids();
    });
  }
  document.addEventListener("click", (event) => {
    const muniCombo = document.getElementById("muni-combo");
    if (muniCombo && !muniCombo.contains(event.target)) {
      hideMunicipalitySuggest();
    }
    const ufCombo = document.getElementById("uf-combo");
    if (ufCombo && !ufCombo.contains(event.target)) {
      hideUfSuggest();
    }
  });
  if (els.minValue) {
    els.minValue.addEventListener("change", () => {
      // Mínimo mora no bloco Capital — afeta feed sticky e busca.
      onStickyPrefsChanged();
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
    btn.addEventListener("click", () => setView(btn.dataset.view || "home"));
  });

  document.querySelectorAll("[data-goto]").forEach((btn) => {
    btn.addEventListener("click", () => setView(btn.getAttribute("data-goto") || "home"));
  });

  if (els.homeRefresh) {
    els.homeRefresh.addEventListener("click", () => loadHomeOverview());
  }

  if (els.clearFavorites) {
    els.clearFavorites.addEventListener("click", async () => {
      favCache = new Set();
      favMetaCache = {};
      try {
        await fetch("/api/favorites/all", { method: "DELETE" });
      } catch {
        /* ignore */
      }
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

  function onPropostaClick(event, root) {
    const btn = event.target.closest("[data-pipe-proposta]");
    if (!btn || !root.contains(btn)) return;
    markPropostaEnviada(btn.getAttribute("data-pipe-proposta") || "");
  }

  if (els.body) {
    els.body.addEventListener("click", (event) => {
      if (event.target.closest("[data-radar-retry]")) {
        loadBids();
        return;
      }
      onFavClick(event, els.body);
    });
  }
  if (els.favoritesBody) {
    els.favoritesBody.addEventListener("click", (event) => {
      onFavClick(event, els.favoritesBody);
      onPipeAddClick(event, els.favoritesBody);
    });
  }
  if (els.homeHighlights) {
    els.homeHighlights.addEventListener("click", (event) => {
      onFavClick(event, els.homeHighlights);
    });
  }
  if (els.radarError) {
    els.radarError.addEventListener("click", (event) => {
      if (event.target.closest("[data-radar-retry]")) loadBids();
    });
  }

  if (els.alertForm) {
    els.alertForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const rules = {
        enabled: !!(els.alertEnabled && els.alertEnabled.checked),
        margin_threshold_pct: Number(els.alertMargin && els.alertMargin.value) || 20,
        keywords: (els.alertKeywords && els.alertKeywords.value.trim()) || "",
        ufs: (els.alertUfs && els.alertUfs.value.trim()) || "",
      };
      writeAlertRules(rules);
      if (els.alertSaveStatus) {
        els.alertSaveStatus.textContent =
          "Preferências salvas neste navegador (localStorage).";
      }
    });
  }
  if (els.alertReset) {
    els.alertReset.addEventListener("click", () => {
      writeAlertRules({ ...DEFAULT_ALERT_RULES });
      fillAlertForm(DEFAULT_ALERT_RULES);
      if (els.alertSaveStatus) {
        els.alertSaveStatus.textContent = "Padrão restaurado (margem 20%).";
      }
    });
  }

  const kanbanBoard = document.getElementById("kanban-board");
  if (kanbanBoard) {
    kanbanBoard.addEventListener("click", (event) => {
      const proposta = event.target.closest("[data-pipe-proposta]");
      if (proposta) {
        markPropostaEnviada(proposta.getAttribute("data-pipe-proposta") || "");
        return;
      }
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

    kanbanBoard.addEventListener("change", (event) => {
      const select = event.target.closest("[data-pipe-stage]");
      if (!select || !kanbanBoard.contains(select)) return;
      setPipelineStage(
        select.getAttribute("data-pipe-stage") || "",
        select.value || "oportunidades"
      );
    });

    kanbanBoard.addEventListener("dragstart", (event) => {
      if (event.target.closest("select, button, a, label")) {
        event.preventDefault();
        return;
      }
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

  // Boot: migrate localStorage → SQLite once, then Dashboard home.
  if (els.dataInicial) els.dataInicial.value = "";
  if (els.dataFinal) els.dataFinal.value = "";
  ensureUfSelect();
  syncHomeUfSelect();
  ensureMunicipalityOptions([]);
  async function loadCompanyProfile() {
    const box = document.getElementById("profile-cnaes");
    if (!box) return;
    try {
      const response = await fetch("/api/profile");
      const payload = await response.json();
      const profile = payload.profile || {};
      const set = (id, value) => {
        const el = document.getElementById(id);
        if (el && "value" in el) el.value = value == null ? "" : String(value);
      };
      set("profile-name", profile.display_name || "");
      set("profile-cnpj", profile.cnpj || "");
      set("profile-address", profile.address || "");
      set("profile-neighborhood", profile.neighborhood || "");
      set("profile-cep", profile.cep || "");
      set("profile-email", profile.email || "");
      set("profile-phone", profile.phone || "");
      set("profile-responsible", profile.responsible || "");
      set("profile-offer-margin", profile.offer_margin_pct || "20");
      set("profile-city", profile.city || "");
      set("profile-uf", profile.uf || "");
      set("profile-radius", profile.radius_km || 150);
      set("profile-ufs", (profile.ufs || []).join(", "));
      set("profile-tax", profile.tax_percent || "0");
      set("profile-das", profile.das_monthly || "0");
      set("profile-regime", profile.tax_regime || "mei");
      set("profile-keywords", (profile.alerts && profile.alerts.keywords) || "");
      set("profile-margin", (profile.alerts && profile.alerts.margin_threshold_pct) || "20");
      const enabled = document.getElementById("profile-alerts");
      if (enabled) enabled.checked = !profile.alerts || profile.alerts.enabled !== false;
      const selected = new Set(profile.cnaes || []);
      box.innerHTML = (profile.catalog || [])
        .map((row) => {
          const on = selected.has(row.code);
          return `<label class="cnae-option"><input type="checkbox" value="${escapeHtml(row.code)}" ${
            on ? "checked" : ""
          }><span><strong>${escapeHtml(row.code)}</strong> ${escapeHtml(row.label || "")}</span></label>`;
        })
        .join("");
    } catch (err) {
      const status = document.getElementById("profile-status");
      if (status) {
        status.hidden = false;
        status.textContent = err.message || String(err);
      }
    }
  }

  async function saveCompanyProfile(event) {
    event.preventDefault();
    const cnaes = [...document.querySelectorAll("#profile-cnaes input:checked")].map(
      (el) => el.value
    );
    const body = {
      display_name: document.getElementById("profile-name").value,
      cnpj: document.getElementById("profile-cnpj").value,
      address: document.getElementById("profile-address").value,
      neighborhood: document.getElementById("profile-neighborhood").value,
      cep: document.getElementById("profile-cep").value,
      email: document.getElementById("profile-email").value,
      phone: document.getElementById("profile-phone").value,
      responsible: document.getElementById("profile-responsible").value,
      offer_margin_pct: document.getElementById("profile-offer-margin").value,
      city: document.getElementById("profile-city").value,
      uf: document.getElementById("profile-uf").value,
      radius_km: Number(document.getElementById("profile-radius").value || 150),
      ufs: document
        .getElementById("profile-ufs")
        .value.split(",")
        .map((part) => part.trim().toUpperCase())
        .filter(Boolean),
      tax_regime: document.getElementById("profile-regime").value,
      tax_percent: document.getElementById("profile-tax").value,
      das_monthly: document.getElementById("profile-das").value,
      cnaes,
      primary_cnae: cnaes[0] || "",
      alerts: {
        enabled: document.getElementById("profile-alerts").checked,
        keywords: document.getElementById("profile-keywords").value,
        margin_threshold_pct: document.getElementById("profile-margin").value,
        ufs: document
          .getElementById("profile-ufs")
          .value.split(",")
          .map((part) => part.trim().toUpperCase())
          .filter(Boolean),
      },
    };
    const status = document.getElementById("profile-status");
    const response = await fetch("/api/profile", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (status) {
      status.hidden = false;
      status.textContent = response.ok
        ? "Perfil salvo. Busca e scanner passam a usar estes CNAEs."
        : payload.error || "Falha ao salvar o perfil.";
    }
  }

  async function processCopilotEdital(rawInput) {
    const statusEl = document.getElementById("copilot-status");
    const errorEl = document.getElementById("copilot-error");
    const submitBtn = document.getElementById("copilot-submit");
    if (errorEl) {
      errorEl.hidden = true;
      errorEl.textContent = "";
    }
    if (statusEl) statusEl.textContent = "Consultando o PNCP e montando o dossiê…";
    if (submitBtn) submitBtn.disabled = true;
    try {
      const response = await fetch("/api/analise/process", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input: rawInput, run_grok: true }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || payload.ok === false) {
        throw new Error(payload.error || `Falha ao processar edital (HTTP ${response.status}).`);
      }
      const control = payload.control_number || "";
      if (statusEl) statusEl.textContent = "Dossiê pronto. Abrindo o edital…";
      window.location.assign(`/bidding/${encodeURIComponent(control)}`);
    } catch (err) {
      if (errorEl) {
        errorEl.hidden = false;
        errorEl.textContent = err.message || String(err);
      }
      if (statusEl) statusEl.textContent = "";
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  }

  const supplierForm = document.getElementById("supplier-form");
  if (supplierForm) {
    supplierForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      await fetch("/api/suppliers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: document.getElementById("supplier-name").value,
          cnpj: document.getElementById("supplier-cnpj").value,
          contact: document.getElementById("supplier-contact").value,
          link: document.getElementById("supplier-link").value,
          notes: document.getElementById("supplier-notes").value,
        }),
      });
      supplierForm.reset();
      loadSuppliersAdmin().catch(() => {});
    });
  }
  const deadlineAlertBtn = document.getElementById("deadline-alert-btn");
  if (deadlineAlertBtn) {
    deadlineAlertBtn.addEventListener("click", async () => {
      const response = await fetch("/api/deadlines/alert", { method: "POST" });
      const payload = await response.json().catch(() => ({}));
      const status = document.getElementById("deadline-alert-status");
      if (status) {
        status.hidden = false;
        status.textContent = payload.error || payload.message || (payload.notified ? "Alerta enviado." : "Sem envio.");
      }
    });
  }
  const profileForm = document.getElementById("profile-form");
  if (profileForm) profileForm.addEventListener("submit", saveCompanyProfile);
  const copilotForm = document.getElementById("copilot-form");
  if (copilotForm) {
    copilotForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const input = document.getElementById("copilot-input");
      processCopilotEdital(input ? input.value : "");
    });
  }

  function viewFromHash() {
    const path = (location.pathname || "/").replace(/\/+$/, "") || "/";
    if (path === "/analise" || path === "/copiloto") return "analise";
    const hash = (window.location.hash || "").replace(/^#/, "").toLowerCase();
    const allowed = ["home", "analise", "radar", "favorites", "pipeline", "settings"];
    return allowed.includes(hash) ? hash : "home";
  }

  window.addEventListener("hashchange", () => {
    const next = viewFromHash();
    if (next !== activeView) setView(next);
  });

  bootstrapServerState().finally(() => {
    const initial = viewFromHash();
    if (initial === "home") setView("home");
    else setView(initial);
  });
})();
