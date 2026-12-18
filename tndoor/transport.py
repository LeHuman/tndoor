"""HTTP/1.1 transport that mirrors the My2N Android app's OkHttp wire layout."""

from __future__ import annotations

import base64
import contextlib
import gzip
import http.client
import socket
import ssl
import urllib.parse
import urllib.request
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, TypeAlias

from .constants import HTTP_TIMEOUT, JSON_MEDIA_TYPE, MAX_REDIRECTS, USER_AGENT
from .errors import ApiError
from .util import ci_get

Header: TypeAlias = tuple[str, str]


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """A completed HTTP response."""

    status: int
    headers: dict[str, str]
    body: bytes


class HttpTransport(Protocol):
    """Minimal transport interface consumed by :class:`tndoor.api.My2nApi`."""

    def request(
        self,
        method: str,
        url: str,
        headers: Sequence[Header],
        data: bytes | None = None,
        timeout: int = HTTP_TIMEOUT,
    ) -> HttpResponse: ...


def origin_parts(parts: urllib.parse.SplitResult) -> tuple[str, str, int | None]:
    """Return the normalized ``(scheme, host, port)`` triple for a parsed URL."""
    scheme = parts.scheme.lower()
    port = parts.port
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return scheme, (parts.hostname or "").lower(), port


def _proxy_for(scheme: str, host: str) -> tuple[str, int, str | None] | None:
    """Return ``(host, port, auth)`` for an environment-configured proxy, if any."""
    try:
        proxies = urllib.request.getproxies()
        if not proxies or urllib.request.proxy_bypass(host):
            return None
        raw = proxies.get(scheme) or proxies.get("all")
    except (OSError, ValueError):
        return None
    if not raw:
        return None
    parsed = urllib.parse.urlsplit(raw if "://" in raw else "//" + raw)
    if not parsed.hostname:
        return None
    auth = None
    if parsed.username is not None:
        user = urllib.parse.unquote(parsed.username)
        password = urllib.parse.unquote(parsed.password or "")
        auth = f"{user}:{password}"
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    return parsed.hostname, port, auth


def ordered_headers(
    parts: urllib.parse.SplitResult,
    app_headers: Sequence[Header],
    data: bytes | None,
) -> list[Header]:
    """Lay out request headers like Retrofit, OkHttp, and the app's interceptors.

    Retrofit ``@Header`` values come first. OkHttp's ``BridgeInterceptor`` then
    appends ``Content-Type`` and ``Content-Length`` because ``Request.Builder.header``
    removes any existing header with the same name before adding the replacement.
    The app's ``traceparent`` network interceptor runs after the bridge and
    appends a fresh W3C trace context to every API request.
    """
    final: list[Header] = list(app_headers)
    if data is not None:
        final.append(("Content-Type", JSON_MEDIA_TYPE))
        final.append(("Content-Length", str(len(data))))
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    default_port = 443 if parts.scheme.lower() == "https" else 80
    if port is not None and port != default_port:
        host = f"{host}:{port}"
    final.extend(
        [
            ("Host", host),
            ("Connection", "Keep-Alive"),
            ("Accept-Encoding", "gzip"),
            ("User-Agent", USER_AGENT),
        ]
    )
    trace_id = uuid.uuid4().hex
    parent_id = uuid.uuid4().hex[:16]
    final.append(("traceparent", f"00-{trace_id}-{parent_id}-01"))
    return final


def _single_http_request(
    method: str,
    url: str,
    app_headers: Sequence[Header],
    data: bytes | None,
    timeout: int,
) -> HttpResponse:
    """Perform one HTTP request without following redirects."""
    parts, host, port, target = _request_parts(url)
    headers = ordered_headers(parts, app_headers, data)
    conn = _open_connection(parts, host, port, timeout)
    try:
        return _send_request(conn, method, target, headers, data, host)
    finally:
        conn.close()


def _request_parts(url: str) -> tuple[urllib.parse.SplitResult, str, int | None, str]:
    """Parse and validate a request URL into its connection and target parts."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise ApiError(f"invalid My2N URL: {url}")
    try:
        port = parts.port
    except ValueError:
        raise ApiError(f"invalid port in My2N URL: {url}") from None
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return parts, parts.hostname, port, target


def _open_connection(
    parts: urllib.parse.SplitResult,
    host: str,
    port: int | None,
    timeout: int,
) -> http.client.HTTPConnection:
    """Create a direct or proxy-tunneled HTTP connection."""
    scheme = parts.scheme.lower()
    if scheme == "https":
        context = ssl.create_default_context()
        proxy = _proxy_for(scheme, host)
        if proxy:
            proxy_host, proxy_port, proxy_auth = proxy
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                proxy_host, proxy_port, timeout=timeout, context=context
            )
            tunnel_headers: dict[str, str] = {}
            if proxy_auth:
                token = base64.b64encode(proxy_auth.encode("utf-8")).decode("ascii")
                tunnel_headers["Proxy-Authorization"] = "Basic " + token
            conn.set_tunnel(host, port or 443, headers=tunnel_headers)
        else:
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
        return conn
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _send_request(
    conn: http.client.HTTPConnection,
    method: str,
    target: str,
    headers: Sequence[Header],
    data: bytes | None,
    host: str,
) -> HttpResponse:
    """Send an HTTP request, map transport errors, and decode its response."""
    try:
        conn.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        for name, value in headers:
            conn.putheader(name, value)
        conn.endheaders(data)
        response = conn.getresponse()
        status = response.status
        response_headers = {str(key): str(value) for key, value in response.getheaders()}
        body = response.read()
    except TimeoutError:
        raise ApiError("request to My2N timed out") from None
    except socket.gaierror as exc:
        raise ApiError(f"could not resolve My2N host {host}: {exc}") from None
    except ssl.SSLError as exc:
        raise ApiError(f"TLS error talking to My2N: {exc}") from None
    except ConnectionRefusedError:
        raise ApiError(f"connection to My2N refused ({host})") from None
    except http.client.HTTPException as exc:
        raise ApiError(f"invalid HTTP response from My2N: {exc}") from None
    except OSError as exc:
        raise ApiError(f"could not reach My2N: {exc}") from None

    encoding = ci_get(response_headers, "Content-Encoding")
    if body and isinstance(encoding, str) and "gzip" in encoding.lower():
        with contextlib.suppress(OSError, EOFError):
            body = gzip.decompress(body)
    return HttpResponse(status=status, headers=response_headers, body=body)


def _redirect_target(current_url: str, response: HttpResponse) -> tuple[str, bool] | None:
    """Return a valid redirect URL and whether it changes the request origin."""
    location = ci_get(response.headers, "Location")
    if not isinstance(location, str) or not location.strip():
        return None
    new_url = urllib.parse.urljoin(current_url, location.strip())
    try:
        old_parts = urllib.parse.urlsplit(current_url)
        new_parts = urllib.parse.urlsplit(new_url)
        new_origin = origin_parts(new_parts)
        if new_origin[0] not in ("http", "https") or not new_parts.hostname:
            return None
        return new_url, origin_parts(old_parts) != new_origin
    except ValueError:
        return None


def _request_with_redirects(
    method: str,
    url: str,
    headers: Sequence[Header],
    data: bytes | None,
    timeout: int,
) -> HttpResponse:
    """Perform a request and follow up to ``MAX_REDIRECTS`` redirects like OkHttp."""
    current_method = method
    current_url = url
    current_headers: list[Header] = list(headers)
    current_data = data
    for _ in range(MAX_REDIRECTS + 1):
        response = _single_http_request(current_method, current_url, current_headers, current_data, timeout)
        if response.status not in (301, 302, 303, 307, 308):
            return response
        redirect = _redirect_target(current_url, response)
        if redirect is None:
            return response
        new_url, origin_changed = redirect
        if response.status in (301, 302, 303) and current_method not in ("GET", "HEAD"):
            current_method = "GET"
            current_data = None
            current_headers = [
                (key, value)
                for key, value in current_headers
                if key.lower() not in ("content-type", "content-length", "transfer-encoding")
            ]
        if origin_changed:
            current_headers = [(key, value) for key, value in current_headers if key.lower() != "authorization"]
        current_url = new_url
    raise ApiError(f"too many redirects from My2N ({url})")


class StdlibTransport:
    """Standard-library HTTP/1.1 transport used by default."""

    def request(
        self,
        method: str,
        url: str,
        headers: Sequence[Header],
        data: bytes | None = None,
        timeout: int = HTTP_TIMEOUT,
    ) -> HttpResponse:
        """Send an HTTP request and return the final response."""
        return _request_with_redirects(method, url, headers, data, timeout)
