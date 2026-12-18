"""Wire-format tests for the standard-library HTTP transport."""

from __future__ import annotations

import gzip
import re
import socket
import threading
import unittest
from unittest.mock import patch

from tndoor.api import auth_headers, compact_json
from tndoor.transport import StdlibTransport, _proxy_for

TRACEPARENT_RE = re.compile(rb"traceparent: 00-[0-9a-f]{32}-[0-9a-f]{16}-01\r\n")


def normalize_wire(raw: bytes) -> bytes:
    """Replace the random traceparent value with a stable placeholder."""
    return TRACEPARENT_RE.sub(b"traceparent: <TP>\r\n", raw)


class CaptureServer:
    """Tiny single-threaded HTTP capture server for wire-format assertions."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.requests: list[bytes] = []
        self.response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
        )
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                raw = b""
                while b"\r\n\r\n" not in raw:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                head, _, rest = raw.partition(b"\r\n\r\n")
                content_length = 0
                for line in head.split(b"\r\n")[1:]:
                    if line.lower().startswith(b"content-length:"):
                        content_length = int(line.split(b":", 1)[1].strip())
                while len(rest) < content_length:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    rest += chunk
                self.requests.append(head + b"\r\n\r\n" + rest)
                conn.sendall(self.response)

    def close(self) -> None:
        self._stop = True
        self.sock.close()


class ProxyParsingTests(unittest.TestCase):
    """Environment proxy parsing."""

    def test_bare_https_proxy_host_uses_http_proxy_default_port(self) -> None:
        with (
            patch("urllib.request.getproxies", return_value={"https": "proxy.example:8080"}),
            patch("urllib.request.proxy_bypass", return_value=False),
        ):
            self.assertEqual(
                _proxy_for("https", "my2n.com"),
                ("proxy.example", 8080, None),
            )


class TransportWireTests(unittest.TestCase):
    """Exercise the exact request bytes and response handling."""

    server: CaptureServer
    transport: StdlibTransport
    base: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = CaptureServer()
        cls.transport = StdlibTransport()
        cls.base = f"http://127.0.0.1:{cls.server.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.close()

    def setUp(self) -> None:
        self.server.requests.clear()
        self.server.response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
        )

    def test_auth_post_wire_format(self) -> None:
        body = compact_json({"username": "user@example.com", "password": "p\u00e4ss"})
        response = self.transport.request("POST", self.base + "/middleware/api/mobile/v1/auth", [], data=body)
        self.assertEqual(response.status, 200)
        raw = self.server.requests[-1]
        self.assertRegex(raw, TRACEPARENT_RE)
        expected = (
            b"POST /middleware/api/mobile/v1/auth HTTP/1.1\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n"
            b"Host: 127.0.0.1:" + str(self.server.port).encode() + b"\r\n"
            b"Connection: Keep-Alive\r\n"
            b"Accept-Encoding: gzip\r\n"
            b"User-Agent: okhttp/4.12.0\r\n"
            b"traceparent: <TP>\r\n"
            b"\r\n" + body
        )
        self.assertEqual(normalize_wire(raw), expected)

    def test_device_list_get_wire_format(self) -> None:
        self.transport.request(
            "GET",
            self.base + "/middleware/api/mobile/v1/users/current/devices?limit=1000&offset=0",
            auth_headers("tok"),
        )
        expected = (
            b"GET /middleware/api/mobile/v1/users/current/devices?limit=1000&offset=0 HTTP/1.1\r\n"
            b"x-api-key: tok\r\n"
            b"Host: 127.0.0.1:" + str(self.server.port).encode() + b"\r\n"
            b"Connection: Keep-Alive\r\n"
            b"Accept-Encoding: gzip\r\n"
            b"User-Agent: okhttp/4.12.0\r\n"
            b"traceparent: <TP>\r\n"
            b"\r\n"
        )
        self.assertEqual(normalize_wire(self.server.requests[-1]), expected)

    def test_ory_bearer_header(self) -> None:
        self.transport.request("GET", self.base + "/x", auth_headers("ory_abc"))
        self.assertTrue(
            self.server.requests[-1].startswith(b"GET /x HTTP/1.1\r\nAuthorization: Bearer ory_abc\r\nHost: ")
        )

    def test_open_door_post_wire_format(self) -> None:
        body = compact_json({"deviceId": "123", "switch": 1})
        self.transport.request(
            "POST",
            self.base + "/middleware/api/mvsdk/v1/users/current/open-door",
            [("Authorization", "Basic dGVzdDp0ZXN0")],
            data=body,
        )
        expected = (
            b"POST /middleware/api/mvsdk/v1/users/current/open-door HTTP/1.1\r\n"
            b"Authorization: Basic dGVzdDp0ZXN0\r\n"
            b"Content-Type: application/json; charset=UTF-8\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n"
            b"Host: 127.0.0.1:" + str(self.server.port).encode() + b"\r\n"
            b"Connection: Keep-Alive\r\n"
            b"Accept-Encoding: gzip\r\n"
            b"User-Agent: okhttp/4.12.0\r\n"
            b"traceparent: <TP>\r\n"
            b"\r\n" + body
        )
        self.assertEqual(normalize_wire(self.server.requests[-1]), expected)

    def test_gzip_response_is_decoded(self) -> None:
        payload = b'{"accessToken":"abc"}'
        compressed = gzip.compress(payload)
        self.server.response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Encoding: gzip\r\n"
            b"Content-Length: " + str(len(compressed)).encode() + b"\r\nConnection: close\r\n\r\n" + compressed
        )
        response = self.transport.request("GET", self.base + "/gz", [])
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, payload)

    def test_error_body_is_returned(self) -> None:
        error_body = b'{"errorCode":"IV78","message":"nope"}'
        self.server.response = (
            b"HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\n"
            b"Content-Length: " + str(len(error_body)).encode() + b"\r\nConnection: close\r\n\r\n" + error_body
        )
        response = self.transport.request("GET", self.base + "/err", [])
        self.assertEqual(response.status, 401)
        self.assertEqual(response.body, error_body)


if __name__ == "__main__":
    unittest.main()
