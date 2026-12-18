"""Tests for CLI parsing and command wiring."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tndoor import __version__
from tndoor.cli import _resolve_source, build_parser, cmd_open, main
from tndoor.errors import CredentialError
from tndoor.models import AccessDevice, Credentials, DeviceCredentials, DoorSwitch, MobileDevice


class ParserTests(unittest.TestCase):
    """Argument parsing and source selection."""

    def setUp(self) -> None:
        self.parser = build_parser()

    def test_open_options(self) -> None:
        args = self.parser.parse_args(
            ["open", "--device", "9001", "--switch", "2", "--source", "prompt", "--base-url", "my2n.com"]
        )
        self.assertEqual(args.command, "open")
        self.assertEqual(args.device, "9001")
        self.assertEqual(args.switch, 2)
        self.assertEqual(args.source, "prompt")
        self.assertEqual(args.base_url, "my2n.com")
        self.assertEqual(_resolve_source(args), "prompt")

    def test_default_sources(self) -> None:
        args = self.parser.parse_args(["list"])
        self.assertEqual(_resolve_source(args), "auto")
        args = self.parser.parse_args(["list", "--file", "creds.json"])
        self.assertEqual(_resolve_source(args), "file")
        args = self.parser.parse_args(["list", "--source", "keyring"])
        self.assertEqual(_resolve_source(args), "vault")

    def test_setup_and_forget_options(self) -> None:
        args = self.parser.parse_args(["setup", "--store", "file", "--device", "9001", "--switch", "2", "--no-verify"])
        self.assertEqual(args.store, "file")
        self.assertEqual(args.device, "9001")
        self.assertEqual(args.switch, 2)
        self.assertTrue(args.no_verify)
        args = self.parser.parse_args(["forget", "--source", "file"])
        self.assertEqual(args.command, "forget")
        self.assertEqual(args.source, "file")

    def test_version(self) -> None:
        buffer = io.StringIO()
        with redirect_stdout(buffer), self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(__version__, buffer.getvalue())


class FakeApi:
    """API double for cmd_open wiring tests."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.opened: tuple[DeviceCredentials, str, int] | None = None

    def login(self, email: str, password: str) -> str:
        del email, password
        return "tok"

    def list_mobile_devices(self, token: str) -> list[MobileDevice]:
        del token
        return [MobileDevice("123", "Front", "2N IP", DeviceCredentials("7", "pw"))]

    def phonebook(self, credentials: DeviceCredentials) -> list[AccessDevice]:
        del credentials
        return [
            AccessDevice(
                id="9001",
                name="Building Door",
                switches=(DoorSwitch(1, "Main", "00*"),),
                features=("UNLOCK_OVER_API",),
                openable=True,
            )
        ]

    def open_door(self, credentials: DeviceCredentials, device_id: str, switch: int) -> None:
        self.opened = (credentials, device_id, switch)


class CommandTests(unittest.TestCase):
    """Command-level behavior with mocked API and credentials."""

    def test_open_resolves_legacy_mobile_id(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["open"])
        api = FakeApi("https://my2n.com/")
        creds = Credentials(email="user@example.com", password="pw", device="123")
        with (
            patch("tndoor.cli.load_credentials", return_value=(creds, "test")),
            patch("tndoor.cli.My2nApi", return_value=api),
        ):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                cmd_open(args)
        self.assertEqual(api.opened, (DeviceCredentials("7", "pw"), "9001", 1))
        self.assertIn("Opened Building Door", buffer.getvalue())

    def test_credential_error_exit_code(self) -> None:
        err = io.StringIO()
        with patch("tndoor.cli.load_credentials", side_effect=CredentialError("no creds")), redirect_stderr(err):
            status = main(["open"])
        self.assertEqual(status, 1)
        self.assertIn("error: no creds", err.getvalue())


if __name__ == "__main__":
    unittest.main()
