(() => {
  const PIPELINE_KEY = "apex.dashboard.pipeline";
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";
  const MARGINS_KEY = "apex.dashboard.margins";
  const MANUAL_ANCHORS_KEY = "apex.dashboard.manual_anchors";
  const SIGILOSO_LABEL = "Sigiloso (Lei 14.133)";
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
    windowNote: document.getElementById("detail-window-note"),
    countdown: document.getElementById("detail-countdown"),
    secondary: document.getElementById("detail-secondary"),
    auditBtn: document.getElementById("audit-btn"),
    dispatchBtn: document.getElementById("dispatch-btn"),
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
    arbCoverage: document.getElementById("arb-coverage"),
    arbCostHint: document.getElementById("arb-cost-hint"),
    arbItemsSub: document.getElementById("arb-items-sub"),
    arbBreakdown: document.getElementById("arb-breakdown"),
    arbLines: document.getElementById("arb-lines"),
    arbSources: document.getElementById("arb-sources"),
    arbSourcesWrap: document.getElementById("arb-sources-wrap"),
    arbSecretBox: document.getElementById("arb-secret-box"),
    manualAnchorInput: document.getElementById("manual-anchor-input"),
    manualAnchorSave: document.getElementById("manual-anchor-save"),
    manualAnchorStatus: document.getElementById("manual-anchor-status"),
    objectTeaser: document.getElementById("detail-object-teaser"),
    backLink: document.getElementById("back-link"),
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
    if (typeof value === "string" && /sigilos/i.test(value)) return SIGILOSO_LABEL;
    const num = Number(value);
    if (Number.isNaN(num)) return value;
    return num.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  }

  function isBudgetSecret(item) {
    if (!item) return false;
    if (item.budget_secret === true) return true;
    if (item.arbitration && item.arbitration.budget_secret === true) return true;
    const raw = item.estimated_value;
    if (typeof raw === "string" && /sigilos/i.test(raw)) return true;
    const num = Number(raw);
    return Number.isFinite(num) && num === 0;
  }

  function readManualAnchors() {
    try {
      const raw = JSON.parse(localStorage.getItem(MANUAL_ANCHORS_KEY) || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch {
      return {};
    }
  }

  function writeManualAnchor(control, value) {
    if (!control) return;
    const map = readManualAnchors();
    if (value == null || value === "" || Number(value) <= 0) {
      delete map[control];
    } else {
      map[control] = Number(value);
    }
    try {
      localStorage.setItem(MANUAL_ANCHORS_KEY, JSON.stringify(map));
    } catch {
      /* ignore */
    }
  }

  function getManualAnchor(control) {
    const n = Number(readManualAnchors()[control]);
    return Number.isFinite(n) && n > 0 ? n : null;
  }

  function parseMoneyInput(raw) {
    const text = String(raw || "")
      .trim()
      .replace(/\s/g, "")
      .replace(/R\$\s?/i, "");
    if (!text) return null;
    const normalized = text.includes(",")
      ? text.replace(/\./g, "").replace(",", ".")
      : text;
    const n = Number(normalized);
    return Number.isFinite(n) && n > 0 ? n : null;
  }

  function estimatedValueDisplay(item) {
    if (isBudgetSecret(item)) {
      const anchor = getManualAnchor(item.control_number);
      if (anchor != null) {
        return `${money(anchor)} · âncora manual`;
      }
      return SIGILOSO_LABEL;
    }
    return money(item.estimated_value);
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
      els.favoriteBtn.textContent = starred ? "Favorita ★" : "Favoritar";
      els.favoriteBtn.classList.toggle("is-on", starred);
    }
    if (els.pipelineAddBtn) {
      // Pipeline only after favorited (or already in pipeline).
      const show = starred || inPipe;
      els.pipelineAddBtn.hidden = !show;
      els.pipelineAddBtn.disabled = inPipe;
      els.pipelineAddBtn.textContent = inPipe
        ? "Já no Pipeline"
        : "Enviar ao Pipeline";
      els.pipelineAddBtn.classList.toggle("is-on", inPipe);
    }
  }

  function organLineTotal(item) {
    const raw =
      item.organ_line_total != null
        ? item.organ_line_total
        : item.estimated_line_value;
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
  }

  function sumOrganTotals(lines) {
    let sum = 0;
    let has = false;
    lines.forEach((item) => {
      const n = organLineTotal(item);
      if (n != null) {
        sum += n;
        has = true;
      }
    });
    return has ? sum : null;
  }

  function cleanMarketQuery(raw) {
    let text = String(raw || "").replace(/\s+/g, " ").trim();
    if (!text) return "";
    text = text
      .replace(/\[licitanet\]/gi, " ")
      .replace(/\b(credenciamento|registro de pre[cç]os?|preg[aã]o eletr[oô]nico)\b/gi, " ")
      .replace(/\b(contrata[cç][aã]o de empresa(s)? especializada(s)?( na| no| em)?)\b/gi, " ")
      .replace(/\b(aquisi[cç][aã]o de|fornecimento de|compra de)\b/gi, " ")
      .replace(/[|;]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    // Prefer head before long CATMAT noise / parentheses dump.
    const head = text.split(/\s[-–:]\s/)[0].trim() || text;
    return head.length > 72 ? `${head.slice(0, 69)}…` : head;
  }

  function rebuildMarketSearchUrl(store, query) {
    const q = cleanMarketQuery(query);
    if (!q) return "";
    const enc = encodeURIComponent(q);
    const name = String(store || "").toLowerCase();
    if (name.includes("kabum")) return `https://www.kabum.com.br/busca/${enc}`;
    if (name.includes("amazon")) return `https://www.amazon.com.br/s?k=${enc}`;
    if (name.includes("mercado")) {
      return `https://lista.mercadolivre.com.br/${enc.replace(/%20/g, "-")}`;
    }
    return "";
  }

  function renderItemAccordion(lines, { showMarketKpis = true } = {}) {
    if (!els.arbLines) return;
    if (!lines.length) {
      els.arbLines.innerHTML =
        '<p class="empty muted">Nenhum item oficial isolado neste edital.</p>';
      return;
    }
    els.arbLines.innerHTML = lines
      .map((item, idx) => {
        const name = itemDisplayName(item);
        const short = truncate(name, 110);
        const qty = item.quantity != null ? item.quantity : "—";
        const lineSecret = Boolean(item.budget_secret);
        const organUnit = lineSecret
          ? SIGILOSO_LABEL
          : money(
              item.organ_unit_estimate != null
                ? item.organ_unit_estimate
                : item.estimated_unit_value
            );
        const organTotal = lineSecret
          ? SIGILOSO_LABEL
          : money(
              item.organ_line_total != null
                ? item.organ_line_total
                : item.estimated_line_value
            );
        const hasMarket = item.unit_cost != null || item.line_total != null;
        const mPct =
          item.margin_pct != null ? pct(item.margin_pct) : null;
        const open = idx === 0 ? " open" : "";
        const pricedClass = hasMarket ? "" : " is-unpriced";
        const marketBlock =
          showMarketKpis && hasMarket
            ? `<div><dt>Unit. mercado</dt><dd>${escapeHtml(money(item.unit_cost))}</dd></div>
              <div><dt>Total mercado</dt><dd>${escapeHtml(money(item.line_total))}</dd></div>
              <div><dt>Margem</dt><dd>${escapeHtml(mPct || "—")}</dd></div>`
            : "";
        return `<details class="arb-item${pricedClass}" role="listitem"${open}>
          <summary>
            <span class="arb-item-title" title="${escapeHtml(name)}">${escapeHtml(short)}</span>
            <span class="arb-item-meta">${escapeHtml(String(qty))} un.${
              hasMarket && mPct ? ` · margem ${escapeHtml(mPct)}` : ""
            }</span>
          </summary>
          <div class="arb-item-body">
            <p class="arb-item-full">${escapeHtml(name)}</p>
            <dl class="arb-item-kpis">
              <div><dt>Qtd</dt><dd>${escapeHtml(String(qty))}</dd></div>
              <div><dt>Unit. órgão</dt><dd>${
                lineSecret
                  ? `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>`
                  : escapeHtml(organUnit)
              }</dd></div>
              <div><dt>Total órgão</dt><dd>${
                lineSecret
                  ? `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>`
                  : escapeHtml(organTotal)
              }</dd></div>
              ${marketBlock}
            </dl>
          </div>
        </details>`;
      })
      .join("");
  }

  function renderArbitration(panel) {
    arbitration = panel || null;
    const data = panel || {};
    const lines = Array.isArray(data.line_items) ? data.line_items : [];
    const sources = Array.isArray(data.market_sources) ? data.market_sources : [];
    const pricedCount = lines.filter(
      (item) => item.unit_cost != null || item.line_total != null
    ).length;
    const organSum = sumOrganTotals(lines);
    const hasCost = data.estimated_acquisition_cost != null && data.estimated_acquisition_cost !== "";

    const secret =
      Boolean(data.budget_secret) ||
      (notice && isBudgetSecret(notice));
    const manual = notice ? getManualAnchor(notice.control_number) : null;
    const displayMax =
      manual != null
        ? manual
        : secret
          ? null
          : data.max_bid_value;
    if (els.arbMaxBid) {
      if (secret && manual == null) {
        els.arbMaxBid.innerHTML = `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>`;
      } else {
        els.arbMaxBid.textContent = money(displayMax);
      }
    }
    if (els.arbAnchor) {
      if (secret && manual == null) {
        els.arbAnchor.textContent =
          "Âncora: teto oculto — informe valor manual abaixo";
      } else if (manual != null) {
        els.arbAnchor.textContent = `Âncora manual aplicada: ${money(manual)}`;
      } else if (displayMax != null) {
        els.arbAnchor.textContent = `Âncora: valor estimado do edital ${money(displayMax)}`;
      }
    }
    if (els.arbSecretBox) {
      els.arbSecretBox.hidden = !secret;
      if (secret && els.manualAnchorInput && manual != null) {
        els.manualAnchorInput.value = String(manual).replace(".", ",");
      }
    }

    if (els.arbCost) {
      els.arbCost.classList.toggle("is-empty", !hasCost);
      if (hasCost) {
        els.arbCost.textContent = money(data.estimated_acquisition_cost);
      } else if (lines.length) {
        els.arbCost.textContent = "Sem cotação";
      } else {
        els.arbCost.textContent = "—";
      }
    }
    if (els.arbCostHint) {
      if (!hasCost && organSum != null && organSum > 0) {
        els.arbCostHint.hidden = false;
        els.arbCostHint.textContent = `Soma órgão: ${money(organSum)}`;
      } else if (!hasCost && lines.length) {
        els.arbCostHint.hidden = false;
        els.arbCostHint.textContent = "Catálogo sem match — use as buscas abaixo ou Auditar";
      } else {
        els.arbCostHint.hidden = true;
        els.arbCostHint.textContent = "";
      }
    }

    const noMarketMargin = !hasCost && data.estimated_gross_margin_pct == null;
    els.arbMargin.textContent = noMarketMargin
      ? "—"
      : pct(data.estimated_gross_margin_pct);
    if (notice && notice.control_number && data.estimated_gross_margin_pct != null) {
      storeMargin(notice.control_number, data.estimated_gross_margin_pct);
    }

    let code = data.viability || "risco";
    let label = data.viability_label || "Risco";
    if (noMarketMargin && lines.length) {
      code = "sem-cotacao";
      label = "Sem cotação";
    } else if (!lines.length && data.estimated_gross_margin_pct == null) {
      code = "sem-cotacao";
      label = "Sem itens";
    }
    els.arbViability.textContent = label;
    els.arbViability.className = `viability-pill ${escapeHtml(code)}`;

    if (els.arbCoverage) {
      if (lines.length) {
        els.arbCoverage.hidden = false;
        els.arbCoverage.textContent = `${pricedCount} de ${lines.length} item(ns) com cotação de mercado`;
      } else {
        els.arbCoverage.hidden = false;
        els.arbCoverage.textContent =
          "Nenhum item isolado — margem indisponível até haver linhas PNCP ou parse do objeto.";
      }
    }
    if (els.arbItemsSub) {
      els.arbItemsSub.textContent = lines.length
        ? pricedCount
          ? `Comparativo órgão × mercado · ${pricedCount}/${lines.length} cotados`
          : "Itens do órgão listados — ainda sem preço de mercado no catálogo"
        : "Aguardando itens oficiais ou parse do objeto";
    }

    const noteBits = [];
    if (data.note) noteBits.push(data.note);
    els.arbNote.textContent = noteBits.join(" ");

    const hasBreakdown = lines.length > 0 || sources.length > 0;
    if (els.arbBreakdown) {
      els.arbBreakdown.hidden = !hasBreakdown;
    }

    const allUnpriced = lines.length > 0 && pricedCount === 0 && !hasCost;
    let emptyCta = "";
    if (allUnpriced) {
      emptyCta = `<div class="arb-empty-quote" role="status">
        <p class="arb-empty-title">Sem cotação de mercado</p>
        <p class="muted">Nenhum item tem preço de catálogo vinculado. Rode a auditoria de custo ou use as buscas abaixo.</p>
        <button type="button" class="row-cta primary gold-interactive" id="arb-audit-cta">
          Executar Auditoria de Custo
        </button>
      </div>`;
    }

    renderItemAccordion(lines, { showMarketKpis: !allUnpriced });
    if (els.arbLines && emptyCta) {
      els.arbLines.insertAdjacentHTML("afterbegin", emptyCta);
      const cta = document.getElementById("arb-audit-cta");
      if (cta && els.auditBtn) {
        cta.addEventListener("click", () => els.auditBtn.click());
      }
    }

    if (els.arbSources) {
      els.arbSources.innerHTML = sources.length
        ? sources
            .map((src) => {
              const store = src.store_name || "Fonte";
              const rawQ = src.query_string || src.product_key || "";
              const q = cleanMarketQuery(rawQ);
              const rebuilt = rebuildMarketSearchUrl(store, q);
              const href = rebuilt || src.url || "#";
              const priced =
                src.unit_price_estimate != null &&
                Number(src.unit_price_estimate) > 0;
              const price = money(src.unit_price_estimate);
              return `<li>
            <a class="market-search-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(store)}</a>
            <span class="src-meta">${escapeHtml(q || "busca")}${
              priced ? ` · est. ${escapeHtml(price)}` : ""
            }</span>
          </li>`;
            })
            .join("")
        : '<li class="muted">Nenhum link de busca gerado para este objeto.</li>';
    }
    if (els.arbSourcesWrap) {
      els.arbSourcesWrap.open = !hasCost && (sources.length > 0 || allUnpriced);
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
    // Logistics HQ (Muriaé) bias removed from detail — radius around user city
    // belongs on Radar prefs later, not as a hard-coded footnote here.
    if (els.logistics) {
      els.logistics.textContent = "";
      els.logistics.hidden = true;
    }
    if (els.modality) {
      els.modality.textContent = item.modality_name || "—";
    }
    if (isBudgetSecret(item) && getManualAnchor(item.control_number) == null) {
      els.value.innerHTML = `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>`;
    } else {
      els.value.textContent = estimatedValueDisplay(item);
    }
    if (els.arbSecretBox) {
      els.arbSecretBox.hidden = !isBudgetSecret(item);
      const saved = getManualAnchor(item.control_number);
      if (els.manualAnchorInput && saved != null) {
        els.manualAnchorInput.value = String(saved).replace(".", ",");
      }
    }

    if (els.windowNote) {
      const openAt = item.proposal_open_at ? new Date(item.proposal_open_at) : null;
      const closeAt = item.proposal_close_at
        ? new Date(item.proposal_close_at)
        : null;
      const openOk = openAt && !Number.isNaN(openAt.getTime());
      const closeOk = closeAt && !Number.isNaN(closeAt.getTime());
      if (openOk && closeOk) {
        const sameClock =
          openAt.getDate() === closeAt.getDate() &&
          openAt.getMonth() === closeAt.getMonth() &&
          openAt.getHours() === closeAt.getHours() &&
          openAt.getMinutes() === closeAt.getMinutes();
        const yearSpan = closeAt.getFullYear() - openAt.getFullYear();
        if (sameClock && yearSpan >= 1) {
          els.windowNote.hidden = false;
          els.windowNote.textContent = `Janela típica de credenciamento: abertura ${formatDt(
            item.proposal_open_at
          )} → encerramento ${formatDt(
            item.proposal_close_at
          )} (mesmo dia/hora, anos diferentes no PNCP).`;
        } else if (openAt.getTime() === closeAt.getTime()) {
          els.windowNote.hidden = false;
          els.windowNote.textContent =
            "Abertura e encerramento vieram iguais no PNCP — confira no portal oficial.";
        } else {
          els.windowNote.hidden = true;
          els.windowNote.textContent = "";
        }
      } else {
        els.windowNote.hidden = true;
        els.windowNote.textContent = "";
      }
    }

    const summary = (item.executive_summary || "").trim();
    const fullObject = (item.object_text || "").trim();
    const complement = (item.complementary_info || "").trim();
    // Avoid repeating the hero title/summary as "objeto completo".
    const objectIsDuplicate =
      !fullObject ||
      fullObject === summary ||
      (summary && fullObject.startsWith(summary) && fullObject.length < summary.length + 8);
    if (els.object) {
      els.object.textContent = objectIsDuplicate && !complement ? "—" : fullObject || "—";
    }
    if (els.complement) {
      if (complement) {
        els.complement.hidden = false;
        els.complement.textContent = complement;
      } else {
        els.complement.hidden = true;
        els.complement.textContent = "";
      }
    }
    if (els.secondary) {
      const hasExtra =
        (fullObject && !objectIsDuplicate) || Boolean(complement);
      els.secondary.hidden = !hasExtra;
      if (hasExtra && !els.secondary.open) {
        // Keep collapsed by default — hero already carries the headline.
        els.secondary.open = false;
      }
    }
    if (els.objectTeaser) {
      els.objectTeaser.hidden = true;
      els.objectTeaser.textContent = "";
    }
    if (item.source_url) {
      els.pncpLink.hidden = false;
      els.pncpLink.href = item.source_url;
    } else {
      els.pncpLink.hidden = true;
    }
    if (els.backLink) {
      els.backLink.href = "/#radar";
      els.backLink.textContent = "← Voltar ao Radar";
    }
    renderArbitration(item.arbitration || null);
    syncActionButtons();
  }

  function renderAudit(payload) {
    els.auditPanel.hidden = false;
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

  function setDispatchStatus(message, kind) {
    els.dispatchStatus.hidden = !message;
    els.dispatchStatus.textContent = message || "";
    els.dispatchStatus.className = `dispatch-status${kind ? ` ${kind}` : ""}`;
  }

  function applyManualAnchor() {
    if (!notice) return;
    const parsed = parseMoneyInput(
      els.manualAnchorInput ? els.manualAnchorInput.value : ""
    );
    if (parsed == null) {
      if (els.manualAnchorStatus) {
        els.manualAnchorStatus.hidden = false;
        els.manualAnchorStatus.textContent =
          "Informe um valor válido maior que zero (ex.: 150000,00).";
      }
      return;
    }
    writeManualAnchor(notice.control_number, parsed);
    if (els.manualAnchorStatus) {
      els.manualAnchorStatus.hidden = false;
      els.manualAnchorStatus.textContent = `Âncora ${money(
        parsed
      )} salva neste navegador. Recalculando painel…`;
    }
    if (els.value) {
      els.value.textContent = estimatedValueDisplay(notice);
    }
    if (arbitration) {
      renderArbitration({
        ...arbitration,
        budget_secret: true,
        max_bid_value: parsed,
      });
    } else {
      renderArbitration({
        budget_secret: true,
        max_bid_value: parsed,
        line_items: [],
        market_sources: [],
        viability: "risco",
        viability_label: "Âncora manual",
        note: "Âncora manual aplicada — rode Auditar Edital & Margem para recalcular.",
      });
    }
  }

  async function runAudit() {
    if (!notice) return;
    els.auditPanel.hidden = false;
    els.auditBody.innerHTML = '<p class="empty">Consultando Grok…</p>';
    try {
      const manual = getManualAnchor(notice.control_number);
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
          budget_secret: Boolean(notice.budget_secret) || isBudgetSecret(notice),
          manual_anchor_value: manual,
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
      els.summary.textContent = "Edital não encontrado";
      return;
    }
    if (els.summary && els.summary.textContent === "Carregando edital…") {
      els.summary.textContent = `Carregando ${control}…`;
    }
    if (els.arbNote) {
      els.arbNote.textContent =
        "Buscando itens PNCP e cotação de mercado — isso pode levar alguns segundos.";
    }
    try {
      const response = await fetch(`/api/bids/${encodeURIComponent(control)}`);
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      renderDetail(payload);
      if (els.error) {
        els.error.hidden = true;
        els.error.textContent = "";
      }
    } catch (err) {
      els.summary.textContent = "Edital não encontrado";
      els.error.hidden = false;
      els.error.textContent = err.message || String(err);
      if (els.arbNote) {
        els.arbNote.textContent =
          "Falha ao carregar o painel de arbitragem. Tente recarregar a página.";
      }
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

  els.auditBtn.addEventListener("click", runAudit);
  els.dispatchBtn.addEventListener("click", runDispatch);
  if (els.favoriteBtn) {
    els.favoriteBtn.addEventListener("click", runFavoriteToggle);
  }
  if (els.pipelineAddBtn) {
    els.pipelineAddBtn.addEventListener("click", runPipelineAdd);
  }
  if (els.manualAnchorSave) {
    els.manualAnchorSave.addEventListener("click", applyManualAnchor);
  }
  if (els.manualAnchorInput) {
    els.manualAnchorInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        applyManualAnchor();
      }
    });
  }
  // Load the edital immediately — don't block on favorites/pipeline hydrate.
  loadDetail();
  refreshPipelineCache().catch(() => {});
  refreshFavoritesCache()
    .catch(() => {})
    .finally(() => {
      if (notice) syncActionButtons();
    });
})();
