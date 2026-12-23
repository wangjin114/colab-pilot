"""Loopback-only HTTP bridge enabling ColabPilot Workbench in browsers for T3 Code."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import webbrowser
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger("colab-pilot.web")


class LocalWebBridge:
    """Serves dashboard.html and authenticated JSON tool calls on 127.0.0.1."""

    def __init__(
        self,
        html_provider: Callable[[], str],
        tool_dispatcher: Callable[[str, dict[str, Any]], dict[str, Any]],
    ) -> None:
        self._html_provider = html_provider
        self._dispatcher = tool_dispatcher
        self._token = secrets.token_urlsafe(24)
        self._cookie_secret = secrets.token_urlsafe(24)
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._port: Optional[int] = None
        self._lock = threading.Lock()
        self._last_seen = time.monotonic()
        self._in_flight = 0

    def idle_seconds(self) -> float:
        with self._lock:
            return 0 if self._in_flight else time.monotonic() - self._last_seen

    def ensure_started(self) -> str:
        with self._lock:
            if self._server is not None and self._port is not None:
                return f"http://127.0.0.1:{self._port}/?token={self._token}"

            bridge = self

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                    return  # The request URL can contain the bootstrap token.

                def _has_valid_session_cookie(self) -> bool:
                    raw_cookie = self.headers.get("Cookie") or ""
                    if not raw_cookie:
                        return False
                    jar = SimpleCookie()
                    try:
                        jar.load(raw_cookie)
                    except CookieError:
                        return False
                    morsel = jar.get(f"cpilot_session_{bridge._port}")
                    if morsel is None:
                        return False
                    return secrets.compare_digest(morsel.value, bridge._cookie_secret)

                def _send_json(self, code: int, payload: Any) -> None:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)

                def do_GET(self) -> None:
                    parsed = urlparse(self.path)
                    if parsed.path in {"/", "/index.html"}:
                        qs = parse_qs(parsed.query)
                        tok = (qs.get("token") or [""])[0]
                        valid_tok = bool(tok) and secrets.compare_digest(tok, bridge._token)
                        valid_cookie = self._has_valid_session_cookie()
                        if not (valid_tok or valid_cookie):
                            self.send_response(403)
                            self.end_headers()
                            self.wfile.write(b"Forbidden: missing or invalid token.")
                            return
                        bridge._last_seen = time.monotonic()
                        html = bridge._html_provider()
                        scrub_js = (
                            'try{var u=new URL(location.href);'
                            'if(u.searchParams.has("token")){'
                            'u.searchParams.delete("token");'
                            'history.replaceState(null,"",u.pathname+u.search+u.hash);'
                            '}}catch(e){}'
                        )
                        boot = (
                            "<script>window.__CPILOT_WEB__ = true;"
                            f"{scrub_js}</script>"
                        )
                        html = html.replace("</head>", boot + "</head>", 1) if "</head>" in html else (boot + html)
                        raw = html.encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(raw)))
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Referrer-Policy", "no-referrer")
                        self.send_header("X-Frame-Options", "DENY")
                        self.send_header(
                            "Set-Cookie",
                            f"cpilot_session_{bridge._port}={bridge._cookie_secret}; HttpOnly; SameSite=Strict; Path=/",
                        )
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    if parsed.path == "/health":
                        if self._has_valid_session_cookie():
                            bridge._last_seen = time.monotonic()
                        self._send_json(200, {"ok": True})
                        return
                    self.send_response(404)
                    self.end_headers()

                def do_POST(self) -> None:
                    parsed = urlparse(self.path)
                    if parsed.path != "/api/tool":
                        self.send_response(404)
                        self.end_headers()
                        return

                    sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                    if sec_fetch_site == "cross-site":
                        self._send_json(403, {"ok": False, "error": "Forbidden cross-site request"})
                        return

                    hdr_tok = self.headers.get("X-CPilot-Token", "")
                    has_valid_header_token = bool(hdr_tok) and secrets.compare_digest(hdr_tok, bridge._token)

                    origin = (self.headers.get("Origin") or "").strip()
                    expected_origin = f"http://127.0.0.1:{bridge._port}"
                    if origin != expected_origin and (origin or not has_valid_header_token):
                        self._send_json(403, {"ok": False, "error": "Forbidden origin"})
                        return

                    if not (has_valid_header_token or self._has_valid_session_cookie()):
                        self._send_json(403, {"ok": False, "error": "Invalid web bridge token"})
                        return

                    try:
                        length = int(self.headers.get("Content-Length") or "0")
                    except ValueError:
                        length = 0
                    if length <= 0 or length > 30 * 1024 * 1024:
                        self._send_json(400, {"ok": False, "error": "Invalid body size"})
                        return
                    try:
                        req = json.loads(self.rfile.read(length).decode("utf-8"))
                        tool_name = str(req.get("name") or "").strip()
                        args = req.get("arguments") or {}
                        if not isinstance(args, dict):
                            raise ValueError("arguments 必须为 JSON 对象")
                        with bridge._lock:
                            bridge._in_flight += 1
                        try:
                            res = bridge._dispatcher(tool_name, args)
                        finally:
                            with bridge._lock:
                                bridge._last_seen = time.monotonic()
                                bridge._in_flight -= 1
                        self._send_json(200, res)
                    except Exception as exc:
                        self._send_json(200, {"ok": False, "error": str(exc)})

            srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            self._port = srv.server_address[1]
            self._server = srv
            self._thread = threading.Thread(target=srv.serve_forever, name="colab-pilot-web", daemon=True)
            self._thread.start()
            return f"http://127.0.0.1:{self._port}/?token={self._token}"

    def open_in_browser(self, open_browser: bool = True) -> dict[str, Any]:
        url = self.ensure_started()
        opened = False
        if open_browser:
            try:
                opened = bool(webbrowser.open(url))
            except Exception:
                opened = False
        return {"ok": True, "url": url, "port": self._port, "opened": opened}

    def shutdown(self) -> None:
        with self._lock:
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
                self._server = None
                self._port = None
