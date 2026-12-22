from __future__ import annotations

import hmac
import json
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib import error, request


LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 11436
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
TOKEN_ENV = "PAJES_OLLAMA_PROXY_TOKEN"
UPSTREAM_TIMEOUT_SECONDS = 120
MAX_REQUEST_BODY_BYTES = 1_048_576


def authorized_header(token: str) -> str:
    return f"Bearer {token}"


def constant_time_header_match(actual: str | None, expected: str) -> bool:
    if actual is None:
        return False
    return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))


def json_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def make_handler(
    *,
    token: str,
    upstream_base_url: str = OLLAMA_BASE_URL,
    upstream_timeout: float = UPSTREAM_TIMEOUT_SECONDS,
    max_request_body_bytes: int = MAX_REQUEST_BODY_BYTES,
) -> Callable[..., BaseHTTPRequestHandler]:
    expected_header = authorized_header(token)

    class OllamaProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, object]) -> None:
            body = json_bytes(payload)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _route_allowed(self) -> bool:
            return (
                self.command == "GET" and self.path == "/api/tags"
            ) or (
                self.command == "POST" and self.path == "/api/chat"
            )

        def _reject_route(self) -> None:
            if self.path not in ("", "/api/tags", "/api/chat"):
                self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found"})
                return
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {"detail": "Method not allowed"},
            )

        def _handle(self) -> None:
            if self.headers.get("Transfer-Encoding") is not None:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"detail": "Transfer-Encoding not allowed"},
                )
                return

            if not self._route_allowed():
                self._reject_route()
                return

            actual_header = self.headers.get("Authorization")
            if not constant_time_header_match(actual_header, expected_header):
                print(
                    "Proxy authorization mismatch "
                    f"(present={actual_header is not None}, "
                    f"header_length={len(actual_header) if actual_header is not None else 0}, "
                    f"expected_length={len(expected_header)})",
                    file=sys.stderr,
                )
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"detail": "Unauthorized"},
                )
                return

            body = b""
            if self.command == "POST":
                content_length = self.headers.get("Content-Length")
                if content_length is None:
                    self._send_json(
                        HTTPStatus.LENGTH_REQUIRED,
                        {"detail": "Content-Length required"},
                    )
                    return
                try:
                    length = int(content_length)
                except ValueError:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"detail": "Invalid Content-Length"},
                    )
                    return
                if length < 0:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"detail": "Invalid Content-Length"},
                    )
                    return
                if length > max_request_body_bytes:
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {"detail": "Request body too large"},
                    )
                    return
                body = self.rfile.read(length)
                if len(body) != length:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"detail": "Incomplete request body"},
                    )
                    return

            headers: dict[str, str] = {}
            content_type = self.headers.get("Content-Type")
            accept = self.headers.get("Accept")
            if content_type:
                headers["Content-Type"] = content_type
            if accept:
                headers["Accept"] = accept

            upstream_url = f"{upstream_base_url.rstrip('/')}{self.path}"
            upstream_request = request.Request(
                upstream_url,
                data=body if self.command == "POST" else None,
                headers=headers,
                method=self.command,
            )
            try:
                with request.urlopen(
                    upstream_request,
                    timeout=upstream_timeout,
                ) as upstream_response:
                    upstream_status = upstream_response.status
                    upstream_body = upstream_response.read()
                    upstream_content_type = upstream_response.headers.get("Content-Type")
            except error.HTTPError as upstream_error:
                upstream_status = upstream_error.code
                upstream_body = upstream_error.read()
                upstream_content_type = upstream_error.headers.get("Content-Type")
                upstream_error.close()
            except (error.URLError, TimeoutError, OSError):
                self._send_json(
                    HTTPStatus.BAD_GATEWAY,
                    {"detail": "Ollama upstream unavailable"},
                )
                return

            self.send_response(upstream_status)
            self.send_header(
                "Content-Type",
                upstream_content_type or "application/json",
            )
            self.send_header("Content-Length", str(len(upstream_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(upstream_body)

        do_GET = _handle
        do_POST = _handle
        do_HEAD = _handle
        do_PUT = _handle
        do_PATCH = _handle
        do_DELETE = _handle
        do_OPTIONS = _handle
        do_TRACE = _handle
        do_CONNECT = _handle

    return OllamaProxyHandler


def load_token() -> str:
    token = os.environ.get(TOKEN_ENV)
    if not token or not token.strip() or token != token.strip():
        raise RuntimeError(
            f"{TOKEN_ENV} must be set to a non-empty token "
            "and must not have leading or trailing whitespace."
        )
    return token


def main() -> int:
    try:
        token = load_token()
    except RuntimeError as exc:
        print(f"Proxy configuration error: {exc}", file=sys.stderr)
        return 2

    print("PAJES Ollama proxy started on 127.0.0.1:11436")
    handler = make_handler(token=token)
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
