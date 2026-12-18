"""Tests for the My2N API client using an in-memory transport."""

from __future__ import annotations

import base64
import json
import unittest
from typing import Sequence

from my2n_door.api import (
    My2nApi,
    auth_headers,
    basic_auth,
    compact_json,
    error_detail,
    extract_error_code,
)
from my2n_door.constants import HTTP_TIMEOUT
from my2n_door.errors import ApiError
from my2n_door.models import DeviceCredentials
from my2n_door.transport import Header, HttpResponse


def make_response(status: int = 200, body: bytes = b"{}", headers: dict[str, str] | None = None) -> HttpResponse:
    """Create a canned HttpResponse."""
    return HttpResponse(status=status, headers=headers or {}, body=body)


def json_response(obj: object, status: int = 200) -> HttpResponse:
    """Create a JSON HttpResponse."""
    return make_response(status, json.dumps(obj).encode("utf-8"))


class FakeTransport:
    """Transport double that records calls and returns queued responses."""

    def __init__(self, responses: Sequence[HttpResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, list[Header], bytes | None, int]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: Sequence[Header],
        data: bytes | None = None,
        timeout: int = HTTP_TIMEOUT,
    ) -> HttpResponse:
        self.calls.append((method, url, list(headers), data, timeout))
        if not self.responses:
            raise AssertionError("unexpected HTTP request")
        return self.responses.pop(0)


class ApiLoginTests(unittest.TestCase):
    """Login endpoint behavior."""

    def test_login_request_and_token(self) -> None:
        transport = FakeTransport([json_response({"accessToken": "tok123"})])
        api = My2nApi("http://my2n.com", transport=transport)
        token = api.login("user@example.com", "p\u00e4ss")
        self.assertEqual(token, "tok123")
        method, url, headers, data, timeout = transport.calls[-1]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://my2n.com/middleware/api/mobile/v1/auth")
        self.assertEqual(headers, [])
        self.assertEqual(data, compact_json({"username": "user@example.com", "password": "p\u00e4ss"}))
        self.assertEqual(timeout, HTTP_TIMEOUT)

    def test_login_errors(self) -> None:
        transport = FakeTransport(
            [
                json_response({"message": "Unauthorized"}, status=401),
                json_response({"message": "Forbidden"}, status=403),
                json_response({"accessToken": ""}),
            ]
        )
        api = My2nApi("https://my2n.com/", transport=transport)
        with self.assertRaisesRegex(ApiError, "invalid email or password.*Unauthorized"):
            api.login("user@example.com", "bad")
        with self.assertRaisesRegex(ApiError, "account rejected the login"):
            api.login("user@example.com", "bad")
        with self.assertRaisesRegex(ApiError, "did not contain an access token"):
            api.login("user@example.com", "bad")


class ApiDeviceTests(unittest.TestCase):
    """Mobile device list and phonebook parsing."""

    def test_list_mobile_devices(self) -> None:
        payload = {
            "results": [
                {
                    "id": 123,
                    "name": "Front",
                    "type": "2N IP",
                    "services": {
                        "MOBILE_VIDEO": {"x": 1},
                        "CREDENTIALS": {"id": 7, "password": "pw"},
                    },
                },
                {"id": 456, "name": "Garage", "type": "2N IP", "services": {"MOBILE_VIDEO": {"x": 1}}},
            ]
        }
        transport = FakeTransport([json_response(payload)])
        api = My2nApi("https://my2n.com/", transport=transport)
        devices = api.list_mobile_devices("tok123")
        method, url, headers, data, _ = transport.calls[-1]
        self.assertEqual(method, "GET")
        self.assertEqual(url, "https://my2n.com/middleware/api/mobile/v1/users/current/devices?limit=1000&offset=0")
        self.assertEqual(headers, [("x-api-key", "tok123")])
        self.assertIsNone(data)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0].id, "123")
        self.assertEqual(devices[0].name, "Front")
        self.assertEqual(devices[0].credentials, DeviceCredentials("7", "pw"))
        self.assertTrue(devices[0].openable)
        self.assertFalse(devices[1].openable)

    def test_list_mobile_devices_ory_token_and_errors(self) -> None:
        transport = FakeTransport(
            [
                json_response({"results": []}),
                json_response({"message": "nope"}, status=401),
            ]
        )
        api = My2nApi("https://my2n.com/", transport=transport)
        self.assertEqual(api.list_mobile_devices("ory_zzz"), [])
        self.assertEqual(transport.calls[-1][2], [("Authorization", "Bearer ory_zzz")])
        with self.assertRaisesRegex(ApiError, "token was rejected"):
            api.list_mobile_devices("tok")

    def test_phonebook_parsing(self) -> None:
        payload = {
            "phonebookName": "Intercoms",
            "devices": [
                {
                    "deviceId": "9001",
                    "name": "Building Door",
                    "switches": [{"index": 2, "name": "2"}, {"index": 1, "name": "Main", "dtmfCode": "00*"}],
                    "features": ["UNLOCK_OVER_API"],
                },
                {
                    "deviceId": 9002,
                    "name": "No API Door",
                    "switches": [],
                    "features": [],
                },
            ],
        }
        transport = FakeTransport([json_response(payload)])
        api = My2nApi("https://my2n.com/", transport=transport)
        doors = api.phonebook(DeviceCredentials("7", "pw"))
        method, url, headers, data, _ = transport.calls[-1]
        self.assertEqual(method, "GET")
        self.assertEqual(url, "https://my2n.com/middleware/api/mvsdk/v1/phonebook-with-device-list")
        self.assertEqual(
            headers,
            [("Authorization", "Basic " + base64.b64encode(b"7:pw").decode())],
        )
        self.assertIsNone(data)
        self.assertEqual(len(doors), 2)
        door = doors[0]
        self.assertEqual(door.id, "9001")
        self.assertEqual(door.name, "Building Door")
        self.assertEqual([switch.index for switch in door.switches], [1, 2])
        self.assertEqual(door.switches[0].name, "Main")
        self.assertEqual(door.switches[0].dtmf_code, "00*")
        self.assertEqual(door.features, ("UNLOCK_OVER_API",))
        self.assertTrue(door.openable)
        self.assertEqual(doors[1].id, "9002")
        self.assertFalse(doors[1].openable)

    def test_phonebook_errors(self) -> None:
        transport = FakeTransport(
            [
                make_response(401, b"{}"),
                make_response(500, b'{"message":"oops"}'),
            ]
        )
        api = My2nApi("https://my2n.com/", transport=transport)
        with self.assertRaisesRegex(ApiError, "credentials were rejected"):
            api.phonebook(DeviceCredentials("7", "pw"))
        with self.assertRaisesRegex(ApiError, "could not load door devices.*oops"):
            api.phonebook(DeviceCredentials("7", "pw"))


class ApiOpenDoorTests(unittest.TestCase):
    """Open-door request and error mapping."""

    def test_open_door_success(self) -> None:
        transport = FakeTransport([make_response(204, b"")])
        api = My2nApi("https://my2n.com/", transport=transport)
        api.open_door(DeviceCredentials("7", "pw"), "9001", 1)
        method, url, headers, data, _ = transport.calls[-1]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://my2n.com/middleware/api/mvsdk/v1/users/current/open-door")
        self.assertEqual(
            headers,
            [("Authorization", "Basic " + base64.b64encode(b"7:pw").decode())],
        )
        self.assertEqual(data, b'{"deviceId":"9001","switch":1}')

    def test_open_door_errors(self) -> None:
        cases = [
            (403, b'{"errorCode":"IV78"}', "IV78"),
            (403, b'{"errorCode":"IV79"}', "IV79"),
            (403, b'{"errorCode":"OTHER"}', "forbidden"),
            (401, b"{}", "unauthorized"),
            (500, b'{"code":"ER05","message":"{\\"detail\\":null}"}', "temporarily unavailable.*ER05"),
            (503, b"{}", "temporarily unavailable"),
            (504, b"{}", "timed out"),
        ]
        for status, body, pattern in cases:
            with self.subTest(status=status, body=body):
                transport = FakeTransport([make_response(status, body)])
                api = My2nApi("https://my2n.com/", transport=transport)
                with self.assertRaisesRegex(ApiError, pattern):
                    api.open_door(DeviceCredentials("7", "pw"), "9001", 1)


class HelperTests(unittest.TestCase):
    """Auth, JSON, and error helper behavior."""

    def test_auth_headers(self) -> None:
        self.assertEqual(auth_headers("tok"), [("x-api-key", "tok")])
        self.assertEqual(auth_headers("ory_abc"), [("Authorization", "Bearer ory_abc")])

    def test_basic_auth(self) -> None:
        self.assertEqual(basic_auth("7", "pw"), "Basic " + base64.b64encode(b"7:pw").decode())
        self.assertEqual(
            basic_auth("7", "\u00e9"),
            "Basic " + base64.b64encode("7:\u00e9".encode("iso-8859-1")).decode(),
        )
        with self.assertRaises(ApiError):
            basic_auth("7", "\u20ac")

    def test_compact_json(self) -> None:
        self.assertEqual(
            compact_json({"username": "u@example.com", "password": "p\u00e4ss"}),
            b'{"username":"u@example.com","password":"p\xc3\xa4ss"}',
        )
        self.assertEqual(compact_json({"deviceId": "123", "switch": 1}), b'{"deviceId":"123","switch":1}')

    def test_error_detail_and_code_unwrap(self) -> None:
        wrapper = b'{"code":"ER05","message":"{\\"detail\\":null,\\"errorCode\\":null,\\"message\\":null}"}'
        self.assertEqual(error_detail(wrapper), "ER05")
        self.assertEqual(extract_error_code(wrapper), "ER05")
        self.assertEqual(extract_error_code(b'{"errorCode":"IV78"}'), "IV78")
        self.assertIsNone(extract_error_code(b"{}"))


if __name__ == "__main__":
    unittest.main()
