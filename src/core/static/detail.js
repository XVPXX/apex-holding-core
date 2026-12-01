(() => {
  const PIPELINE_KEY = "apex.dashboard.pipeline";
  const FAVORITES_KEY = "apex.dashboard.favorites";
  const FAVORITES_META_KEY = "apex.dashboard.favorites.meta";
  const MARGINS_KEY = "apex.dashboard.margins";
  const DETAIL_CACHE_KEY = "apex.dashboard.detail_cache.v2";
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
    arbConcessionBox: document.getElementById("arb-concession-box"),
    arbConcessionTitle: document.getElementById("arb-concession-title"),
    arbCostMetric: document.getElementById("arb-cost-metric"),
    arbMaxBidLabel: document.getElementById("arb-max-bid-label"),
    arbMarginLabel: document.getElementById("arb-margin-label"),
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

  function estimatedValueDisplay(item) {
    if (isBudgetSecret(item)) return SIGILOSO_LABEL;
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
    const text = String(value).trim();
    const match = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
    if (!match) return text;
    const date = `${match[3]}/${match[2]}/${match[1]}`;
    return match[4] ? `${date} ${match[4]}:${match[5]}` : date;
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
    if (els.favoriteBtn) {
      els.favoriteBtn.textContent = starred ? "Favorita ★" : "Favoritar";
      els.favoriteBtn.classList.toggle("is-on", starred);
    }
    // Fluxo padrão: Radar → Favoritar → Pipeline (sem botões extras no detalhe).
    if (els.pipelineAddBtn) {
      els.pipelineAddBtn.hidden = true;
    }
    if (els.dispatchBtn) {
      els.dispatchBtn.hidden = true;
    }
  }

  function readDetailCache(control) {
    if (!control) return null;
    try {
      const raw = JSON.parse(sessionStorage.getItem(DETAIL_CACHE_KEY) || "{}");
      const hit = raw && raw[control];
      return hit && typeof hit === "object" ? hit : null;
    } catch {
      return null;
    }
  }

  function writeDetailCache(control, payload) {
    if (!control || !payload) return;
    try {
      const raw = JSON.parse(sessionStorage.getItem(DETAIL_CACHE_KEY) || "{}");
      const map = raw && typeof raw === "object" ? raw : {};
      map[control] = {
        ...payload,
        _cached_at: new Date().toISOString(),
      };
      // Keep a small LRU of detail shells for instant paint.
      const keys = Object.keys(map);
      if (keys.length > 24) {
        keys.slice(0, keys.length - 24).forEach((k) => delete map[k]);
      }
      sessionStorage.setItem(DETAIL_CACHE_KEY, JSON.stringify(map));
    } catch {
      /* ignore quota */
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
    // Prefer wide / shopping search — never force Kabum / ML / Amazon.
    if (name.includes("google") || name.includes("shopping") || name.includes("serpapi")) {
      return `https://www.google.com/search?tbm=shop&hl=pt-BR&gl=br&q=${enc}`;
    }
    if (name.includes("web") || name.includes("busca")) {
      return `https://www.google.com/search?hl=pt-BR&gl=br&q=${enc}+fornecedor+atacado+B2B`;
    }
    return "";
  }

  function renderItemAccordion(lines) {
    window.__apexLines = lines || [];
    if (!els.arbLines) return;
    if (!lines.length) {
      els.arbLines.innerHTML =
        '<p class="empty muted">Nenhum item oficial isolado neste edital.</p>';
      return;
    }
    els.arbLines.innerHTML = lines
      .map((item, idx) => {
        const name = itemDisplayName(item);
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
        const number = Number(item.item_number) > 0 ? Number(item.item_number) : idx + 1;
        const quoteText =
          item.cost_basis === "supplier" && item.unit_cost != null
            ? money(item.unit_cost)
            : "Sem cotação";
        return `<article class="item-card" data-item="${number}">
          <header class="item-card-head">
            <h3>Item ${number}</h3>
            <p class="item-spec spec-clamp">${escapeHtml(name)}</p>
            <button type="button" class="ghost spec-toggle">Ver especificação completa</button>
          </header>
          <dl class="arb-item-kpis">
            <div><dt>Quantidade</dt><dd>${escapeHtml(String(qty))}</dd></div>
            <div><dt>Preço unitário do órgão</dt><dd>${lineSecret ? `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>` : escapeHtml(organUnit)}</dd></div>
            <div><dt>Total do órgão</dt><dd>${lineSecret ? `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>` : escapeHtml(organTotal)}</dd></div>
            <div><dt>Melhor cotação</dt><dd>${escapeHtml(quoteText)}</dd></div>
            <div><dt>Nosso preço unitário</dt><dd><input class="sale-price" data-item="${number}" inputmode="decimal" placeholder="0,00"></dd></div>
            <div><dt>Margem do nosso preço</dt><dd class="sale-margin" data-item="${number}">—</dd></div>
          </dl>
          <label class="sale-brand-label">Marca / modelo <input class="sale-brand" data-item="${number}" required placeholder="Vem da cotação; você pode ajustar"></label>
          <p class="sale-hint muted" data-item="${number}"></p>
        </article>`;
      })
      .join("");
    els.arbLines.querySelectorAll(".spec-toggle").forEach((button) => {
      button.addEventListener("click", () => {
        const spec = button.parentElement.querySelector(".item-spec");
        const open = spec.classList.toggle("is-open");
        button.textContent = open ? "Ocultar especificação" : "Ver especificação completa";
      });
    });
    paintSaleHints();
    loadSpecs();
  }

  function isoToBr(value) {
    const text = String(value || "").trim();
    const iso = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (iso) return `${iso[3]}/${iso[2]}/${iso[1]}`;
    return text.slice(0, 10);
  }

  function brToIso(value) {
    const text = String(value || "").trim();
    const br = text.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
    if (br) return `${br[3]}-${br[2]}-${br[1]}`;
    return text;
  }

  async function loadSpecs() {
    const cards = document.querySelectorAll(".item-card");
    for (const card of cards) {
      if (card.querySelector(".req-list")) continue;
      const number = String(card.dataset.item || "");
      const line = (window.__apexLines || []).find((row, idx) => {
        const id = Number(row.item_number) > 0 ? Number(row.item_number) : idx + 1;
        return String(id) === number;
      });
      const description = line && (line.official_description || "");
      if (!description) continue;
      const response = await fetch("/api/spec-check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ description }),
      });
      const payload = await response.json().catch(() => ({}));
      const requirements = payload.requirements || [];
      const box = document.createElement("details");
      box.className = "req-panel";
      if (!payload.equipment || !requirements.length) {
        box.hidden = true;
        card.appendChild(box);
        continue;
      }
      const checks = {};
      (payload.candidates || []).forEach((candidate) => {
        (candidate.checks || []).forEach((check) => {
          if (!checks[check.id]) checks[check.id] = check.status;
        });
      });
      const rows = requirements
        .map((req) => {
          const status = checks[req.id] || "unknown";
          return `<tr>
            <td>${escapeHtml(requirementName(req))}</td>
            <td>${escapeHtml(requirementValue(req))}</td>
            <td>${requirementChip(status)}</td>
            <td><input type="checkbox" class="req-ack" data-req="${escapeHtml(req.id)}" data-label="${escapeHtml(req.label)}"></td>
          </tr>`;
        })
        .join("");
      box.innerHTML = `<summary><span class="req-count"></span></summary>
        <table class="req-table">
          <thead><tr><th>Requisito</th><th>Valor exigido</th><th>Status</th><th>Confirmar</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
        <p class="req-summary muted">${escapeHtml(payload.summary || "A cotação só entra na margem com marca/modelo e com cada requisito confirmado.")}</p>`;
      box.querySelectorAll(".req-ack").forEach((input) => {
        input.addEventListener("change", () => paintReqCount(box));
      });
      paintReqCount(box);
      card.appendChild(box);
    }
  }

  function paintReqCount(panel) {
    const boxes = [...panel.querySelectorAll(".req-ack")];
    const confirmed = boxes.filter((box) => box.checked).length;
    const count = panel.querySelector(".req-count");
    const noun = boxes.length === 1 ? "requisito" : "requisitos";
    if (count) count.textContent = `${boxes.length} ${noun} · ${confirmed} confirmados`;
  }

  function requirementName(req) {
    const names = {
      produto: "Equipamento",
      cpu_passmark: "CPU PassMark",
      cpu_cores: "Núcleos",
      cpu_threads: "Threads",
      cpu_clock: "Clock",
      cpu_cache: "Cache",
      cpu_generation: "Geração",
      ram: "Memória RAM",
      ram_type: "Tipo de RAM",
      storage: "Armazenamento",
      storage_type: "Interface",
      gpu: "GPU",
      vram: "VRAM",
      gpu_passmark: "GPU PassMark",
      os: "Sistema",
      office: "Office",
      form: "Formato",
      usb: "Portas USB",
      tpm: "TPM",
      screen: "Tela",
      warranty: "Garantia",
    };
    return names[req.id] || req.label || req.id;
  }

  function requirementValue(req) {
    const minimum = String(req.minimum || "");
    const points = ["cpu_passmark", "gpu_passmark"];
    if (minimum && points.includes(req.id)) {
      return `≥ ${Number(minimum).toLocaleString("pt-BR")} pontos`;
    }
    if (minimum && req.id === "cpu_clock") return `≥ ${minimum} GHz`;
    if (minimum && req.id === "cpu_cache") return `≥ ${minimum} MB`;
    if (minimum && (req.id === "ram" || req.id === "storage" || req.id === "vram")) return `≥ ${minimum} GB`;
    if (minimum && req.id === "usb") return `≥ ${minimum}`;
    if (minimum && req.id === "screen") return `≥ ${minimum} pol.`;
    if (req.expected) return String(req.expected);
    if (minimum) return `≥ ${minimum}`;
    return "—";
  }

  function requirementChip(status) {
    const kind = status === "pass" ? "pass" : status === "fail" ? "fail" : "unknown";
    const label = kind === "pass" ? "passou" : kind === "fail" ? "falhou" : "verificar";
    return `<span class="req-chip is-${kind}">${label}</span>`;
  }

  function parseMoneyInput(value) {
    const text = String(value || "").trim().replace(/\./g, "").replace(",", ".");
    const number = Number(text);
    return Number.isFinite(number) ? number : null;
  }

  function paintSaleHints() {
    const marginPct = Number(window.__apexMarginPct || 20);
    const saved = (window.__apexOffer && window.__apexOffer.items) || {};
    document.querySelectorAll(".item-card").forEach((card) => {
      const number = String(card.dataset.item || "");
      const line = (window.__apexLines || []).find((row, idx) => {
        const id = Number(row.item_number) > 0 ? Number(row.item_number) : idx + 1;
        return String(id) === number;
      });
      const input = card.querySelector(".sale-price");
      const brand = card.querySelector(".sale-brand");
      const hint = card.querySelector(".sale-hint");
      const marginEl = card.querySelector(".sale-margin");
      const stored = saved[number] || {};
      const quote = (window.__apexBestByItem || {})[number] || {};
      const placeholderBrand = /^(a definir|conforme o edital)/i;
      if (input && !input.dataset.filled && stored.sale_unit_price) {
        input.value = String(stored.sale_unit_price).replace(".", ",");
        input.dataset.filled = "1";
      }
      if (brand && !brand.dataset.userEdited && !brand.dataset.filled) {
        const storedBrand = (stored.brand_model || "").trim();
        if (storedBrand && !placeholderBrand.test(storedBrand)) brand.value = storedBrand;
        else if (quote.brand_model) brand.value = quote.brand_model;
        brand.dataset.filled = "1";
      }
      if (brand && !brand.dataset.bound) {
        brand.dataset.bound = "1";
        brand.addEventListener("input", () => {
          brand.dataset.userEdited = "1";
        });
      }
      const sale = input ? parseMoneyInput(input.value) : null;
      const landed = line && line.cost_basis === "supplier" ? Number(line.unit_cost) : null;
      const organ = line ? Number(line.organ_unit_estimate || line.estimated_unit_value) : null;
      const bits = [];
      if (landed && Number.isFinite(landed)) {
        bits.push(`Sugerido (custo + ${marginPct}%): ${money(landed * (1 + marginPct / 100))}`);
      }
      if (sale && organ && sale > organ) {
        bits.push("Atenção: nosso preço passa do unitário estimado pelo órgão.");
      }
      if (hint) hint.textContent = bits.join(" ");
      if (marginEl) {
        marginEl.textContent =
          sale && landed ? pct(((sale - landed) / sale) * 100) : "—";
      }
      if (input && !input.dataset.bound) {
        input.dataset.bound = "1";
        input.addEventListener("input", paintSaleHints);
      }
    });
  }

  async function loadOfferSheet() {
    const control = noticeControl();
    if (!control) return;
    const response = await fetch(`/api/offer-sheet?control_number=${encodeURIComponent(control)}`);
    const payload = await response.json().catch(() => ({}));
    window.__apexOffer = payload.sheet || {};
    window.__apexMarginPct = Number(window.__apexOffer.offer_margin_pct || 20);
    const validity = document.getElementById("offer-validity");
    const delivery = document.getElementById("offer-delivery");
    const payment = document.getElementById("offer-payment");
    if (validity && window.__apexOffer.validity_days) validity.value = window.__apexOffer.validity_days;
    if (delivery && window.__apexOffer.delivery) delivery.value = window.__apexOffer.delivery;
    if (payment && window.__apexOffer.payment) payment.value = window.__apexOffer.payment;
    paintSaleHints();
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
    const suggested =
      data.suggested_bid_value != null && data.suggested_bid_value !== ""
        ? data.suggested_bid_value
        : null;
    const targetMargin =
      data.target_margin_pct != null && data.target_margin_pct !== ""
        ? data.target_margin_pct
        : data.estimated_gross_margin_pct;
    const displayMax = secret
      ? suggested
      : data.max_bid_value != null
        ? data.max_bid_value
        : suggested;

    if (els.arbMaxBidLabel) {
      els.arbMaxBidLabel.textContent = secret
        ? "Sua Proposta Sugerida"
        : "Valor Total Edital";
    }
    if (els.arbMarginLabel) {
      els.arbMarginLabel.textContent = secret
        ? "Margem Aplicada"
        : "Margem do Lote";
    }

    if (els.arbMaxBid) {
      if (secret && suggested == null && !hasCost) {
        els.arbMaxBid.innerHTML = `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>`;
      } else if (secret && suggested == null) {
        els.arbMaxBid.textContent = "Aguardando cotações";
      } else {
        els.arbMaxBid.textContent = money(displayMax);
      }
    }
    if (els.arbAnchor) {
      if (secret && suggested != null) {
        els.arbAnchor.textContent = `Proposta sugerida automática: ${money(suggested)} (margem alvo ${pct(targetMargin)})`;
      } else if (secret) {
        els.arbAnchor.textContent =
          "Valor oculto no PNCP — a sugestão usa o custo informado e a margem definida";
      } else if (displayMax != null) {
        els.arbAnchor.textContent = `Âncora: valor estimado do edital ${money(displayMax)}`;
      }
    }
    if (els.arbSecretBox) {
      els.arbSecretBox.hidden = !secret;
    }

    const skipCogs = Boolean(data.skip_goods_cogs);
    const CONCESSION_BANNER =
      "Contrato de Concessão / Imóvel — Sem Custos de Insumos de Revenda. Analisar viabilidade contratual via Auditoria Grok.";
    const natureLabel = data.viability_label || CONCESSION_BANNER;
    if (skipCogs) {
      if (els.arbConcessionBox) {
        els.arbConcessionBox.hidden = false;
        if (els.arbConcessionTitle) {
          els.arbConcessionTitle.textContent = natureLabel;
        } else {
          els.arbConcessionBox.innerHTML = `<p class="arb-concession-title">${escapeHtml(
            natureLabel
          )}</p>`;
        }
      }
      if (els.arbCostMetric) els.arbCostMetric.hidden = true;
      if (els.arbBreakdown) els.arbBreakdown.hidden = true;
      if (els.arbSourcesWrap) els.arbSourcesWrap.hidden = true;
      if (els.arbCost) {
        els.arbCost.textContent = "—";
        els.arbCost.classList.add("is-empty");
      }
      if (els.arbCostHint) {
        els.arbCostHint.hidden = true;
        els.arbCostHint.textContent = "";
      }
      if (els.arbMargin) els.arbMargin.textContent = "—";
      if (els.arbViability) {
        els.arbViability.textContent = "Concessão / Imóvel";
        els.arbViability.className = "viability-pill media";
      }
      if (els.arbCoverage) {
        els.arbCoverage.hidden = true;
        els.arbCoverage.textContent = "";
      }
      if (els.arbNote) {
        els.arbNote.textContent = data.note || natureLabel;
      }
      return;
    }
    if (els.arbConcessionBox) els.arbConcessionBox.hidden = true;
    if (els.arbCostMetric) els.arbCostMetric.hidden = false;
    if (els.arbSourcesWrap) els.arbSourcesWrap.hidden = false;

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
      if (secret && hasCost && targetMargin != null) {
        els.arbCostHint.hidden = false;
        els.arbCostHint.textContent = `Custo informado · margem definida ${pct(targetMargin)}`;
      } else if (!hasCost && organSum != null && organSum > 0 && !secret) {
        els.arbCostHint.hidden = false;
        els.arbCostHint.textContent = `Soma órgão: ${money(organSum)}`;
      } else if (!hasCost && lines.length) {
        els.arbCostHint.hidden = false;
        els.arbCostHint.textContent = "Sem cotação válida — rode Auditar Edital & Margem";
      } else {
        els.arbCostHint.hidden = true;
        els.arbCostHint.textContent = "";
      }
    }

    const marginValue = secret
      ? targetMargin
      : data.estimated_gross_margin_pct;
    const lotReady = lines.length > 0 && lines.every(
      (item) => item.cost_basis === "supplier" && !item.quantity_uncertain && item.margin_pct != null
    );
    const noMarketMargin = !lotReady || marginValue == null;
    els.arbMargin.textContent = secret && marginValue != null
      ? pct(marginValue)
      : noMarketMargin
        ? "—"
        : pct(marginValue);
    if (notice && notice.control_number && marginValue != null) {
      storeMargin(notice.control_number, marginValue);
    }

    let code = data.viability || "risco";
    let label = data.viability_label || "Risco";
    if (secret && suggested != null) {
      code = "alta";
      label = "Proposta sugerida";
    } else if (noMarketMargin && lines.length && !lines.some((item) => item.cost_basis === "supplier")) {
      code = "sem-cotacao";
      label = "Sem cotação";
    } else if (!lines.length && marginValue == null) {
      code = "sem-cotacao";
      label = "Sem itens";
    }
    els.arbViability.textContent = label;
    els.arbViability.className = `viability-pill ${escapeHtml(code)}`;

    if (els.arbCoverage) {
      if (lines.length) {
        els.arbCoverage.hidden = false;
        const quotedCount = lines.filter((item) => item.cost_basis === "supplier" && !item.quantity_uncertain).length;
        els.arbCoverage.textContent = `${quotedCount} de ${lines.length} item(ns) com cotação de fornecedor`;
      } else {
        els.arbCoverage.hidden = false;
        els.arbCoverage.textContent =
          "Nenhum item isolado — margem indisponível até haver linhas PNCP ou parse do objeto.";
      }
    }
    if (els.arbItemsSub) {
        const quotedCount = lines.filter((item) => item.cost_basis === "supplier" && !item.quantity_uncertain).length;
        els.arbItemsSub.textContent = lines.length
        ? `${quotedCount} de ${lines.length} itens com cotação de fornecedor`
        : "Aguardando a lista oficial de itens";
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
        <p class="muted">Nenhum item tem preço válido. Rode a auditoria de custo para varrer fornecedores.</p>
        <button type="button" class="row-cta primary gold-interactive" id="arb-audit-cta">
          Executar Auditoria de Custo
        </button>
      </div>`;
    }

    renderItemAccordion(lines, { showMarketKpis: !allUnpriced && !secret });
    if (els.arbLines && emptyCta) {
      els.arbLines.insertAdjacentHTML("afterbegin", emptyCta);
      const cta = document.getElementById("arb-audit-cta");
      if (cta && els.auditBtn) {
        cta.addEventListener("click", () => els.auditBtn.click());
      }
    }

    if (els.arbSources) {
      // One winner link per product — already deduped server-side.
      els.arbSources.innerHTML = sources.length
        ? sources
            .map((src) => {
              const store = src.store_name || "Loja";
              const rawQ = src.query_string || src.product_key || "";
              const q = cleanMarketQuery(rawQ);
              const href = src.url || rebuildMarketSearchUrl(store, q) || "#";
              const note = String(src.note || "");
              const blocked = /nenhum produto compat/i.test(note);
              const priced =
                !blocked &&
                src.unit_price_estimate != null &&
                Number(src.unit_price_estimate) > 0;
              const price = money(src.unit_price_estimate);
              const label = blocked ? "Nenhum produto compatível encontrado" : "Menor preço encontrado";
              const linkText = blocked ? "Abrir a busca para conferir" : `Ver oferta na ${store}`;
              return `<li>
            <span class="src-meta">${escapeHtml(label)}${
              priced ? `: ${escapeHtml(price)}` : ""
            }</span>
            <a class="market-search-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(linkText)}</a>
            <span class="src-meta muted">${escapeHtml(blocked ? note : q || "SKU")}</span>
          </li>`;
            })
            .join("")
        : '<li class="muted">Nenhuma oferta vencedora gerada para este objeto.</li>';
    }
    if (els.arbSourcesWrap) {
      els.arbSourcesWrap.open = sources.length > 0 || allUnpriced;
    }
  }

  function renderDetail(item) {
    window.__apexItemNumbers = ((item.arbitration && item.arbitration.line_items) || [])
      .map((line, index) => {
        const number = Number(line.item_number);
        return Number.isFinite(number) && number > 0 ? number : index + 1;
      });
    const proposal = document.getElementById("proposal-link");
    const sheetLink = document.getElementById("cost-sheet-link");
    if (item.control_number) {
      const slug = encodeURIComponent(String(item.control_number).replaceAll("/", "@"));
      if (proposal) proposal.href = `/proposta/${slug}`;
      if (sheetLink) sheetLink.href = `/planilha/${slug}`;
    }
    notice = item;
    document.title = `Apex Holding · ${item.control_number || "Edital"}`;
    els.control.textContent = item.control_number || "—";
    els.summary.textContent = item.executive_summary || item.object_text || "Edital";
    const bits = [];
    if (item.agency_name) bits.push(item.agency_name);
    if (item.municipality) bits.push(item.municipality);
    if (item.uf) bits.push(item.uf);
    const qtyWarn = document.getElementById("qty-warning");
    const warnings = (item.arbitration && item.arbitration.quantity_warnings) || [];
    if (qtyWarn) {
      if (warnings.length) {
        qtyWarn.hidden = false;
        qtyWarn.textContent = warnings.join(" ");
      } else {
        qtyWarn.hidden = true;
        qtyWarn.textContent = "";
      }
    }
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
    if (isBudgetSecret(item)) {
      els.value.innerHTML = `<span class="sigiloso-badge">${SIGILOSO_LABEL}</span>`;
    } else {
      els.value.textContent = estimatedValueDisplay(item);
    }
    if (els.arbSecretBox) {
      els.arbSecretBox.hidden = !isBudgetSecret(item);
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
    const pdfBadge = document.getElementById("pdf-tr-badge");
    if (pdfBadge) {
      if (item.pdf_analyzed) {
        pdfBadge.hidden = false;
        pdfBadge.textContent = item.pdf_attachment_title
          ? `Termo de referência analisado · ${item.pdf_attachment_title}`
          : "Termo de referência analisado";
      } else {
        pdfBadge.hidden = true;
      }
    }
    renderArbitration(item.arbitration || null);
    syncActionButtons();
    loadOfficialFiles(item.control_number).catch(() => {});
    refreshSupplierQuotes().catch(() => {});
  }

  async function loadOfficialFiles(control) {
    const list = document.getElementById("edital-files");
    const blurb = document.getElementById("edital-docs");
    if (!list || !control) return;
    const path = String(control).replaceAll("/", "@");
    const response = await fetch(`/api/bids/${encodeURIComponent(path)}/files`);
    const payload = await response.json().catch(() => ({}));
    const items = Array.isArray(payload.items) ? payload.items : [];
    if (!items.length) {
      list.innerHTML = "";
      if (blurb) {
        blurb.textContent = payload.error
          ? "PNCP não listou os anexos agora. Abra o edital no portal."
          : "Nenhum anexo oficial listado. Abra o edital no PNCP.";
      }
      return;
    }
    if (blurb) blurb.textContent = `${items.length} documento(s) oficial(is) do PNCP.`;
    list.innerHTML = items
      .map((file) => {
        const kind = file.document_type ? ` · ${file.document_type}` : "";
        const href = file.url || "#";
        return `<li><a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(
          file.title || "Anexo"
        )}</a><span class="muted">${escapeHtml(kind)}</span></li>`;
      })
      .join("");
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

  async function runAudit({
    forceRefresh = false,
    silent = false,
    cacheOnly = false,
  } = {}) {
    if (!notice) return;
    els.auditPanel.hidden = false;
    if (!silent) {
      els.auditBody.innerHTML = forceRefresh
        ? '<p class="empty">Consultando Grok (nova auditoria)…</p>'
        : '<p class="empty">Carregando auditoria (cache ou Grok)…</p>';
    }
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
          budget_secret: Boolean(notice.budget_secret) || isBudgetSecret(notice),
          source_url: notice.source_url,
          matched_terms: notice.matched_terms || [],
          force_refresh: Boolean(forceRefresh),
          cache_only: Boolean(cacheOnly),
        }),
      });
      const payload = await response.json();
      if (payload.cache_miss) {
        if (silent) {
          els.auditPanel.hidden = true;
          return;
        }
      }
      if (response.status === 503 || payload.ok === false) {
        if (silent && payload.from_cache !== true) {
          els.auditPanel.hidden = true;
          return;
        }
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
      if (payload.from_cache) {
        const meta = document.createElement("p");
        meta.className = "audit-meta muted";
        meta.textContent =
          "Resultado do cache local (SQLite) — sem novo consumo de créditos Grok.";
        els.auditBody.appendChild(meta);
      }
    } catch (err) {
      if (silent) {
        els.auditPanel.hidden = true;
        return;
      }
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
    // 1) Paint instantâneo a partir do sessionStorage (shell do Radar / visita anterior).
    const warm = readDetailCache(control);
    if (warm) {
      try {
        renderDetail(warm);
        if (els.arbNote) {
          els.arbNote.textContent =
            "Atualizando as quantidades oficiais do PNCP…";
        }
      } catch {
        /* soft */
      }
    } else if (els.summary && /carregando/i.test(els.summary.textContent || "")) {
      els.summary.textContent = `Carregando ${control}…`;
    }
    if (els.arbNote && !warm) {
      els.arbNote.textContent = "Carregando o edital…";
    }

    try {
      // 2) Resposta rápida (SQLite/índice, sem consultar_itens PNCP).
      let response = await fetch(`/api/bids/${encodeURIComponent(control)}`);
      if (response.status === 404) {
        response = await fetch(`/api/bids/${encodeURIComponent(control)}?live=1`);
      }
      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      renderDetail(payload);
      writeDetailCache(control, payload);
      if (els.error) {
        els.error.hidden = true;
        els.error.textContent = "";
      }
      // 3) Enrich em background (itens oficiais PNCP) sem travar a UI.
      enrichDetailInBackground(control);
      // 4) Se já existir auditoria Grok cacheada, mostra sem gastar créditos.
      runAudit({ silent: true, cacheOnly: true }).catch(() => {});
    } catch (err) {
      if (!notice) {
        els.summary.textContent = "Edital não encontrado";
        els.error.hidden = false;
        els.error.textContent = err.message || String(err);
      }
      if (els.arbNote) {
        els.arbNote.textContent = notice
          ? "Mantendo dados em cache — falha ao atualizar o painel."
          : "Falha ao carregar o painel de arbitragem. Tente recarregar a página.";
      }
    }
  }

  async function enrichDetailInBackground(control) {
    try {
      const response = await fetch(
        `/api/bids/${encodeURIComponent(control)}?enrich=1`
      );
      const payload = await response.json();
      if (!response.ok) return;
      // Só aplica se ainda estamos no mesmo edital.
      const same =
        String(notice.control_number || "").replaceAll("@", "/") ===
        String(control || "").replaceAll("@", "/");
      if (!notice || !same) return;
      renderDetail(payload);
      writeDetailCache(control, payload);
    } catch {
      /* soft degrade — shell rápido já está na tela */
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

  els.auditBtn.addEventListener("click", () => runAudit({ forceRefresh: false }));
  if (els.favoriteBtn) {
    els.favoriteBtn.addEventListener("click", runFavoriteToggle);
  }
  // Shift+click no Auditar força nova chamada Grok (ignora cache).
  if (els.auditBtn) {
    els.auditBtn.addEventListener("contextmenu", (event) => {
      event.preventDefault();
      runAudit({ forceRefresh: true });
    });
  }
  function noticeControl() {
    return controlFromPath().replaceAll("@", "/");
  }

  async function refreshSupplierQuotes() {
    const control = noticeControl();
    const list = document.getElementById("quote-list");
    if (!list || !control) return;
    const response = await fetch(`/api/supplier-quotes?control_number=${encodeURIComponent(control)}`);
    const payload = await response.json().catch(() => ({}));
    const items = payload.items || [];
    window.__apexBestByItem = {};
    (payload.best || []).forEach((row) => {
      window.__apexBestByItem[String(row.item_number)] = row;
    });
    const bestIds = new Set((payload.best || []).map((row) => row.id));
    list.innerHTML = items.length
      ? items
          .map((row) => {
            const mark = bestIds.has(row.id) ? " · melhor" : "";
            const brand = row.brand_model ? ` · ${row.brand_model}` : "";
            return `<li>${escapeHtml(row.supplier_name)}${escapeHtml(brand)} · item ${escapeHtml(
              String(row.item_number)
            )} · R$ ${escapeHtml(row.unit_cost)} + frete R$ ${escapeHtml(row.freight || "0")}${mark}</li>`;
          })
          .join("")
      : `<li class="muted">Nenhuma cotação salva.</li>`;
    const quoted = new Set((payload.best || []).map((row) => Number(row.item_number)));
    const numbers = window.__apexItemNumbers || [];
    const missing = numbers.filter((n) => !quoted.has(n));
    const missingEl = document.getElementById("missing-quotes");
    if (missingEl) {
      if (!numbers.length) {
        missingEl.className = "muted";
        missingEl.textContent = "Os itens oficiais ainda não chegaram.";
      } else if (missing.length) {
        missingEl.className = "state-empty";
        missingEl.textContent = `Itens sem cotação de fornecedor: ${missing.join(", ")}.`;
      } else {
        missingEl.className = "muted";
        missingEl.textContent = "Todos os itens oficiais têm cotação de fornecedor.";
      }
    }
    const docs = payload.docs || {};
    const flag = document.getElementById("doc-flag");
    if (flag) {
      if (docs.blocked) {
        flag.hidden = false;
        flag.textContent = `Habilitação vencida: ${(docs.expired || []).join(", ")}. Regularize antes de enviar a proposta.`;
      } else {
        flag.hidden = true;
      }
    }
    paintSaleHints();
  }

  async function loadSupplierOptions() {
    const select = document.getElementById("quote-supplier-id");
    if (!select) return;
    const response = await fetch("/api/suppliers");
    const payload = await response.json().catch(() => ({}));
    const options = (payload.items || [])
      .map((row) => `<option value="${row.id}">${escapeHtml(row.name)}</option>`)
      .join("");
    select.innerHTML = `<option value="">Nome livre</option>${options}`;
    select.addEventListener("change", () => {
      const chosen = (payload.items || []).find((row) => String(row.id) === select.value);
      const name = document.getElementById("quote-supplier");
      if (chosen && name && !name.value) name.value = chosen.name;
    });
  }

  const quoteForm = document.getElementById("supplier-quote-form");
  if (quoteForm) {
    quoteForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const control = noticeControl();
      const status = document.getElementById("quote-status");
      const itemNumber = Number(document.getElementById("quote-item").value || 1);
      const brand = document.getElementById("quote-brand").value.trim();
      const card = document.querySelector(`.item-card[data-item="${itemNumber}"]`);
      const boxes = card ? [...card.querySelectorAll(".req-ack")] : [];
      const checklist = boxes.map((box) => ({
        id: box.dataset.req,
        label: box.dataset.label,
      }));
      if (!brand || /^(a definir|conforme o edital)/i.test(brand)) {
        if (status) {
          status.hidden = false;
          status.textContent = "Informe a marca e o modelo. Placeholder não entra na proposta.";
        }
        return;
      }
      if (boxes.length && boxes.some((box) => !box.checked)) {
        if (status) {
          status.hidden = false;
          status.textContent = "Confirme cada requisito do edital antes de salvar a cotação.";
        }
        return;
      }
      const response = await fetch("/api/supplier-quotes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          control_number: control,
          item_number: itemNumber,
          supplier_id: Number(document.getElementById("quote-supplier-id").value || 0),
          supplier_name: document.getElementById("quote-supplier").value,
          brand_model: brand,
          unit_cost: document.getElementById("quote-unit").value,
          freight: document.getElementById("quote-freight").value,
          requirements_ack: boxes.map((box) => box.dataset.req),
          checklist,
        }),
      });
      const payload = await response.json().catch(() => ({}));
      if (status) {
        status.hidden = false;
        status.textContent = response.ok
          ? "Cotação salva. Recalculando a margem…"
          : payload.error || "Falha ao salvar.";
      }
      if (response.ok) {
        await fetch("/api/pipeline", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            control_number: control,
            stage: "em_cotacao",
            action: "upsert",
          }),
        }).catch(() => {});
        await refreshSupplierQuotes();
        loadDetail();
      }
    });
  }

  // Load the edital immediately — don't block on favorites/pipeline hydrate.
  const deadlineForm = document.getElementById("deadline-form");
  if (deadlineForm) {
    deadlineForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const control = noticeControl();
      const response = await fetch("/api/pipeline", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          control_number: control,
          stage: "analise_edital",
          proposal_deadline: brToIso(document.getElementById("deadline-proposal").value),
          session_date: brToIso(document.getElementById("deadline-session").value),
          delivery_deadline: brToIso(document.getElementById("deadline-delivery").value),
          expected_payment: brToIso(document.getElementById("deadline-payment").value),
        }),
      });
      const status = document.getElementById("deadline-status");
      if (status) {
        status.hidden = false;
        status.textContent = response.ok
          ? "Prazos salvos no pipeline."
          : "Não foi possível salvar os prazos.";
      }
    });
  }

  async function loadSavedDeadlines() {
    const control = noticeControl();
    const response = await fetch("/api/pipeline");
    const payload = await response.json().catch(() => ({}));
    const items = payload.items || {};
    const card =
      items[control] ||
      Object.values(items).find((row) => row && row.control_number === control);
    if (!card) return;
    const fields = {
      "deadline-proposal": "proposal_deadline",
      "deadline-session": "session_date",
      "deadline-delivery": "delivery_deadline",
      "deadline-payment": "expected_payment",
    };
    Object.entries(fields).forEach(([id, key]) => {
      const input = document.getElementById(id);
      if (input && card[key]) input.value = isoToBr(String(card[key]).slice(0, 10));
    });
  }

  const offerTerms = document.getElementById("offer-terms");
  if (offerTerms) {
    offerTerms.addEventListener("submit", async (event) => {
      event.preventDefault();
      const items = {};
      const missing = [];
      document.querySelectorAll(".item-card").forEach((card) => {
        const number = card.dataset.item;
        const price = card.querySelector(".sale-price");
        const brand = card.querySelector(".sale-brand");
        const brandText = brand ? brand.value.trim() : "";
        if (!brandText) missing.push(`Item ${number}: informe a marca e o modelo.`);
        items[number] = {
          sale_unit_price: price ? price.value.replace(/\./g, "").replace(",", ".") : "",
          brand_model: brandText,
        };
      });
      if (missing.length) {
        const status = document.getElementById("offer-status");
        if (status) {
          status.hidden = false;
          status.textContent = missing.join(" ");
        }
        return;
      }
      const response = await fetch("/api/offer-sheet", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          control_number: noticeControl(),
          validity_days: document.getElementById("offer-validity").value,
          delivery: document.getElementById("offer-delivery").value,
          payment: document.getElementById("offer-payment").value,
          items,
        }),
      });
      const status = document.getElementById("offer-status");
      if (status) {
        status.hidden = false;
        status.textContent = response.ok
          ? "Preços da proposta salvos."
          : "Não foi possível salvar os preços.";
      }
      if (response.ok) loadOfferSheet().catch(() => {});
    });
  }

  loadDetail();
  loadSupplierOptions().catch(() => {});
  loadOfferSheet().catch(() => {});
  refreshSupplierQuotes().catch(() => {});
  loadSavedDeadlines().catch(() => {});
  refreshPipelineCache().catch(() => {});
  refreshFavoritesCache()
    .catch(() => {})
    .finally(() => {
      if (notice) syncActionButtons();
    });
})();
