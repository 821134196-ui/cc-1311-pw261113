"""Zero-dependency HTTP front for the Publisher (stdlib ``http.server``).

Endpoints
---------
``GET  /health``            service + config + version summary
``GET  /versions``          bound version bundles, schemas and migration map
``POST /predict``           one request: ``{text, tenant_id, caller_id,
                            capabilities?, contract?, request_id?}``
``POST /predict/batch``     ``{requests: [...]}`` -> ``{responses: [...]}``
``GET  /admin/config``      current config + full history/rollback log
``POST /admin/config``      apply a new routing config (JSON body = config)
``POST /admin/rollback``    ``{to_index?: int, reason?: str}``

The server is a thin transport: all semantics live in :class:`Publisher`.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from .publisher import Publisher
from .routing import ConfigError, RoutingConfig

SERVICE_INFO = {
    "service": "inference-publisher",
    "endpoints": [
        "GET /health",
        "GET /versions",
        "POST /predict",
        "POST /predict/batch",
        "GET /admin/config",
        "POST /admin/config",
        "POST /admin/rollback",
    ],
    "contracts": ["native (model's own schema order)", "legacy-v1-order (frozen 9-label order, nulls + groups)"],
}


class PublisherHTTPHandler(BaseHTTPRequestHandler):
    publisher: Publisher = None  # type: ignore[assignment]  # injected by make_server

    server_version = "InferencePublisher/1.0"

    # Quieter logs: keep one concise line per request.
    def log_message(self, fmt: str, *args: Any) -> None:
        try:
            print(f"[http] {self.address_string()} - {fmt % args}", flush=True)
        except Exception:
            pass

    # -- helpers --------------------------------------------------------------

    def _send_json(self, status: int, payload: dict | list) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ValueError("request body must be a JSON object")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        return data

    def _error(self, status: int, code: str, message: str, **extra: Any) -> None:
        payload = {"ok": False, "error": {"code": code, "message": message, **extra}}
        self._send_json(status, payload)

    # -- GET ------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            if path == "/health":
                self._send_json(200, self.publisher.health())
            elif path == "/versions":
                self._send_json(200, {"versions": self.publisher.versions()})
            elif path == "/admin/config":
                self._send_json(200, self.publisher.config_history())
            elif path == "/":
                self._send_json(200, SERVICE_INFO)
            else:
                self._error(404, "not_found", f"unknown path {path!r}")
        except Exception as exc:  # pragma: no cover - defensive transport boundary
            self._error(500, "internal_error", f"{type(exc).__name__}: {exc}")

    # -- POST -----------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            data = self._read_json_body()
            if path == "/predict":
                response = self.publisher.predict_dict(data)
                self._send_json(200, response)
            elif path == "/predict/batch":
                requests = data.get("requests")
                if not isinstance(requests, list):
                    raise ValueError("body must contain 'requests' list")
                responses = [self.publisher.predict_dict(r) for r in requests]
                self._send_json(200, {"ok": True, "responses": responses, "count": len(responses)})
            elif path == "/admin/config":
                config = RoutingConfig.from_dict(data)
                applied = self.publisher.apply_config(config, note="http admin apply")
                self._send_json(200, {"ok": True, "applied": applied.to_dict(),
                                      "history": self.publisher.config_history()})
            elif path == "/admin/rollback":
                restored = self.publisher.rollback(
                    to_index=data.get("to_index"),
                    reason=data.get("reason", "http admin rollback"),
                )
                self._send_json(200, {"ok": True, "restored": restored.to_dict(),
                                      "history": self.publisher.config_history()})
            else:
                self._error(404, "not_found", f"unknown path {path!r}")
        except (ValueError, ConfigError, KeyError) as exc:
            self._error(400, "bad_request", f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # pragma: no cover - defensive transport boundary
            self._error(500, "internal_error", f"{type(exc).__name__}: {exc}")


def make_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    publisher: Optional[Publisher] = None,
) -> ThreadingHTTPServer:
    publisher = publisher or Publisher()
    handler = type("BoundHandler", (PublisherHTTPHandler,), {"publisher": publisher})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve(
    host: str = "127.0.0.1",
    port: int = 8080,
    config_path: Optional[str] = None,
    events_log: Optional[str] = None,
) -> None:
    from .scenario import CONFIG_DIR

    if config_path is None:
        from .scenario import CONFIG_DIR

        config_path = str(CONFIG_DIR / "routing_pin.json")
    config = _load_config(config_path)
    publisher = Publisher(config=config, events_log=events_log)
    server = make_server(host, port, publisher)
    print(f"[publisher] listening on http://{host}:{port}  config={config.config_version} "
          f"strategy={config.strategy}  events_log={events_log or '(memory only)'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[publisher] shutting down", flush=True)
    finally:
        server.server_close()
        if events_log:
            path = publisher.flush_events()
            print(f"[publisher] events written to {path}", flush=True)


def _load_config(path: str) -> RoutingConfig:
    return RoutingConfig.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
