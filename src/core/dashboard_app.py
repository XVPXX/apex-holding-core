"""Servidor HTTP do dashboard de licitações (stdlib, sem framework paralelo)."""

from __future__ import annotations

import json
import logging
import sys
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

from config.settings import SettingsError
from src.modules.bidding.analyzer import audit_edital_margin
from src.modules.bidding.dashboard import (
    DashboardMode,
    load_dashboard,
    load_notice_detail,
    parse_dashboard_filters,
    resolve_dashboard_mode,
)
from src.modules.bidding.db_cache import BiddingDbCache
from src.modules.bidding.market_matcher import (
    arbitration_from_audit,
    build_arbitration_panel,
    panel_to_dict,
)
from src.modules.bidding.mg_municipalities import municipalities_for_uf
from src.modules.bidding.pncp_client import (
    BiddingNotice,
    PncpClient,
    PncpConnectionError,
    PncpError,
    PncpRateLimitError,
)
from src.modules.bidding.slack_notifier import (
    SlackDispatchResult,
    dispatch_opportunity_to_slack,
)
from src.modules.grok_client import GrokClient, GrokError

LOGGER = logging.getLogger("src.core.dashboard_app")
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080

GrokFactory = Callable[[], GrokClient]
SlackDispatcher = Callable[..., SlackDispatchResult]


class DashboardHandler(BaseHTTPRequestHandler):
    """Rotas: `/`, `/bidding/<id>`, `/api/bids`, `/api/bids/<id>`, `/api/audit`, `/api/dispatch`."""

    pncp_client: PncpClient | None = None
    dashboard_mode: DashboardMode | None = None
    grok_factory: GrokFactory | None = None
    slack_dispatcher: SlackDispatcher | None = None
    public_base_url: str | None = None
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        try:
            if path == "/":
                self._send_dashboard_html()
                return
            if path.startswith("/bidding/"):
                # Página de detalhe — o id é resolvido no cliente via /api/bids/<id>
                control = unquote(path[len("/bidding/") :]).strip()
                if not control:
                    self._send_json({"error": "control_number ausente"}, status=400)
                    return
                self._send_file(STATIC_DIR / "detail.html", "text/html; charset=utf-8")
                return
            if path == "/api/health":
                mode = self.dashboard_mode or resolve_dashboard_mode()
                self._send_json(
                    {
                        "ok": True,
                        "service": "bidding-dashboard",
                        "pncp_mode": mode,
                    }
                )
                return
            if path == "/api/integrations":
                self._handle_integrations()
                return
            if path == "/api/cache/overview":
                self._handle_cache_overview()
                return
            if path == "/api/geo/municipalities":
                self._handle_municipalities(parse_qs(parsed.query))
                return
            if path == "/api/bids":
                self._handle_bids(parse_qs(parsed.query))
                return
            if path.startswith("/api/bids/"):
                control = unquote(path[len("/api/bids/") :]).strip()
                self._handle_bid_detail(control, parse_qs(parsed.query))
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/") :])
                return
            self._send_json({"error": "não encontrado"}, status=404)
        except (PncpRateLimitError, PncpConnectionError) as exc:
            self._send_json(
                {"error": str(exc), "source": "live", "ok": False},
                status=_pncp_failure_status(exc),
            )
        except PncpError as exc:
            status = _pncp_failure_status(exc)
            self._send_json({"error": str(exc), "ok": False}, status=status)
        except Exception as exc:  # pragma: no cover - guardrail
            LOGGER.exception("dashboard.request_failed path=%s", path)
            self._send_json({"error": f"falha interna: {exc}"}, status=500)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        try:
            if path == "/api/audit":
                self._handle_audit()
                return
            if path == "/api/dispatch":
                self._handle_dispatch()
                return
            self._send_json({"error": "não encontrado"}, status=404)
        except PncpError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # pragma: no cover - guardrail
            LOGGER.exception("dashboard.post_failed path=%s", path)
            self._send_json({"ok": False, "error": f"falha interna: {exc}"}, status=500)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        LOGGER.info("%s - %s", self.address_string(), format % args)

    def _handle_integrations(self) -> None:
        """Status de integrações (Slack mascarado — nunca expõe o segredo completo)."""
        self._send_json(integrations_status())

    def _handle_cache_overview(self) -> None:
        """KPIs do SQLite para o Dashboard home (sem hit PNCP)."""
        try:
            cache = BiddingDbCache()
            payload = cache.overview()
            payload["ok"] = True
            payload["source"] = "sqlite"
            self._send_json(payload)
        except Exception as exc:  # pragma: no cover - soft degrade
            LOGGER.warning("dashboard.cache_overview_failed error=%s", exc)
            self._send_json(
                {
                    "ok": True,
                    "source": "sqlite",
                    "total_count": 0,
                    "active_count": 0,
                    "uf_count": 0,
                    "municipality_count": 0,
                    "available_ufs": [],
                    "available_municipalities": [],
                    "estimated_pipeline_value": "0.00",
                    "active_pipeline_value": "0.00",
                    "last_sync": None,
                    "highlights": [],
                    "fallback_reason": str(exc),
                }
            )

    def _handle_municipalities(self, query: dict[str, list[str]]) -> None:
        """Autocomplete de municípios: MG = 853 oficiais; demais = cache."""
        uf = (_first(query, "uf", "") or "").strip().upper()
        q = (_first(query, "q", "") or _first(query, "query", "") or "").strip()
        limit_raw = (_first(query, "limit", "") or "").strip()
        limit: int | None = None
        if limit_raw:
            try:
                limit = max(0, int(limit_raw))
            except ValueError:
                limit = None
        fallback: list[str] = []
        if uf and uf != "MG":
            try:
                overview = BiddingDbCache().overview()
                fallback = [
                    name
                    for name in (overview.get("available_municipalities") or [])
                    if isinstance(name, str)
                ]
            except Exception as exc:  # pragma: no cover - soft degrade
                LOGGER.warning("dashboard.municipalities_cache_failed error=%s", exc)
        payload = municipalities_for_uf(
            uf,
            fallback=fallback,
            query=q,
            limit=limit,
        )
        payload["ok"] = True
        self._send_json(payload)

    def _handle_bids(self, query: dict[str, list[str]]) -> None:
        # Data Inicial / Data Final vazias por padrão — filtro em memória só se
        # o usuário enviar datas explícitas (sem forçar +60d).
        filters = parse_dashboard_filters(
            data_inicial=_first(query, "data_inicial", ""),
            data_final=_first(query, "data_final", ""),
            search=_first(query, "search", ""),
            status=_first(query, "status", "active"),
            uf=_first(query, "uf", ""),
            municipality=_first(query, "municipality", "")
            or _first(query, "municipio", ""),
            it_only=_first(query, "it_only", "0"),
            tamanho_pagina=_first(query, "tamanho_pagina", "10"),
            min_value=_first(query, "min_value", ""),
            max_value=_first(query, "max_value", ""),
            sort=_first(query, "sort", "close_asc"),
        )
        mode_param = _first(query, "mode", "")
        mode = self.dashboard_mode
        if mode_param:
            mode = resolve_dashboard_mode(mode_param)
        result = load_dashboard(
            filters,
            pncp_client=self.pncp_client,
            mode=mode,
            grok_client=self._optional_grok(),
        )
        self._send_json(result.model_dump(mode="json"))

    def _handle_bid_detail(self, control: str, query: dict[str, list[str]]) -> None:
        if not control:
            self._send_json({"error": "control_number ausente"}, status=400)
            return
        mode_param = _first(query, "mode", "")
        mode = self.dashboard_mode
        if mode_param:
            mode = resolve_dashboard_mode(mode_param)
        try:
            detail = load_notice_detail(
                control,
                pncp_client=self.pncp_client,
                mode=mode,
                data_inicial=_first(query, "data_inicial", "") or None,
                data_final=_first(query, "data_final", "") or None,
                grok_client=self._optional_grok(),
            )
        except (PncpRateLimitError, PncpConnectionError) as exc:
            self._send_json(
                {"error": str(exc), "source": "live", "ok": False},
                status=_pncp_failure_status(exc),
            )
            return
        except PncpError as exc:
            message = str(exc)
            if "não encontrado" in message.casefold():
                status = 404
            else:
                status = _pncp_failure_status(exc)
            self._send_json({"error": message, "ok": False}, status=status)
            return
        self._send_json(detail.model_dump(mode="json"))

    def _handle_audit(self) -> None:
        payload = self._read_json_body()
        notice = notice_from_audit_payload(payload)
        market = _optional_decimal(payload.get("market_estimate"))
        try:
            client = self._build_grok()
        except SettingsError as exc:
            self._send_json(
                {
                    "ok": False,
                    "error": str(exc),
                    "control_number": notice.control_number,
                },
                status=503,
            )
            return
        try:
            audit = audit_edital_margin(notice, client, market_estimate=market)
        except GrokError as exc:
            self._send_json(
                {
                    "ok": False,
                    "error": str(exc),
                    "control_number": notice.control_number,
                },
                status=502,
            )
            return
        body = audit.model_dump(mode="json")
        if audit.ok:
            panel = arbitration_from_audit(notice, audit)
        else:
            panel = build_arbitration_panel(notice, market_estimate=market)
        body["arbitration"] = panel_to_dict(panel)
        status = 200 if audit.ok else 502
        self._send_json(body, status=status)

    def _handle_dispatch(self) -> None:
        payload = self._read_json_body()
        notice = notice_from_audit_payload(payload)
        market = _optional_decimal(payload.get("market_estimate"))
        if market is None:
            market = _optional_decimal(payload.get("estimated_acquisition_cost"))
        panel = build_arbitration_panel(notice, market_estimate=market)
        public_base = (
            str(payload.get("public_base_url") or "").strip()
            or (type(self).public_base_url or "")
            or os_env("APEX_PUBLIC_BASE_URL")
            or ""
        )
        dispatcher = type(self).slack_dispatcher
        if dispatcher is not None:
            result = dispatcher(
                notice,
                panel=panel,
                public_base_url=public_base or None,
            )
        else:
            result = dispatch_opportunity_to_slack(
                notice,
                panel=panel,
                public_base_url=public_base or None,
            )
        status = 200 if result.ok else 503
        self._send_json(result.model_dump(mode="json"), status=status)

    def _optional_grok(self) -> GrokClient | None:
        """Grok só para resumo se APEX_SUMMARY_GROK=1; falha de chave = None."""
        flag = (os_env("APEX_SUMMARY_GROK") or "").strip().casefold()
        if flag not in ("1", "true", "yes", "on"):
            return None
        try:
            return self._build_grok()
        except SettingsError:
            return None

    def _build_grok(self) -> GrokClient:
        # Ler na classe: funções atribuídas na instância viram bound methods.
        factory = type(self).grok_factory
        if factory is not None:
            return factory()
        return GrokClient()

    def _read_json_body(self) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length") if self.headers else None
        try:
            length = int(length_raw or "0")
        except (TypeError, ValueError) as exc:
            raise PncpError("Content-Length inválido.") from exc
        if length < 0 or length > 1_000_000:
            raise PncpError("Corpo da requisição inválido.")
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise PncpError("JSON inválido no corpo da requisição.") from exc
        if not isinstance(payload, dict):
            raise PncpError("O corpo da auditoria deve ser um objeto JSON.")
        return payload

    def _serve_static(self, relative: str) -> None:
        # Aceita arquivos na raiz de static/ e subpastas seguras (ex.: data/*.json).
        cleaned = relative.replace("\\", "/").lstrip("/")
        if not cleaned or ".." in cleaned.split("/"):
            self._send_json({"error": "caminho inválido"}, status=400)
            return
        target = (STATIC_DIR / cleaned).resolve()
        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._send_json({"error": "caminho inválido"}, status=400)
            return
        if not target.is_file():
            self._send_json({"error": "não encontrado"}, status=404)
            return
        content_type = _guess_type(target.name)
        self._send_file(target, content_type)

    def _send_dashboard_html(self) -> None:
        """Serve a listagem; badge de debug/logs só com `APEX_DASHBOARD_DEBUG=1`."""
        path = STATIC_DIR / "dashboard.html"
        if not path.is_file():
            self._send_json({"error": "não encontrado"}, status=404)
            return
        html = path.read_text(encoding="utf-8")
        if _dashboard_debug_enabled():
            html = html.replace(
                '<body class="view-list">',
                '<body class="view-list debug-logs">',
                1,
            )
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self._send_json({"error": "não encontrado"}, status=404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def notice_from_audit_payload(payload: dict[str, Any]) -> BiddingNotice:
    """Monta BiddingNotice a partir do JSON enviado pela UI."""
    from datetime import datetime

    control = str(payload.get("control_number") or "").strip()
    if not control:
        raise PncpError("control_number é obrigatório para auditar o edital.")
    value = _optional_decimal(payload.get("estimated_value"))
    terms_raw = payload.get("matched_terms") or []
    if isinstance(terms_raw, str):
        terms = tuple(part.strip() for part in terms_raw.split(",") if part.strip())
    elif isinstance(terms_raw, (list, tuple)):
        terms = tuple(str(item).strip() for item in terms_raw if str(item).strip())
    else:
        terms = ()

    def _parse_dt(raw: object) -> datetime | None:
        text = str(raw or "").strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None

    return BiddingNotice(
        control_number=control,
        object_text=str(payload.get("object_text") or "").strip(),
        complementary_info=str(payload.get("complementary_info") or "").strip(),
        estimated_value=value,
        proposal_open_at=_parse_dt(payload.get("proposal_open_at")),
        proposal_close_at=_parse_dt(payload.get("proposal_close_at")),
        status_name=str(payload.get("status_name") or "").strip(),
        modality_name=str(payload.get("modality_name") or "").strip(),
        agency_name=str(payload.get("agency_name") or "").strip(),
        uf=str(payload.get("uf") or "").strip(),
        source_url=str(payload.get("source_url") or "").strip(),
        matched_terms=terms,
    )


def create_handler(
    pncp_client: PncpClient | None = None,
    *,
    mode: DashboardMode | None = None,
    grok_factory: GrokFactory | None = None,
    slack_dispatcher: SlackDispatcher | None = None,
    public_base_url: str | None = None,
) -> type[DashboardHandler]:
    """Factory para injetar PNCP, modo, Grok e Slack (útil em testes)."""

    class BoundHandler(DashboardHandler):
        pass

    BoundHandler.pncp_client = pncp_client
    BoundHandler.dashboard_mode = mode
    BoundHandler.grok_factory = grok_factory
    BoundHandler.slack_dispatcher = slack_dispatcher
    BoundHandler.public_base_url = public_base_url
    return BoundHandler


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    pncp_client: PncpClient | None = None,
    mode: DashboardMode | None = None,
    grok_factory: GrokFactory | None = None,
    slack_dispatcher: SlackDispatcher | None = None,
    public_base_url: str | None = None,
) -> ThreadingHTTPServer:
    resolved = mode or resolve_dashboard_mode()
    handler = create_handler(
        pncp_client,
        mode=resolved,
        grok_factory=grok_factory,
        slack_dispatcher=slack_dispatcher,
        public_base_url=public_base_url,
    )
    server = ThreadingHTTPServer((host, port), handler)
    LOGGER.info(
        "dashboard.listen http://%s:%s pncp_mode=%s",
        host,
        port,
        resolved,
    )
    return server


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,
        force=True,
    )
    args = list(sys.argv[1:] if argv is None else argv)
    host = DEFAULT_HOST
    port = DEFAULT_PORT
    if len(args) >= 1:
        host = args[0]
    if len(args) >= 2:
        port = int(args[1])
    mode = resolve_dashboard_mode()
    server = run_server(host, port, mode=mode)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOGGER.info("dashboard.stop")
    finally:
        server.server_close()
    return 0


# Official Slack entry points for Incoming Webhooks (create app → enable → authorize).
SLACK_APPS_URL = "https://api.slack.com/apps"
SLACK_INCOMING_WEBHOOKS_DOCS = (
    "https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/"
)
# Classic workspace shortcut still used by many orgs to pick a channel + authorize.
SLACK_INCOMING_WEBHOOK_NEW = "https://my.slack.com/services/new/incoming-webhook/"


def integrations_status() -> dict[str, Any]:
    """Resumo seguro das integrações (webhook Slack mascarado)."""
    configured = False
    masked = ""
    status = "ausente"
    detail = "SLACK_WEBHOOK_URL não definida no ambiente."
    try:
        from config.settings import get_settings

        settings = get_settings()
        if settings.slack_webhook_url is not None:
            raw = settings.slack_webhook_url.get_secret_value()
            configured = True
            masked = mask_webhook_url(raw)
            status = "configurado"
            detail = (
                "Webhook carregado de SLACK_WEBHOOK_URL no ambiente "
                "(valor mascarado — nunca exibido por completo)."
            )
    except SettingsError as exc:
        status = "erro"
        detail = str(exc)
    return {
        "ok": True,
        "slack": {
            "configured": configured,
            "status": status,
            "webhook_masked": masked,
            "detail": detail,
            "connect_url": SLACK_APPS_URL,
            "webhook_create_url": SLACK_INCOMING_WEBHOOK_NEW,
            "docs_url": SLACK_INCOMING_WEBHOOKS_DOCS,
            "env_var": "SLACK_WEBHOOK_URL",
            "setup_steps": [
                "Abra Slack Apps e crie (ou selecione) um app.",
                "Em Incoming Webhooks, ative e autorize um canal.",
                "Copie a URL gerada e defina SLACK_WEBHOOK_URL no ambiente/.env.",
                "Reinicie o dashboard — o status passa a Connected (mascarado).",
            ],
        },
        "alert_rules": {
            "margin_threshold_pct": 20,
            "description": (
                "Padrão do auto_scanner: alerta quando margem bruta estimada > 20%. "
                "Preferências da UI (limiar, keywords, UFs, enable) ficam em "
                "localStorage; o worker CLI continua lendo o env."
            ),
            "editable": True,
            "server_default_threshold_pct": 20,
        },
    }


def _pncp_failure_status(exc: BaseException) -> int:
    """Mapeia falha PNCP: 503 rate-limit, 502 rede/upstream, 400 validação local."""
    if isinstance(exc, PncpRateLimitError):
        return 503
    if isinstance(exc, PncpConnectionError):
        return 502
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int) and status_code == 429:
        return 503
    if isinstance(status_code, int) and status_code >= 400:
        # Upstream PNCP recusou / falhou — não mascarar com mocks.
        return 502
    message = str(exc).casefold()
    if "limitou" in message or "429" in message:
        return 503
    if "conexão" in message or "tempo esgotado" in message or "rede" in message:
        return 502
    return 400


def mask_webhook_url(url: str) -> str:
    """Mostra apenas o início/fim do webhook — nunca o segredo completo."""
    text = (url or "").strip()
    if not text:
        return ""
    if len(text) <= 16:
        return text[:4] + "…" + text[-2:]
    return text[:28] + "…" + text[-6:]


def _dashboard_debug_enabled() -> bool:
    flag = (os_env("APEX_DASHBOARD_DEBUG") or "").strip().casefold()
    return flag in ("1", "true", "yes", "on")


def _first(query: dict[str, list[str]], key: str, default: str) -> str:
    values = query.get(key)
    if not values:
        return default
    return values[0]


def _optional_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PncpError("valor numérico inválido.") from exc


def os_env(name: str) -> str | None:
    import os

    return os.getenv(name)


def _guess_type(name: str) -> str:
    lower = name.casefold()
    if lower.endswith(".css"):
        return "text/css; charset=utf-8"
    if lower.endswith(".js"):
        return "application/javascript; charset=utf-8"
    if lower.endswith(".html"):
        return "text/html; charset=utf-8"
    if lower.endswith(".json"):
        return "application/json; charset=utf-8"
    return "application/octet-stream"


if __name__ == "__main__":
    raise SystemExit(main())
