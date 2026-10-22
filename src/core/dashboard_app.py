"""Servidor HTTP do dashboard de licitações (stdlib, sem framework paralelo)."""

from __future__ import annotations

import json
import logging
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from src.modules.bidding.dashboard import (
    DashboardMode,
    default_date_window,
    load_dashboard,
    parse_dashboard_filters,
    resolve_dashboard_mode,
)
from src.modules.bidding.pncp_client import PncpClient, PncpError

LOGGER = logging.getLogger("src.core.dashboard_app")
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080


class DashboardHandler(BaseHTTPRequestHandler):
    """Rotas: `/` (UI), `/api/bids` (JSON), estáticos em `/static/`."""

    pncp_client: PncpClient | None = None
    dashboard_mode: DashboardMode | None = None
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        try:
            if path == "/":
                self._send_file(STATIC_DIR / "dashboard.html", "text/html; charset=utf-8")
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
            if path == "/api/bids":
                self._handle_bids(parse_qs(parsed.query))
                return
            if path.startswith("/static/"):
                self._serve_static(path[len("/static/") :])
                return
            self._send_json({"error": "não encontrado"}, status=404)
        except PncpError as exc:
            self._send_json({"error": str(exc)}, status=400)
        except Exception as exc:  # pragma: no cover - guardrail
            LOGGER.exception("dashboard.request_failed path=%s", path)
            self._send_json({"error": f"falha interna: {exc}"}, status=500)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        LOGGER.info("%s - %s", self.address_string(), format % args)

    def _handle_bids(self, query: dict[str, list[str]]) -> None:
        data_inicial, data_final = default_date_window()
        filters = parse_dashboard_filters(
            data_inicial=_first(query, "data_inicial", data_inicial),
            data_final=_first(query, "data_final", data_final),
            search=_first(query, "search", ""),
            status=_first(query, "status", "all"),
            it_only=_first(query, "it_only", "1"),
            tamanho_pagina=_first(query, "tamanho_pagina", "10"),
        )
        mode_param = _first(query, "mode", "")
        mode = self.dashboard_mode
        if mode_param:
            mode = resolve_dashboard_mode(mode_param)
        result = load_dashboard(
            filters,
            pncp_client=self.pncp_client,
            mode=mode,
        )
        self._send_json(result.model_dump())

    def _serve_static(self, relative: str) -> None:
        safe = Path(relative).name
        if not safe or safe != relative.replace("\\", "/").split("/")[-1]:
            self._send_json({"error": "caminho inválido"}, status=400)
            return
        target = STATIC_DIR / safe
        if not target.is_file():
            self._send_json({"error": "não encontrado"}, status=404)
            return
        content_type = _guess_type(safe)
        self._send_file(target, content_type)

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
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def create_handler(
    pncp_client: PncpClient | None = None,
    *,
    mode: DashboardMode | None = None,
) -> type[DashboardHandler]:
    """Factory para injetar o cliente PNCP e o modo de dados (útil em testes)."""

    class BoundHandler(DashboardHandler):
        pass

    BoundHandler.pncp_client = pncp_client
    BoundHandler.dashboard_mode = mode
    return BoundHandler


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    pncp_client: PncpClient | None = None,
    mode: DashboardMode | None = None,
) -> ThreadingHTTPServer:
    resolved = mode or resolve_dashboard_mode()
    handler = create_handler(pncp_client, mode=resolved)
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


def _first(query: dict[str, list[str]], key: str, default: str) -> str:
    values = query.get(key)
    if not values:
        return default
    return values[0]


def _guess_type(name: str) -> str:
    lower = name.casefold()
    if lower.endswith(".css"):
        return "text/css; charset=utf-8"
    if lower.endswith(".js"):
        return "application/javascript; charset=utf-8"
    if lower.endswith(".html"):
        return "text/html; charset=utf-8"
    return "application/octet-stream"


if __name__ == "__main__":
    raise SystemExit(main())
