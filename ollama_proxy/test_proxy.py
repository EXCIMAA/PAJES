from __future__ import annotations

import http.client
import json
import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ollama_proxy.proxy import (
    TOKEN_ENV,
    load_token,
    make_handler,
)


TEST_TOKEN = "test-local-proxy-token"


class UpstreamHandler(BaseHTTPRequestHandler):
    seen_authorization: str | None = None
    seen_body: bytes = b""

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path != "/api/tags":
            self.send_error(404)
            return
        type(self).seen_authorization = self.headers.get("Authorization")
        self._send_json(200, {"models": [{"name": "test-model"}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        type(self).seen_body = self.rfile.read(length)
        type(self).seen_authorization = self.headers.get("Authorization")
        if self.path == "/api/chat":
            self._send_json(
                200,
                {"message": {"role": "assistant", "content": "proxy ok"}},
            )
            return
        self.send_error(404)

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        self.upstream_thread = threading.Thread(
            target=self.upstream.serve_forever,
            daemon=True,
        )
        self.upstream_thread.start()
        upstream_port = self.upstream.server_address[1]
        handler = make_handler(
            token=TEST_TOKEN,
            upstream_base_url=f"http://127.0.0.1:{upstream_port}",
            upstream_timeout=2,
        )
        self.proxy = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.proxy_thread = threading.Thread(
            target=self.proxy.serve_forever,
            daemon=True,
        )
        self.proxy_thread.start()
        self.proxy_port = self.proxy.server_address[1]

    def tearDown(self) -> None:
        self.proxy.shutdown()
        self.proxy.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def request(
        self,
        method: str,
        path: str,
        *,
        authorization: str | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.proxy_port, timeout=5)
        headers: dict[str, str] = {}
        if authorization is not None:
            headers["Authorization"] = authorization
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        response_headers = {key.lower(): value for key, value in response.getheaders()}
        payload = response.read()
        connection.close()
        return response.status, response_headers, payload

    def test_valid_get_tags(self) -> None:
        status, headers, body = self.request(
            "GET",
            "/api/tags",
            authorization=f"Bearer {TEST_TOKEN}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json")
        self.assertIn("test-model", body.decode("utf-8"))
        self.assertIsNone(UpstreamHandler.seen_authorization)

    def test_valid_post_chat_forwards_body_without_proxy_authorization(self) -> None:
        body = json.dumps(
            {
                "model": "test-model",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": False,
            }
        ).encode("utf-8")
        status, _, response_body = self.request(
            "POST",
            "/api/chat",
            authorization=f"Bearer {TEST_TOKEN}",
            body=body,
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(response_body)["message"]["content"], "proxy ok")
        self.assertEqual(UpstreamHandler.seen_body, body)
        self.assertIsNone(UpstreamHandler.seen_authorization)

    def test_missing_token_is_unauthorized(self) -> None:
        status, _, _ = self.request("GET", "/api/tags")
        self.assertEqual(status, 401)

    def test_invalid_token_is_unauthorized(self) -> None:
        status, _, _ = self.request(
            "GET",
            "/api/tags",
            authorization="Bearer wrong-token",
        )
        self.assertEqual(status, 401)

    def test_authorization_must_be_exact_bearer_format(self) -> None:
        status, _, _ = self.request(
            "GET",
            "/api/tags",
            authorization=f"bearer {TEST_TOKEN}",
        )
        self.assertEqual(status, 401)

    def test_blocked_paths_and_methods_are_rejected(self) -> None:
        self.assertEqual(
            self.request(
                "GET",
                "/api/chat",
                authorization=f"Bearer {TEST_TOKEN}",
            )[0],
            405,
        )
        self.assertEqual(
            self.request(
                "POST",
                "/api/tags",
                authorization=f"Bearer {TEST_TOKEN}",
                body=b"{}",
            )[0],
            405,
        )
        self.assertEqual(
            self.request(
                "GET",
                "/other",
                authorization=f"Bearer {TEST_TOKEN}",
            )[0],
            404,
        )

    def test_upstream_http_status_and_json_are_preserved(self) -> None:
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), StatusUpstreamHandler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        handler = make_handler(
            token=TEST_TOKEN,
            upstream_base_url=f"http://127.0.0.1:{upstream.server_address[1]}",
        )
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()
        try:
            connection = http.client.HTTPConnection(
                "127.0.0.1",
                proxy.server_address[1],
                timeout=5,
            )
            connection.request(
                "GET",
                "/api/tags",
                headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            )
            response = connection.getresponse()
            body = response.read()
            connection.close()
            self.assertEqual(response.status, 503)
            self.assertEqual(json.loads(body)["detail"], "upstream unavailable")
        finally:
            proxy.shutdown()
            proxy.server_close()
            upstream.shutdown()
            upstream.server_close()

    def test_upstream_connection_failure_returns_bad_gateway(self) -> None:
        unused = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        port = unused.server_address[1]
        unused.server_close()
        handler = make_handler(
            token=TEST_TOKEN,
            upstream_base_url=f"http://127.0.0.1:{port}",
            upstream_timeout=1,
        )
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection(
                "127.0.0.1",
                proxy.server_address[1],
                timeout=5,
            )
            connection.request(
                "GET",
                "/api/tags",
                headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            )
            response = connection.getresponse()
            body = response.read()
            connection.close()
            self.assertEqual(response.status, 502)
            self.assertIn("Ollama upstream unavailable", body.decode("utf-8"))
        finally:
            proxy.shutdown()
            proxy.server_close()

    def test_missing_and_empty_tokens_fail_closed(self) -> None:
        previous = os.environ.pop(TOKEN_ENV, None)
        try:
            with self.assertRaises(RuntimeError):
                load_token()
            os.environ[TOKEN_ENV] = ""
            with self.assertRaises(RuntimeError):
                load_token()
        finally:
            if previous is not None:
                os.environ[TOKEN_ENV] = previous

    def _raw_request(self, raw: bytes) -> bytes:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect(("127.0.0.1", self.proxy_port))
        sock.sendall(raw)
        sock.shutdown(socket.SHUT_WR)
        response = b""
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk
        sock.close()
        return response

    def _status_code(self, raw: bytes) -> int:
        response = self._raw_request(raw)
        status_line = response.split(b"\r\n")[0]
        return int(status_line.split(b" ")[1])

    def test_transfer_encoding_is_rejected(self) -> None:
        raw = (
            b"POST /api/chat HTTP/1.0\r\n"
            b"Authorization: Bearer test-local-proxy-token\r\n"
            b"Content-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\n"
            b"\r\n"
        )
        self.assertEqual(self._status_code(raw), 400)

    def test_incomplete_body_is_rejected(self) -> None:
        raw = (
            b"POST /api/chat HTTP/1.0\r\n"
            b"Authorization: Bearer test-local-proxy-token\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 100\r\n"
            b"\r\n"
            b'{"model":"test-model"}'  # only 28 bytes, Content-Length claims 100
        )
        self.assertEqual(self._status_code(raw), 400)

    def test_oversized_body_is_rejected(self) -> None:
        oversized = b"x" * (1024 * 1024 + 1)
        status, _, _ = self.request(
            "POST",
            "/api/chat",
            authorization=f"Bearer {TEST_TOKEN}",
            body=oversized,
        )
        self.assertEqual(status, 413)

    def test_upstream_timeout_returns_bad_gateway(self) -> None:
        class SlowUpstreamHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                time.sleep(0.2)
                body = b'{"models":[]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    return

        upstream = ThreadingHTTPServer(("127.0.0.1", 0), SlowUpstreamHandler)
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        handler = make_handler(
            token=TEST_TOKEN,
            upstream_base_url=f"http://127.0.0.1:{upstream.server_address[1]}",
            upstream_timeout=0.05,
        )
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()
        try:
            connection = http.client.HTTPConnection(
                "127.0.0.1",
                proxy.server_address[1],
                timeout=2,
            )
            connection.request(
                "GET",
                "/api/tags",
                headers={"Authorization": f"Bearer {TEST_TOKEN}"},
            )
            response = connection.getresponse()
            body = response.read()
            connection.close()
            self.assertEqual(response.status, 502)
            self.assertIn("Ollama upstream unavailable", body.decode("utf-8"))
        finally:
            proxy.shutdown()
            proxy.server_close()
            upstream.shutdown()
            upstream.server_close()


class StatusUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        body = json.dumps({"detail": "upstream unavailable"}).encode("utf-8")
        self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

if __name__ == "__main__":
    unittest.main()
