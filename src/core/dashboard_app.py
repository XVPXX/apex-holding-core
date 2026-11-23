"""Servidor HTTP do dashboard de licitações (stdlib, sem framework paralelo)."""

from __future__ import annotations

import hmac
import json
import logging
import os
import sys
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

from config.settings import SettingsError
from src.modules.bidding.analyzer import (
    audit_edital_margin,
    merge_audit_with_local,
)
from src.modules.bidding.dashboard import (
    DashboardMode,
    decode_control_path_segment,
    load_dashboard,
    load_notice_detail,
    load_notice_quotes,
    parse_dashboard_filters,
    resolve_dashboard_mode,
)
from src.modules.bidding.edital_copilot import process_edital_analysis
from src.modules.bidding.db_cache import BiddingDbCache, cache_ttl_days
from src.modules.bidding.market_matcher import (
    arbitration_from_audit,
    build_arbitration_panel,
    panel_to_dict,
)
from src.modules.bidding.mg_municipalities import municipalities_for_uf
from src.modules.bidding.pipeline_kanban import (
    DEFAULT_PIPELINE_STAGE,
    PIPELINE_STAGES,
    normalize_pipeline_stage,
)
from src.modules.bidding.pncp_client import (
    BiddingNotice,
    PncpClient,
    PncpConnectionError,
    parse_control_number,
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
    """Rotas: `/`, `/analise`, `/bidding/<id>`, `/api/bids`, `/api/analise/process`, `/api/audit`."""

    pncp_client: PncpClient | None = None
    dashboard_mode: DashboardMode | None = None
    grok_factory: GrokFactory | None = None
    slack_dispatcher: SlackDispatcher | None = None
    public_base_url: str | None = None
    auth_token: str | None = None
    protocol_version = "HTTP/1.1"

    def _authorized(self) -> bool:
        expected = getattr(self, "auth_token", None) or ""
        if not expected:
            return True
        header = (self.headers.get("X-Apex-Token") or "").strip()
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            header = auth[7:].strip() or header
        cookie = self.headers.get("Cookie") or ""
        cookie_token = ""
        for part in cookie.split(";"):
            piece = part.strip()
            if piece.startswith("apex_token="):
                cookie_token = piece.split("=", 1)[1].strip()
        candidate = header or cookie_token
        if not candidate:
            return False
        try:
            return hmac.compare_digest(candidate, expected)
        except Exception:
            return False

    def _reject_unauthorized(self, path: str) -> None:
        if path.startswith("/api/"):
            self._send_json(
                {"ok": False, "error": "token ausente ou inválido"},
                status=401,
            )
            return
        body = (
            "<!DOCTYPE html><html lang='pt-BR'><head><meta charset='utf-8'>"
            "<title>Acesso · Apex</title></head><body>"
            "<form method='post' action='/api/session'>"
            "<label>Token de acesso <input name='token' type='password' required></label>"
            "<button type='submit'>Entrar</button></form></body></html>"
        ).encode("utf-8")
        self.send_response(401)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if not self._authorized():
            self._reject_unauthorized(path)
            return
        try:
            if path == "/" or path in ("/analise", "/copiloto"):
                self._send_dashboard_html()
                return
            if path.startswith("/proposta/"):
                self._handle_proposal(path[len("/proposta/") :])
                return
            if path.startswith("/planilha/"):
                self._handle_cost_sheet(path[len("/planilha/") :])
                return
            if path == "/api/offer-sheet":
                self._handle_offer_sheet_get(parse_qs(parsed.query))
                return
            if path == "/api/export/favorites.csv":
                self._send_csv("favoritas.csv", "favorites")
                return
            if path == "/api/export/pipeline.csv":
                self._send_csv("pipeline.csv", "pipeline")
                return
            if path == "/api/suppliers":
                self._handle_suppliers_get()
                return
            if path == "/api/compliance":
                self._handle_compliance_get()
                return
            if path == "/api/compliance/file":
                self._handle_compliance_file(parse_qs(parsed.query))
                return
            if path == "/api/sync/status":
                from src.modules.bidding.ops_desk import read_sync_status

                self._send_json({"ok": True, "sync": read_sync_status()})
                return
            if path.startswith("/bidding/"):
                # Página de detalhe — o id é resolvido no cliente via /api/bids/<id>
                control = decode_control_path_segment(path[len("/bidding/") :])
                if not control:
                    self._send_json({"error": "control_number ausente"}, status=400)
                    return
                self._send_file(STATIC_DIR / "detail.html", "text/html; charset=utf-8")
                return
            if path == "/api/profile":
                self._handle_profile_get()
                return
            if path == "/api/supplier-quotes":
                self._handle_supplier_quotes_get(parse_qs(parsed.query))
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
                self._handle_cache_overview(parse_qs(parsed.query))
                return
            if path == "/api/geo/municipalities":
                self._handle_municipalities(parse_qs(parsed.query))
                return
            if path == "/api/favorites":
                self._handle_favorites_list()
                return
            if path == "/api/pipeline":
                self._handle_pipeline_list()
                return
            if path == "/api/bids":
                self._handle_bids(parse_qs(parsed.query))
                return
            if path.startswith("/api/bids/"):
                rest = path[len("/api/bids/") :].rstrip("/")
                query = parse_qs(parsed.query)
                # Fetch parcial: cotações de mercado em background.
                if rest.endswith("/quotes"):
                    control_raw = rest[: -len("/quotes")].rstrip("/")
                    control = decode_control_path_segment(control_raw)
                    self._handle_bid_quotes(control, query)
                    return
                if rest.endswith("/files"):
                    control_raw = rest[: -len("/files")].rstrip("/")
                    control = decode_control_path_segment(control_raw)
                    self._handle_bid_files(control)
                    return
                control = decode_control_path_segment(rest)
                self._handle_bid_detail(control, query)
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
        if path != "/api/session" and not self._authorized():
            self._reject_unauthorized(path)
            return
        try:
            if path == "/api/session":
                self._handle_session()
                return
            if path == "/api/profile":
                self._handle_profile_save()
                return
            if path == "/api/supplier-quotes":
                self._handle_supplier_quote_save()
                return
            if path == "/api/spec-check":
                self._handle_spec_check()
                return
            if path == "/api/suppliers":
                self._handle_supplier_save()
                return
            if path == "/api/compliance":
                self._handle_compliance_save()
                return
            if path == "/api/compliance/file":
                self._handle_compliance_upload()
                return
            if path == "/api/deadlines/alert":
                self._handle_deadline_alert()
                return
            if path == "/api/offer-sheet":
                self._handle_offer_sheet_save()
                return
            if path == "/api/analise/process":
                self._handle_analise_process()
                return
            if path == "/api/audit":
                self._handle_audit()
                return
            if path == "/api/dispatch":
                self._handle_dispatch()
                return
            if path == "/api/favorites":
                self._handle_favorites_write()
                return
            if path == "/api/favorites/migrate":
                self._handle_favorites_migrate()
                return
            if path == "/api/pipeline":
                self._handle_pipeline_write()
                return
            if path == "/api/pipeline/migrate":
                self._handle_pipeline_migrate()
                return
            if path == "/api/cache/purge":
                self._handle_cache_purge()
                return
            self._send_json({"error": "não encontrado"}, status=404)
        except PncpError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # pragma: no cover - guardrail
            LOGGER.exception("dashboard.post_failed path=%s", path)
            self._send_json({"ok": False, "error": f"falha interna: {exc}"}, status=500)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if not self._authorized():
            self._reject_unauthorized(path)
            return
        query = parse_qs(parsed.query)
        try:
            if path == "/api/favorites":
                control = (_first(query, "control_number", "") or "").strip()
                if not control:
                    payload = self._read_json_body_optional()
                    control = str(payload.get("control_number") or "").strip()
                if not control:
                    self._send_json(
                        {"ok": False, "error": "control_number ausente"}, status=400
                    )
                    return
                cache = BiddingDbCache()
                removed = cache.remove_favorite(control)
                self._send_json(
                    {
                        "ok": True,
                        "removed": removed,
                        "control_number": control,
                        "items": cache.list_favorites(),
                    }
                )
                return
            if path == "/api/favorites/all":
                cache = BiddingDbCache()
                cleared = cache.clear_favorites()
                self._send_json({"ok": True, "cleared": cleared, "items": []})
                return
            if path == "/api/pipeline":
                control = (_first(query, "control_number", "") or "").strip()
                if not control:
                    payload = self._read_json_body_optional()
                    control = str(payload.get("control_number") or "").strip()
                if not control:
                    self._send_json(
                        {"ok": False, "error": "control_number ausente"}, status=400
                    )
                    return
                cache = BiddingDbCache()
                removed = cache.remove_pipeline_card(control)
                self._send_json(
                    {
                        "ok": True,
                        "removed": removed,
                        "control_number": control,
                        "items": cache.list_pipeline(),
                    }
                )
                return
            self._send_json({"error": "não encontrado"}, status=404)
        except Exception as exc:  # pragma: no cover
            LOGGER.exception("dashboard.delete_failed path=%s", path)
            self._send_json({"ok": False, "error": f"falha interna: {exc}"}, status=500)

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if not self._authorized():
            self._reject_unauthorized(path)
            return
        try:
            if path == "/api/pipeline":
                self._handle_pipeline_move()
                return
            self._send_json({"error": "não encontrado"}, status=404)
        except PncpError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
        except Exception as exc:  # pragma: no cover
            LOGGER.exception("dashboard.patch_failed path=%s", path)
            self._send_json({"ok": False, "error": f"falha interna: {exc}"}, status=500)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        LOGGER.info("%s - %s", self.address_string(), format % args)

    def _handle_profile_get(self) -> None:
        from src.modules.bidding.company_profile import load_active_profile

        self._send_json({"ok": True, "profile": load_active_profile()})

    def _handle_profile_save(self) -> None:
        from src.modules.bidding.company_profile import save_active_profile

        payload = self._read_json_body()
        profile = save_active_profile(payload.get("profile") or payload)
        self._send_json({"ok": True, "profile": profile})

    def _handle_supplier_quotes_get(self, query: dict[str, list[str]]) -> None:
        from src.modules.bidding.company_profile import list_supplier_quotes

        control = (_first(query, "control_number", "") or "").strip()
        if not control:
            self._send_json({"ok": False, "error": "control_number ausente"}, status=400)
            return
        from src.modules.bidding.company_profile import best_quotes_for_margin
        from src.modules.bidding.ops_desk import notice_doc_block

        history = list_supplier_quotes(control)
        best = best_quotes_for_margin(control)
        self._send_json(
            {
                "ok": True,
                "control_number": control,
                "items": history,
                "best": best,
                "docs": notice_doc_block(),
            }
        )

    def _handle_spec_check(self) -> None:
        from src.modules.bidding.spec_match import (
            choose_compatible_price,
            evaluate_offer,
            gap_note,
            is_equipment_spec,
            parse_requirements,
            query_from_requirements,
            requirements_as_dicts,
        )

        payload = self._read_json_body()
        description = str(payload.get("description") or "")
        grok = None
        if (os.getenv("XAI_API_KEY") or "").strip():
            try:
                grok = self._build_grok()
            except Exception:
                grok = None
        requirements = parse_requirements(description, grok_client=grok)
        raw_candidates = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
        verdicts = []
        for candidate in raw_candidates:
            if not isinstance(candidate, dict):
                continue
            body = " ".join(
                str(candidate.get(key) or "") for key in ("title", "specs", "snippet")
            )
            verdict = evaluate_offer(body, requirements)
            verdict["title"] = str(candidate.get("title") or "")
            verdicts.append(verdict)
        winner, note = (
            choose_compatible_price(raw_candidates, requirements)
            if raw_candidates
            else (None, gap_note(requirements, []))
        )
        if not is_equipment_spec(requirements):
            note = ""
        self._send_json(
            {
                "ok": True,
                "equipment": is_equipment_spec(requirements),
                "requirements": requirements_as_dicts(requirements),
                "query": query_from_requirements(requirements) if is_equipment_spec(requirements) else "",
                "candidates": verdicts,
                "summary": note,
                "compatible_price": None if winner is None else winner.get("price"),
            }
        )

    def _handle_supplier_quote_save(self) -> None:
        from src.modules.bidding.company_profile import save_supplier_quote

        payload = self._read_json_body()
        try:
            saved = save_supplier_quote(payload)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        self._send_json({"ok": True, "quote": saved})

    def _handle_suppliers_get(self) -> None:
        from src.modules.bidding.company_profile import list_suppliers

        self._send_json({"ok": True, "items": list_suppliers()})

    def _handle_supplier_save(self) -> None:
        from src.modules.bidding.company_profile import save_supplier

        try:
            saved = save_supplier(self._read_json_body())
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        self._send_json({"ok": True, "supplier": saved})

    def _handle_compliance_get(self) -> None:
        from src.modules.bidding.ops_desk import list_compliance

        self._send_json({"ok": True, "items": list_compliance()})

    def _handle_compliance_save(self) -> None:
        from src.modules.bidding.ops_desk import save_compliance

        try:
            saved = save_compliance(self._read_json_body())
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        self._send_json({"ok": True, "document": saved})

    def _handle_compliance_upload(self) -> None:
        import base64

        from src.modules.bidding.ops_desk import store_compliance_file

        payload = self._read_json_body()
        code = str(payload.get("code") or "").strip()
        filename = str(payload.get("filename") or "documento.pdf").strip()
        raw = str(payload.get("content_base64") or "")
        if "," in raw and raw.lower().startswith("data:"):
            raw = raw.split(",", 1)[1]
        try:
            content = base64.b64decode(raw, validate=True)
            saved = store_compliance_file(code, filename, content)
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        except Exception as exc:
            self._send_json({"ok": False, "error": f"falha ao gravar arquivo: {exc}"}, status=400)
            return
        self._send_json({"ok": True, "document": saved})

    def _handle_compliance_file(self, query: dict[str, list[str]]) -> None:
        from src.modules.bidding.ops_desk import compliance_file_path

        code = (_first(query, "code", "") or "").strip()
        found = compliance_file_path(code)
        if found is None:
            self._send_json({"ok": False, "error": "arquivo não encontrado"}, status=404)
            return
        path, content_type = found
        self._send_file(path, content_type)

    def _handle_deadline_alert(self) -> None:
        from src.modules.bidding.ops_desk import deadline_warnings
        from src.modules.bidding.slack_notifier import dispatch_opportunity_to_slack
        from src.modules.bidding.pncp_client import BiddingNotice

        warnings = deadline_warnings()
        if not warnings:
            self._send_json({"ok": True, "notified": False, "message": "Nenhum prazo crítico."})
            return
        lines = [
            f"{row['control_number']} · {row['label']} {row['date']} ({row['status']})"
            for row in warnings
        ]
        notice = BiddingNotice(
            control_number=warnings[0]["control_number"],
            object_text="Prazos do pipeline:\n" + "\n".join(lines),
        )
        result = dispatch_opportunity_to_slack(notice)
        status = 200 if result.ok else 503
        self._send_json(
            {"ok": result.ok, "notified": result.notified, "error": result.error, "count": len(warnings)},
            status=status,
        )

    def _handle_proposal(self, raw: str) -> None:
        from src.modules.bidding.dashboard import decode_control_path_segment
        from src.modules.bidding.ops_desk import render_proposal_html

        control = decode_control_path_segment(raw)
        html = render_proposal_html(control).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)

    def _handle_cost_sheet(self, raw: str) -> None:
        from src.modules.bidding.dashboard import decode_control_path_segment
        from src.modules.bidding.ops_desk import render_cost_sheet_html

        control = decode_control_path_segment(raw)
        html = render_cost_sheet_html(control).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)

    def _handle_offer_sheet_get(self, query: dict[str, list[str]]) -> None:
        from src.modules.bidding.company_profile import get_offer_sheet

        control = (_first(query, "control_number", "") or "").strip()
        self._send_json({"ok": True, "sheet": get_offer_sheet(control)})

    def _handle_offer_sheet_save(self) -> None:
        from src.modules.bidding.company_profile import save_offer_sheet

        try:
            saved = save_offer_sheet(self._read_json_body())
        except ValueError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return
        self._send_json({"ok": True, "sheet": saved})

    def _send_csv(self, filename: str, kind: str) -> None:
        from src.modules.bidding.ops_desk import favorites_csv, pipeline_csv

        body = (favorites_csv() if kind == "favorites" else pipeline_csv()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_session(self) -> None:
        expected = getattr(self, "auth_token", None) or ""
        token = ""
        content_type = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in content_type:
            token = str(self._read_json_body().get("token") or "")
        else:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            form = parse_qs(raw)
            token = (form.get("token") or [""])[0]
        if not expected or not hmac.compare_digest(token.strip(), expected):
            self._send_json({"ok": False, "error": "token inválido"}, status=401)
            return
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header(
            "Set-Cookie",
            f"apex_token={token.strip()}; HttpOnly; SameSite=Lax; Path=/",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_integrations(self) -> None:
        """Status de integrações (Slack mascarado — nunca expõe o segredo completo)."""
        self._send_json(integrations_status())

    def _handle_cache_overview(self, query: dict[str, list[str]] | None = None) -> None:
        """KPIs do SQLite para o Dashboard home (sem hit PNCP)."""
        params = query or {}
        interests_raw = (
            _first(params, "interests", "")
            or _first(params, "interest", "")
            or _first(params, "chips", "")
        )
        interests = [
            part.strip()
            for part in interests_raw.replace(";", ",").split(",")
            if part.strip()
        ]
        max_value = (
            _first(params, "max_value", "")
            or _first(params, "capital_max", "")
            or ""
        ).strip() or None
        min_value = (
            _first(params, "min_value", "")
            or _first(params, "capital_min", "")
            or ""
        ).strip() or None
        offer_kind = (
            _first(params, "offer_kind", "")
            or _first(params, "kind", "")
            or "all"
        ).strip().casefold() or "all"
        modality = (
            _first(params, "modality", "")
            or _first(params, "modalidade", "")
            or "all"
        ).strip().casefold() or "all"
        uf = (
            _first(params, "uf", "")
            or _first(params, "home_uf", "")
            or ""
        ).strip().upper() or None
        try:
            cache = BiddingDbCache()
            payload = cache.overview(
                interests=interests or None,
                max_value=max_value,
                min_value=min_value,
                uf=uf,
                offer_kind=offer_kind,
                modality=modality,
            )
            payload["ok"] = True
            payload["source"] = "sqlite"
            try:
                from src.modules.bidding.ops_desk import (
                    compliance_warnings,
                    deadline_warnings,
                    read_sync_status,
                )

                payload["compliance_warnings"] = compliance_warnings()
                payload["deadline_warnings"] = deadline_warnings()
                payload["sync_status"] = read_sync_status()
            except Exception:
                LOGGER.debug("dashboard.ops_overview_skip", exc_info=True)
            self._send_json(payload)
        except Exception as exc:  # pragma: no cover - soft degrade
            LOGGER.warning("dashboard.cache_overview_failed error=%s", exc)
            self._send_json(
                {
                    "ok": True,
                    "source": "sqlite",
                    "total_count": 0,
                    "active_count": 0,
                    "relevant_active_count": 0,
                    "uf_count": 0,
                    "municipality_count": 0,
                    "available_ufs": [],
                    "available_municipalities": [],
                    "estimated_pipeline_value": "0.00",
                    "active_pipeline_value": "0.00",
                    "last_sync": None,
                    "highlights": [],
                    "closing_today_count": 0,
                    "closing_tomorrow_count": 0,
                    "propostas_pendentes_count": 0,
                    "interests": interests,
                    "max_value": max_value,
                    "uf": uf,
                    "fallback_reason": str(exc),
                }
            )

    def _handle_municipalities(self, query: dict[str, list[str]]) -> None:
        """Autocomplete: MG=853; demais UFs=chunk IBGE on-demand (+ cache)."""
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

    def _handle_favorites_list(self) -> None:
        cache = BiddingDbCache()
        items = cache.list_favorites()
        self._send_json(
            {
                "ok": True,
                "source": "sqlite",
                "count": len(items),
                "items": items,
                "controls": [row["control_number"] for row in items],
            }
        )

    def _handle_favorites_write(self) -> None:
        payload = self._read_json_body()
        control = str(payload.get("control_number") or "").strip()
        if not control:
            self._send_json(
                {"ok": False, "error": "control_number é obrigatório"}, status=400
            )
            return
        cache = BiddingDbCache()
        action = str(payload.get("action") or "add").strip().casefold()
        if action in ("remove", "delete", "del"):
            removed = cache.remove_favorite(control)
            self._send_json(
                {
                    "ok": True,
                    "action": "remove",
                    "removed": removed,
                    "control_number": control,
                    "items": cache.list_favorites(),
                }
            )
            return
        item = cache.add_favorite(control, meta=payload)
        self._send_json(
            {
                "ok": True,
                "action": "add",
                "item": item,
                "control_number": control,
                "items": cache.list_favorites(),
            }
        )

    def _handle_favorites_migrate(self) -> None:
        payload = self._read_json_body()
        raw_items = payload.get("items") or payload.get("favorites") or []
        if isinstance(raw_items, dict):
            # {control: meta} or list of controls under "controls"
            items = []
            for key, value in raw_items.items():
                if isinstance(value, dict):
                    entry = dict(value)
                    entry.setdefault("control_number", key)
                    items.append(entry)
                else:
                    items.append({"control_number": key})
        elif isinstance(raw_items, list):
            items = []
            for entry in raw_items:
                if isinstance(entry, str):
                    items.append({"control_number": entry})
                elif isinstance(entry, dict):
                    items.append(entry)
        else:
            items = []
        controls = payload.get("controls") or []
        if isinstance(controls, list):
            for control in controls:
                text = str(control or "").strip()
                if text and not any(
                    str(i.get("control_number") or "") == text for i in items if isinstance(i, dict)
                ):
                    items.append({"control_number": text})
        cache = BiddingDbCache()
        written = cache.migrate_favorites(items)
        self._send_json(
            {
                "ok": True,
                "migrated": written,
                "count": len(cache.list_favorites()),
                "items": cache.list_favorites(),
            }
        )

    def _handle_pipeline_list(self) -> None:
        cache = BiddingDbCache()
        items = cache.list_pipeline()
        by_stage: dict[str, list[dict[str, Any]]] = {s: [] for s in PIPELINE_STAGES}
        for entry in items.values():
            stage = normalize_pipeline_stage(str(entry.get("stage") or ""))
            by_stage.setdefault(stage, []).append(entry)
        self._send_json(
            {
                "ok": True,
                "source": "sqlite",
                "count": len(items),
                "items": items,
                "stages": list(PIPELINE_STAGES),
                "by_stage": by_stage,
            }
        )

    def _handle_pipeline_write(self) -> None:
        payload = self._read_json_body()
        control = str(payload.get("control_number") or "").strip()
        if not control:
            self._send_json(
                {"ok": False, "error": "control_number é obrigatório"}, status=400
            )
            return
        cache = BiddingDbCache()
        action = str(payload.get("action") or "upsert").strip().casefold()
        if action in ("remove", "delete", "del"):
            removed = cache.remove_pipeline_card(control)
            self._send_json(
                {
                    "ok": True,
                    "action": "remove",
                    "removed": removed,
                    "control_number": control,
                    "items": cache.list_pipeline(),
                }
            )
            return
        stage = str(payload.get("stage") or DEFAULT_PIPELINE_STAGE)
        position = payload.get("position")
        pos = int(position) if position is not None and str(position).strip() != "" else None
        item = cache.upsert_pipeline_card(
            control,
            stage=stage,
            meta=payload,
            position=pos,
        )
        self._send_json(
            {
                "ok": True,
                "action": "upsert",
                "item": item,
                "control_number": control,
                "items": cache.list_pipeline(),
            }
        )

    def _handle_pipeline_move(self) -> None:
        payload = self._read_json_body()
        control = str(payload.get("control_number") or "").strip()
        stage = str(payload.get("stage") or "").strip()
        if not control or not stage:
            self._send_json(
                {"ok": False, "error": "control_number e stage são obrigatórios"},
                status=400,
            )
            return
        cache = BiddingDbCache()
        position = payload.get("position")
        pos = int(position) if position is not None and str(position).strip() != "" else None
        item = cache.move_pipeline_card(control, stage, position=pos)
        if item is None:
            # Auto-create then move if missing
            item = cache.upsert_pipeline_card(
                control, stage=stage, meta=payload, position=pos
            )
        self._send_json(
            {
                "ok": True,
                "action": "move",
                "item": item,
                "control_number": control,
                "items": cache.list_pipeline(),
            }
        )

    def _handle_pipeline_migrate(self) -> None:
        payload = self._read_json_body()
        cards = payload.get("items") or payload.get("pipeline") or payload.get("cards") or {}
        cache = BiddingDbCache()
        written = cache.migrate_pipeline(cards if isinstance(cards, (dict, list)) else {})
        self._send_json(
            {
                "ok": True,
                "migrated": written,
                "count": len(cache.list_pipeline()),
                "items": cache.list_pipeline(),
            }
        )

    def _handle_cache_purge(self) -> None:
        payload = self._read_json_body_optional()
        ttl = payload.get("ttl_days") if isinstance(payload, dict) else None
        cache = BiddingDbCache()
        result = cache.purge_expired_notices(
            ttl_days=int(ttl) if ttl is not None else None
        )
        result["ok"] = True
        result["cache_ttl_days"] = cache_ttl_days()
        self._send_json(result)

    def _handle_bids(self, query: dict[str, list[str]]) -> None:
        # Data Inicial / Data Final vazias por padrão — filtro em memória só se
        # o usuário enviar datas explícitas (sem forçar +60d).
        # Multi-UF: `ufs=MG,SP` ou múltiplos `uf=`; vazio / BR = nacional.
        uf_raw = _first(query, "uf", "")
        ufs_raw = _first(query, "ufs", "")
        if ufs_raw and not uf_raw:
            uf_raw = ufs_raw
        elif ufs_raw and uf_raw:
            uf_raw = f"{uf_raw},{ufs_raw}"
        interests_raw = (
            _first(query, "interests", "")
            or _first(query, "interest", "")
            or _first(query, "chips", "")
            or ""
        )
        filters = parse_dashboard_filters(
            data_inicial=_first(query, "data_inicial", ""),
            data_final=_first(query, "data_final", ""),
            search=_first(query, "search", ""),
            status=_first(query, "status", "active"),
            uf=uf_raw,
            municipality=_first(query, "municipality", "")
            or _first(query, "municipio", ""),
            it_only=_first(query, "it_only", "0"),
            tamanho_pagina=_first(query, "tamanho_pagina", "10"),
            min_value=_first(query, "min_value", ""),
            max_value=_first(query, "max_value", ""),
            sort=_first(query, "sort", "close_asc"),
            offer_kind=_first(query, "offer_kind", "")
            or _first(query, "kind", "")
            or "all",
            modality=_first(query, "modality", "")
            or _first(query, "modalidade", "")
            or _first(query, "codigo_modalidade", "")
            or "all",
            interests=interests_raw,
            registro_preco=_first(query, "registro_preco", "")
            or _first(query, "srp", "")
            or "0",
        )
        mode_param = _first(query, "mode", "")
        mode = self.dashboard_mode
        if mode_param:
            mode = resolve_dashboard_mode(mode_param)
        force_live_raw = (
            _first(query, "live", "")
            or _first(query, "force_live", "")
            or ""
        ).strip().casefold()
        force_live = force_live_raw in {"1", "true", "yes", "on", "live"}
        result = load_dashboard(
            filters,
            pncp_client=self.pncp_client,
            mode=mode,
            grok_client=self._optional_grok(),
            force_live=force_live,
            prefer_sqlite=not force_live,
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
        enrich_raw = (_first(query, "enrich", "") or "").strip().casefold()
        fetch_official = enrich_raw in {"1", "true", "yes", "on", "enrich"}
        # Pintura rápida offline-first: só SQLite/índice (quotes em /quotes).
        # ``live=1`` ou ``enrich=1`` libera consulta PNCP.
        live_param = (_first(query, "live", "") or "").strip().casefold()
        local_only = live_param not in {"1", "true", "yes", "on"} and not fetch_official
        # Edital PNCP real: a primeira pintura já traz /itens (quantidade e unitário).
        if parse_control_number(control) is not None and live_param not in {"0", "local", "cache"}:
            fetch_official = True
            local_only = False
        quotes_param = (_first(query, "quotes", "") or "").strip().casefold()
        skip_quotes = quotes_param not in {"1", "true", "full", "yes", "on"}
        try:
            detail = load_notice_detail(
                control,
                pncp_client=self.pncp_client,
                mode=mode,
                data_inicial=_first(query, "data_inicial", "") or None,
                data_final=_first(query, "data_final", "") or None,
                grok_client=self._optional_grok(),
                fetch_official_items=fetch_official,
                skip_market_quotes=skip_quotes,
                local_only=local_only,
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
        body = detail.model_dump(mode="json")
        body["enriched"] = fetch_official
        self._send_json(body)

    def _handle_bid_quotes(self, control: str, query: dict[str, list[str]]) -> None:
        """Fetch parcial local: cotações de mercado + margem (sem PNCP)."""
        if not control:
            self._send_json({"error": "control_number ausente"}, status=400)
            return
        mode_param = _first(query, "mode", "")
        mode = self.dashboard_mode
        if mode_param:
            mode = resolve_dashboard_mode(mode_param)
        try:
            payload = load_notice_quotes(
                control,
                pncp_client=None,
                mode=mode,
                data_inicial=_first(query, "data_inicial", "") or None,
                data_final=_first(query, "data_final", "") or None,
                grok_client=self._optional_grok(),
            )
        except PncpError as exc:
            message = str(exc)
            status = 404 if "não encontrado" in message.casefold() else 400
            self._send_json(
                {"error": message, "ok": False, "source": "local"},
                status=status,
            )
            return
        self._send_json(payload)

    def _handle_bid_files(self, control: str) -> None:
        """Anexos oficiais do PNCP. Falha de rede devolve lista vazia."""
        if not control:
            self._send_json({"error": "control_number ausente"}, status=400)
            return
        try:
            client = self.pncp_client or PncpClient(use_cache=True)
            attachments = client.consultar_arquivos(control)
        except Exception as exc:
            LOGGER.info("files.soft_fail control=%s error=%s", control, exc)
            self._send_json({"ok": True, "items": [], "error": str(exc)})
            return
        items = [
            {
                "title": getattr(row, "title", "") or "Anexo",
                "url": getattr(row, "url", "") or "",
                "document_type": getattr(row, "document_type", "") or "",
                "sequence": getattr(row, "sequence", None),
            }
            for row in attachments or []
        ]
        self._send_json({"ok": True, "items": items})

    def _handle_analise_process(self) -> None:
        """Copiloto Tático: link/ID PNCP → compra + anexos + arbitragem + Grok."""
        payload = self._read_json_body()
        raw = str(
            payload.get("input")
            or payload.get("q")
            or payload.get("url")
            or payload.get("control_number")
            or ""
        ).strip()
        if not raw:
            raise PncpError(
                "Informe o link do PNCP ou o ID da contratação no campo input."
            )
        run_grok = payload.get("run_grok", True)
        if isinstance(run_grok, str):
            run_grok = run_grok.strip().casefold() not in ("0", "false", "no", "off")
        else:
            run_grok = bool(run_grok)

        grok: GrokClient | None = None
        if run_grok:
            try:
                grok = self._build_grok()
            except SettingsError as exc:
                # Pipeline segue com arbitragem local; front mostra o aviso.
                LOGGER.info("analise.grok_unavailable error=%s", exc)
                grok = None

        result = process_edital_analysis(
            raw,
            pncp_client=self.pncp_client or PncpClient(use_cache=True),
            grok_client=grok,
            run_grok=run_grok,
        )
        body = result.to_api_dict()
        if run_grok and grok is None and not body.get("grok_error"):
            body["grok_error"] = (
                "XAI_API_KEY não configurada — dossiê com arbitragem local."
            )
        self._send_json(body)

    def _handle_audit(self) -> None:
        """Analisar Margem: cache Grok → dossiê local → PNCP só se pedido.

        Sem ``XAI_API_KEY`` responde 503 (sem SIM silencioso).
        ``prefer_local`` (padrão) evita falha síncrona de conexão com o PNCP.
        """
        payload = self._read_json_body()
        notice = notice_from_audit_payload(payload)
        market = _optional_decimal(payload.get("market_estimate"))
        force_raw = payload.get("force_refresh")
        force_refresh = force_raw is True or str(force_raw or "").strip().casefold() in {
            "1",
            "true",
            "yes",
            "on",
        }
        cache_only_raw = payload.get("cache_only")
        cache_only = cache_only_raw is True or str(
            cache_only_raw or ""
        ).strip().casefold() in {"1", "true", "yes", "on"}
        prefer_local = bool(payload.get("prefer_local", True))

        if not force_refresh:
            try:
                cached = BiddingDbCache().get_grok_audit(notice.control_number)
            except Exception as exc:  # pragma: no cover
                LOGGER.debug("audit.cache_read_failed error=%s", exc)
                cached = None
            if cached and cached.get("ok") is not False:
                cached["from_cache"] = True
                self._send_json(cached, status=200)
                return
            if cache_only:
                self._send_json(
                    {
                        "ok": False,
                        "cache_miss": True,
                        "from_cache": False,
                        "control_number": notice.control_number,
                        "error": "Nenhuma auditoria Grok em cache para este edital.",
                    },
                    status=200,
                )
                return

        try:
            client = self._build_grok()
        except SettingsError as exc:
            self._send_json(
                {
                    "ok": False,
                    "error": str(exc),
                    "control_number": notice.control_number,
                    "hint": "Defina XAI_API_KEY no ambiente — sem SIM silencioso.",
                },
                status=503,
            )
            return

        local_panel = None
        local_margin = None
        local_cost = market
        local_viability = ""
        arb_summary = ""
        pdf_text = str(payload.get("pdf_text") or "").strip()
        pdf_title = str(payload.get("pdf_attachment_title") or "").strip()
        pdf_analyzed = bool(payload.get("pdf_analyzed")) and bool(pdf_text)
        pdf_error = str(payload.get("pdf_error") or "").strip() or None
        official_items = None
        dossier_source = "payload"
        skip_cogs = False

        try:
            from src.modules.bidding.arbitrage_engine import (
                classify_object_nature,
                nature_skips_goods_cogs,
            )
            from src.modules.bidding.pncp_client import PncpLotItem

            nature = classify_object_nature(
                notice.object_text,
                modality_name=notice.modality_name or "",
                complementary_info=notice.complementary_info or "",
            )
            skip_cogs = nature_skips_goods_cogs(nature)
            cache = BiddingDbCache()
            cached_notice = cache.get_by_control(notice.control_number)
            if cached_notice is not None:
                updates = {}
                if not (notice.object_text or "").strip() and cached_notice.object_text:
                    updates["object_text"] = cached_notice.object_text
                if not (notice.agency_name or "").strip() and cached_notice.agency_name:
                    updates["agency_name"] = cached_notice.agency_name
                if not (notice.uf or "").strip() and cached_notice.uf:
                    updates["uf"] = cached_notice.uf
                if notice.estimated_value is None and cached_notice.estimated_value is not None:
                    updates["estimated_value"] = cached_notice.estimated_value
                if updates:
                    notice = notice.model_copy(update=updates)
            dossier = cache.get_edital_dossier(notice.control_number)
            if dossier:
                dossier_source = "sqlite"
                if not pdf_text and dossier.get("pdf_text"):
                    pdf_text = str(dossier["pdf_text"])
                    pdf_title = str(dossier.get("pdf_attachment_title") or pdf_title)
                    pdf_analyzed = bool(dossier.get("pdf_analyzed")) and bool(pdf_text)
                    pdf_error = dossier.get("pdf_error")
                raw_items = dossier.get("official_items") or []
                if isinstance(raw_items, list) and raw_items:
                    try:
                        official_items = [
                            PncpLotItem.model_validate(row)
                            for row in raw_items
                            if isinstance(row, dict)
                        ]
                    except Exception as exc:  # pragma: no cover
                        LOGGER.debug("audit.dossier_items_invalid error=%s", exc)
        except Exception as exc:  # pragma: no cover
            LOGGER.debug("audit.local_dossier_skip error=%s", exc)

        if not prefer_local and not skip_cogs:
            try:
                from src.modules.bidding.pncp_client import parse_control_number

                parsed = parse_control_number(notice.control_number)
                if parsed is not None:
                    client_pncp = self.pncp_client or PncpClient(use_cache=True)
                    if official_items is None:
                        try:
                            official_items = client_pncp.consultar_itens(
                                notice.control_number
                            )
                        except (PncpConnectionError, PncpRateLimitError, PncpError) as exc:
                            LOGGER.info("audit.itens_pncp_soft_fail error=%s", exc)
                    if not pdf_text:
                        try:
                            from src.modules.bidding.pdf_ingest import ingest_reference_pdf

                            attachments = client_pncp.consultar_arquivos(
                                notice.control_number
                            )
                            pdf_result = ingest_reference_pdf(
                                attachments,
                                session=getattr(client_pncp, "_session", None),
                            )
                            if pdf_result.analyzed:
                                pdf_analyzed = True
                                pdf_text = pdf_result.text
                                pdf_title = pdf_result.attachment_title
                                pdf_error = None
                                dossier_source = "live"
                            else:
                                pdf_error = pdf_result.error
                        except (PncpConnectionError, PncpRateLimitError, PncpError) as exc:
                            LOGGER.info("audit.pdf_pncp_soft_fail error=%s", exc)
                            if pdf_error is None:
                                pdf_error = "PNCP indisponível — usando só dados locais."
            except Exception as exc:  # pragma: no cover
                LOGGER.debug("audit.pncp_skip error=%s", exc)

        try:
            local_panel = build_arbitration_panel(
                notice,
                market_estimate=market,
                official_items=None if skip_cogs else official_items,
            )
            local_margin = local_panel.estimated_gross_margin_pct
            local_cost = local_panel.estimated_acquisition_cost or market
            local_viability = str(local_panel.viability or "")
            line_bits = []
            for line in (local_panel.line_items or [])[:8]:
                name = getattr(line, "official_description", None) or getattr(
                    line, "product_key", "item"
                )
                line_bits.append(f"{name}: margem={getattr(line, 'margin_pct', None)}")
            arb_summary = (
                f"viabilidade={local_panel.viability_label}; "
                f"margem_lote={local_margin}; custo={local_cost}; "
                f"natureza={getattr(local_panel, 'object_nature', 'goods')}; "
                f"fonte_dossie={dossier_source}; "
                + "; ".join(line_bits)
            )
        except Exception as exc:
            LOGGER.warning("audit.local_arbitration_failed error=%s", exc)

        try:
            audit = audit_edital_margin(
                notice,
                client,
                market_estimate=market,
                local_margin_pct=local_margin,
                local_cost=local_cost,
                arbitration_summary=arb_summary,
                pdf_text=pdf_text if pdf_analyzed else "",
                pdf_attachment_title=pdf_title,
                pdf_analyzed=pdf_analyzed,
                pdf_error=pdf_error,
            )
            audit = merge_audit_with_local(
                audit,
                local_margin_pct=local_margin,
                local_cost=local_cost if market is None else None,
                local_viability=local_viability,
            )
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
            if local_panel is not None and (
                local_panel.line_items or getattr(local_panel, "skip_goods_cogs", False)
            ):
                body["arbitration"] = panel_to_dict(local_panel)
            else:
                body["arbitration"] = panel_to_dict(panel)
        else:
            panel = local_panel or build_arbitration_panel(
                notice, market_estimate=market
            )
            body["arbitration"] = panel_to_dict(panel)
        body["unified"] = True
        body["from_cache"] = False
        body["dossier_source"] = dossier_source
        if audit.ok:
            try:
                BiddingDbCache().save_grok_audit(
                    notice.control_number,
                    body,
                    model_name=str(body.get("model") or ""),
                    completion_id=str(body.get("completion_id") or ""),
                )
            except Exception as exc:  # pragma: no cover
                LOGGER.warning("audit.cache_write_failed error=%s", exc)
        try:
            BiddingDbCache().save_edital_dossier(
                notice.control_number,
                pdf_text=pdf_text if pdf_analyzed else "",
                pdf_attachment_title=pdf_title,
                pdf_analyzed=pdf_analyzed,
                pdf_error=pdf_error,
                arbitration=body.get("arbitration") or {},
                audit=body,
            )
        except Exception as exc:  # pragma: no cover
            LOGGER.debug("audit.dossier_persist_skip error=%s", exc)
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

    def _read_json_body_optional(self) -> dict[str, Any]:
        try:
            return self._read_json_body()
        except PncpError:
            return {}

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
    secret_raw = payload.get("budget_secret")
    budget_secret = secret_raw is True or str(secret_raw).strip().lower() in {
        "1",
        "true",
        "sim",
        "yes",
    }
    # Âncora manual removida: editais sigilosos usam COGS automático + margem padrão.
    # Ignora payload legado `manual_anchor_value` / `manual_max_bid`.
    if budget_secret or (value is not None and value == 0):
        value = None
        budget_secret = True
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
        budget_secret=budget_secret,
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


def auth_token_for_host(host: str) -> str | None:
    """Loopback fica aberto. Qualquer outro bind exige ``APEX_AUTH_TOKEN``."""
    normalized = (host or "").strip().lower()
    if normalized in {"127.0.0.1", "localhost", "::1"}:
        return None
    token = (os.getenv("APEX_AUTH_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "Bind fora de 127.0.0.1 exige APEX_AUTH_TOKEN no ambiente."
        )
    return token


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
    token = auth_token_for_host(host)
    handler = create_handler(
        pncp_client,
        mode=resolved,
        grok_factory=grok_factory,
        slack_dispatcher=slack_dispatcher,
        public_base_url=public_base_url,
    )
    handler.auth_token = token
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
    # Load project `.env` into process env before any secret reads.
    # (get_settings() also load_dotenv's; this makes os.getenv see keys early.)
    try:
        from dotenv import load_dotenv

        env_path = Path(__file__).resolve().parents[2] / ".env"
        loaded = load_dotenv(env_path, override=False)
        LOGGER.info(
            "dashboard.dotenv path=%s exists=%s loaded=%s",
            env_path,
            env_path.is_file(),
            bool(loaded),
        )
    except Exception as exc:  # pragma: no cover - soft degrade
        LOGGER.warning("dashboard.dotenv_failed error=%s", exc)
    args = list(sys.argv[1:] if argv is None else argv)
    host = DEFAULT_HOST
    port = DEFAULT_PORT
    if len(args) >= 1:
        host = args[0]
    if len(args) >= 2:
        port = int(args[1])
    # Optional TTL purge on startup (protects favorites/pipeline).
    purge_flag = (os_env("APEX_CACHE_PURGE_ON_START") or "").strip().casefold()
    if purge_flag in ("1", "true", "yes", "on"):
        try:
            result = BiddingDbCache().purge_expired_notices()
            LOGGER.info("dashboard.startup_purge %s", result)
        except Exception as exc:  # pragma: no cover
            LOGGER.warning("dashboard.startup_purge_failed error=%s", exc)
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
