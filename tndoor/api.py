"""My2N cloud API client.

This is an unofficial client modeled after the request flow of the My2N
Android app (version 5.3.1). Request bodies, media types, auth headers, and
error mappings mirror the app; endpoints and payloads may change without notice.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from .constants import (
    AUTH_PATH,
    DEFAULT_BASE_URL,
    DEVICES_PATH,
    HTTP_TIMEOUT,
    OPEN_DOOR_PATH,
    PHONEBOOK_PATH,
)
from .errors import ApiError
from .models import AccessDevice, DeviceCredentials, DoorSwitch, MobileDevice
from .transport import Header, HttpTransport, HttpResponse, StdlibTransport
from .util import ci_get, normalize_base_url

_ERROR_DETAIL_KEYS = ("errorCode", "code", "message", "error", "error_description", "title", "detail")


def compact_json(obj: Any) -> bytes:
    """Serialize like Moshi's generated adapters: compact, ordered, raw UTF-8."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _try_json(body: bytes) -> Any:
    """Parse JSON response bytes, returning ``None`` on any decode error."""
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _collect_error_parts(obj: dict[str, Any], parts: list[str], depth: int = 0) -> None:
    """Collect readable values from an error object, unwrapping nested JSON messages."""
    for key in _ERROR_DETAIL_KEYS:
        value = ci_get(obj, key)
        if isinstance(value, str) and value.strip().startswith("{") and depth < 2:
            inner = _try_json(value.encode("utf-8"))
            if isinstance(inner, dict):
                _collect_error_parts(inner, parts, depth + 1)
                continue
        if isinstance(value, (str, int, float)) and str(value).strip():
            part = str(value).strip()
            if part not in parts:
                parts.append(part)


def error_detail(body: bytes) -> str:
    """Extract a concise human-readable detail string from an error response body."""
    obj = _try_json(body)
    if isinstance(obj, dict):
        parts: list[str] = []
        _collect_error_parts(obj, parts)
        if parts:
            return " - ".join(parts)
    if body:
        text = " ".join(body.decode("utf-8", errors="replace").split())
        if text:
            return text[:300]
    return ""


def extract_error_code(body: bytes) -> str | None:
    """Extract an ``errorCode``/``code`` value, including from a wrapped message."""
    obj = _try_json(body)
    if not isinstance(obj, dict):
        return None
    value = ci_get(obj, "errorCode", "error_code", "code")
    if isinstance(value, (str, int)) and str(value).strip():
        return str(value).strip()
    message = ci_get(obj, "message")
    if isinstance(message, str) and message.strip().startswith("{"):
        inner = _try_json(message.encode("utf-8"))
        if isinstance(inner, dict):
            value = ci_get(inner, "errorCode", "error_code", "code")
            if isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
    return None


def auth_headers(token: str) -> list[Header]:
    """Return the app's auth header: ``x-api-key`` for legacy tokens, Bearer for Ory tokens."""
    if token.startswith("ory_"):
        return [("Authorization", "Bearer " + token)]
    return [("x-api-key", token)]


def basic_auth(cred_id: str, cred_password: str) -> str:
    """Build the mvsdk Basic auth header using ISO-8859-1 like the app."""
    try:
        raw = f"{cred_id}:{cred_password}".encode("iso-8859-1")
    except UnicodeEncodeError:
        raise ApiError(
            "device credentials contain characters outside ISO-8859-1; cannot build Basic auth"
        ) from None
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _extract_service_credentials(services: Any) -> DeviceCredentials | None:
    """Extract the ``CREDENTIALS`` service id/password from a device's services map."""
    if not isinstance(services, dict):
        return None
    entry = ci_get(services, "CREDENTIALS")
    if not isinstance(entry, dict):
        return None
    cred_id = ci_get(entry, "id")
    password = ci_get(entry, "password")
    if cred_id is None or password is None:
        return None
    cred_id_s = str(cred_id).strip()
    password_s = str(password)
    if not cred_id_s or password_s == "":
        return None
    return DeviceCredentials(id=cred_id_s, password=password_s)


def _parse_mobile_device(item: Any) -> MobileDevice | None:
    """Parse one entry from the mobile device list."""
    if not isinstance(item, dict):
        return None
    device_id = ci_get(item, "id")
    name = ci_get(item, "name")
    dtype = ci_get(item, "type")
    credentials = _extract_service_credentials(ci_get(item, "services"))
    return MobileDevice(
        id="" if device_id is None else str(device_id),
        name="" if name is None else str(name),
        type="" if dtype is None else str(dtype),
        credentials=credentials,
    )


def _parse_access_device(item: Any) -> AccessDevice | None:
    """Parse one door/intercom entry from the mvsdk phonebook response."""
    if not isinstance(item, dict):
        return None
    device_id = ci_get(item, "deviceId", "id")
    device_id_s = "" if device_id is None else str(device_id).strip()
    if not device_id_s:
        return None
    name = ci_get(item, "name")
    features_raw = ci_get(item, "features")
    features = tuple(str(feature) for feature in features_raw) if isinstance(features_raw, list) else ()
    if isinstance(features_raw, list):
        openable = any(feature.upper() == "UNLOCK_OVER_API" for feature in features)
    else:
        openable = True

    switches: list[DoorSwitch] = []
    raw_switches = ci_get(item, "switches")
    if isinstance(raw_switches, list):
        for raw_switch in raw_switches:
            if not isinstance(raw_switch, dict):
                continue
            try:
                index = int(ci_get(raw_switch, "index"))
            except (TypeError, ValueError):
                continue
            switch_name = ci_get(raw_switch, "name")
            dtmf = ci_get(raw_switch, "dtmfCode", "dtmf_code")
            switches.append(
                DoorSwitch(
                    index=index,
                    name="" if switch_name is None else str(switch_name),
                    dtmf_code=None if dtmf is None else str(dtmf),
                )
            )
    switches.sort(key=lambda switch: switch.index)
    return AccessDevice(
        id=device_id_s,
        name="" if name is None else str(name),
        switches=tuple(switches),
        features=features,
        openable=openable,
    )


class My2nApi:
    """Unofficial My2N cloud API client.

    Args:
        base_url: My2N API base URL; normalized with the app's rules.
        transport: Optional HTTP transport for testing or custom networking.
        timeout: Per-request timeout in seconds.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        transport: HttpTransport | None = None,
        timeout: int = HTTP_TIMEOUT,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self._transport: HttpTransport = transport or StdlibTransport()
        self._timeout = timeout

    def _request(
        self,
        method: str,
        url: str,
        headers: list[Header],
        data: bytes | None = None,
    ) -> HttpResponse:
        """Send a request through the configured transport."""
        return self._transport.request(method, url, headers, data=data, timeout=self._timeout)

    def login(self, email: str, password: str) -> str:
        """Log in and return the access token.

        The app posts compact ``{"username":...,"password":...}`` JSON to the
        legacy mobile auth endpoint without an Authorization header.
        """
        url = self.base_url + AUTH_PATH
        payload = compact_json({"username": email, "password": password})
        response = self._request("POST", url, [], data=payload)
        if 200 <= response.status < 300:
            obj = _try_json(response.body)
            token = ci_get(obj, "accessToken", "access_token", "token") if isinstance(obj, dict) else None
            if not isinstance(token, str) or not token.strip():
                raise ApiError("login response did not contain an access token")
            return token.strip()
        detail = error_detail(response.body)
        if response.status == 401:
            message = "login failed (HTTP 401): invalid email or password"
        elif response.status == 403:
            message = "login failed (HTTP 403): account rejected the login"
        else:
            message = f"login failed (HTTP {response.status})"
        if detail:
            message += f" [{detail}]"
        raise ApiError(message)

    def list_mobile_devices(self, token: str) -> list[MobileDevice]:
        """List account devices and the SDK credentials attached to each."""
        url = self.base_url + DEVICES_PATH + "?limit=1000&offset=0"
        response = self._request("GET", url, auth_headers(token))
        if not (200 <= response.status < 300):
            message = f"could not list devices (HTTP {response.status})"
            if response.status in (401, 403):
                message += ": token was rejected"
            detail = error_detail(response.body)
            if detail:
                message += f": {detail}"
            raise ApiError(message)
        obj = _try_json(response.body)
        raw_devices: Any = None
        if isinstance(obj, list):
            raw_devices = obj
        elif isinstance(obj, dict):
            raw_devices = ci_get(obj, "results", "devices", "items")
            if isinstance(raw_devices, dict):
                raw_devices = ci_get(raw_devices, "results", "devices", "items")
        if not isinstance(raw_devices, list):
            raise ApiError("unexpected device list response from My2N")
        devices: list[MobileDevice] = []
        for item in raw_devices:
            parsed = _parse_mobile_device(item)
            if parsed is not None:
                devices.append(parsed)
        return devices

    def phonebook(self, credentials: DeviceCredentials) -> list[AccessDevice]:
        """List access devices (doors/intercoms) reachable with the device credentials."""
        url = self.base_url + PHONEBOOK_PATH
        headers = [("Authorization", basic_auth(credentials.id, credentials.password))]
        response = self._request("GET", url, headers)
        if not (200 <= response.status < 300):
            if response.status == 401:
                message = "could not load door devices (HTTP 401): device credentials were rejected"
            else:
                message = f"could not load door devices (HTTP {response.status})"
                detail = error_detail(response.body)
                if detail:
                    message += f": {detail}"
            raise ApiError(message)
        obj = _try_json(response.body)
        raw_devices: Any = None
        if isinstance(obj, dict):
            raw_devices = ci_get(obj, "devices", "results", "items")
        elif isinstance(obj, list):
            raw_devices = obj
        if not isinstance(raw_devices, list):
            raise ApiError("unexpected door device list response from My2N")
        doors: list[AccessDevice] = []
        for item in raw_devices:
            parsed = _parse_access_device(item)
            if parsed is not None:
                doors.append(parsed)
        return doors

    def open_door(self, credentials: DeviceCredentials, device_id: str, switch: int) -> None:
        """Open a door switch using the mvsdk endpoint.

        ``device_id`` is the access-device ID from :meth:`phonebook`, not the
        mobile API device ID. Any 2xx response is treated as success.
        """
        url = self.base_url + OPEN_DOOR_PATH
        headers = [("Authorization", basic_auth(credentials.id, credentials.password))]
        payload = compact_json({"deviceId": str(device_id), "switch": int(switch)})
        response = self._request("POST", url, headers, data=payload)
        if 200 <= response.status < 300:
            return

        code = extract_error_code(response.body)
        detail = error_detail(response.body)
        if response.status == 403:
            if code == "IV78":
                message = "door not authorized (IV78): this account/device is not allowed to open the door"
            elif code == "IV79":
                message = "door switch not supported (IV79); try a different --switch"
            else:
                message = "door open forbidden (HTTP 403)"
                if detail:
                    message += f": {detail}"
            raise ApiError(message)
        if response.status == 401:
            message = "door open unauthorized (HTTP 401): device credentials were rejected"
        elif response.status in (500, 503):
            message = f"My2N door service is temporarily unavailable (HTTP {response.status})"
        elif response.status == 504:
            message = "door open timed out at My2N (HTTP 504)"
        else:
            message = f"door open failed (HTTP {response.status})"
        if detail:
            message += f": {detail}"
        raise ApiError(message)
