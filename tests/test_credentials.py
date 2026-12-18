"""Tests for credential parsing, file storage, and vault helpers."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tndoor import credentials as creds_mod
from tndoor.credentials import (
    credentials_from_dict,
    default_file_path,
    delete_file_credentials,
    legacy_default_file_paths,
    load_credentials,
    parse_credentials_text,
    read_file_credentials,
    read_vault,
    serialize_credentials,
    write_file_credentials,
    write_vault,
)
from tndoor.errors import CredentialError, VaultError
from tndoor.models import Credentials
from tndoor.vaults import VaultBackend


def _is_windows() -> bool:
    """Return whether this test process is running on Windows."""
    return os.name == "nt"


class CredentialParsingTests(unittest.TestCase):
    """JSON and key=value credential parsing."""

    def test_credentials_from_dict(self) -> None:
        creds = credentials_from_dict(
            {
                "email": "user@example.com",
                "password": "secret",
                "device": 123,
                "switch": "2",
                "base_url": "http://my2n.com",
            },
            "test",
        )
        self.assertEqual(
            creds,
            Credentials(
                email="user@example.com",
                password="secret",
                device="123",
                switch=2,
                base_url="https://my2n.com/",
            ),
        )

    def test_aliases(self) -> None:
        creds = credentials_from_dict(
            {"username": "user@example.com", "password": "secret", "default_switch": 1},
            "test",
        )
        self.assertEqual(creds.email, "user@example.com")
        self.assertEqual(creds.switch, 1)

    def test_invalid_values(self) -> None:
        bad_inputs = [
            "not a dict",
            {"password": "secret"},
            {"email": "user@example.com"},
            {"email": "user@example.com", "password": "secret", "switch": 0},
            {"email": "user@example.com", "password": "secret", "switch": True},
            {"email": "user@example.com", "password": "secret", "switch": "x"},
        ]
        for bad in bad_inputs:
            with self.subTest(bad=bad), self.assertRaises(CredentialError):
                credentials_from_dict(bad, "test")

    def test_parse_keyvalue(self) -> None:
        creds = parse_credentials_text(
            "# comment\nemail=user@example.com\npassword='p w'\nswitch=2\n",
            "test",
        )
        self.assertEqual(creds.email, "user@example.com")
        self.assertEqual(creds.password, "p w")
        self.assertEqual(creds.switch, 2)

    def test_parse_invalid_text(self) -> None:
        for text in ("", "{not json", "not-a-pair", "email=a\npassword=b\nunknown=c"):
            with self.subTest(text=text), self.assertRaises(CredentialError):
                parse_credentials_text(text, "test")


class CredentialFileTests(unittest.TestCase):
    """Credentials file read/write/delete behavior."""

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = Path(self.tempdir.name) / "my2n" / "credentials.json"

    def test_roundtrip(self) -> None:
        creds = Credentials(
            email="user@example.com",
            password="p w",
            device="123",
            switch=2,
            base_url="https://my2n.com/",
        )
        saved = write_file_credentials(self.path, creds)
        self.assertEqual(saved, self.path)
        self.assertEqual(read_file_credentials(self.path), creds)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(data), ["email", "password", "device", "switch", "base_url"])
        if not _is_windows():
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_delete(self) -> None:
        write_file_credentials(self.path, Credentials(email="user@example.com", password="pw"))
        self.assertTrue(delete_file_credentials(self.path))
        self.assertFalse(delete_file_credentials(self.path))

    def test_missing_file(self) -> None:
        with self.assertRaisesRegex(CredentialError, "not found"):
            read_file_credentials(self.path)


class CredentialSourceTests(unittest.TestCase):
    """Source selection for auto, file, and prompt modes."""

    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.path = Path(self.tempdir.name) / "credentials.json"

    def test_file_source(self) -> None:
        write_file_credentials(self.path, Credentials(email="user@example.com", password="pw"))
        creds, label = load_credentials("file", self.path)
        self.assertEqual(creds.email, "user@example.com")
        self.assertTrue(label.startswith("file "))

    def test_prompt_source(self) -> None:
        with (
            patch("builtins.input", return_value="user@example.com"),
            patch("tndoor.credentials.getpass.getpass", return_value="pw"),
        ):
            creds, label = load_credentials("prompt", None)
        self.assertEqual(creds, Credentials(email="user@example.com", password="pw"))
        self.assertEqual(label, "user input")

    def test_auto_reads_file_when_no_vault(self) -> None:
        write_file_credentials(self.path, Credentials(email="user@example.com", password="pw"))
        with (
            patch.object(creds_mod, "read_vault", return_value=(None, None, [])),
            patch.object(creds_mod, "default_file_path", return_value=self.path),
        ):
            creds, label = load_credentials("auto", None)
        self.assertEqual(creds.email, "user@example.com")
        self.assertTrue(label.startswith("file "))

    def test_auto_errors_when_non_interactive_and_empty(self) -> None:
        with (
            patch.object(creds_mod, "read_vault", return_value=(None, None, [])),
            patch.object(creds_mod, "default_file_path", return_value=self.path),
            patch.object(creds_mod, "legacy_default_file_paths", return_value=(self.path.with_name("absent.json"),)),
            patch.object(sys, "stdin", io.StringIO("")),
            self.assertRaisesRegex(CredentialError, "no My2N credentials found"),
        ):
            load_credentials("auto", None)

    def test_default_paths_use_tndoor_and_legacy_dirs(self) -> None:
        env_name = "APPDATA" if os.name == "nt" else "XDG_CONFIG_HOME"
        root = Path(self.tempdir.name)
        with patch.dict(os.environ, {env_name: self.tempdir.name}):
            self.assertEqual(default_file_path(), root / "tndoor" / "credentials.json")
            self.assertEqual(
                legacy_default_file_paths(),
                (
                    root / "2ndoor" / "credentials.json",
                    root / "my2n-door" / "credentials.json",
                ),
            )

    def test_auto_reads_legacy_default_file(self) -> None:
        root = Path(self.tempdir.name)
        legacy = root / "my2n-door" / "credentials.json"
        write_file_credentials(legacy, Credentials(email="user@example.com", password="pw"))
        with (
            patch.object(creds_mod, "read_vault", return_value=(None, None, [])),
            patch.object(creds_mod, "default_file_path", return_value=self.path),
            patch.object(
                creds_mod,
                "legacy_default_file_paths",
                return_value=(root / "2ndoor" / "credentials.json", legacy),
            ),
        ):
            creds, label = load_credentials("auto", None)
        self.assertEqual(creds.email, "user@example.com")
        self.assertEqual(label, f"file {legacy}")


class FakeVault(VaultBackend):
    """In-memory vault backend for helper tests."""

    def __init__(self, label: str, persistent: bool = True) -> None:
        self._label = label
        self.persistent = persistent
        self.payload: str | None = None
        self.fail_write = False

    @property
    def label(self) -> str:
        return self._label

    def read(self) -> str | None:
        return self.payload

    def write(self, payload: str) -> None:
        if self.fail_write:
            raise VaultError("write failed")
        self.payload = payload

    def delete(self) -> bool:
        existed = self.payload is not None
        self.payload = None
        return existed


class VaultHelperTests(unittest.TestCase):
    """Vault selection, serialization, and fallback logic."""

    def test_serialize_credentials_is_compact_and_ordered(self) -> None:
        payload = serialize_credentials(Credentials(email="user@example.com", password="pw", device="d1", switch=2))
        self.assertEqual(payload, '{"email":"user@example.com","password":"pw","device":"d1","switch":2}')

    def test_write_and_read_roundtrip(self) -> None:
        persistent = FakeVault("persistent")
        creds = Credentials(email="user@example.com", password="pw", device="d1", switch=1)
        with patch.object(creds_mod, "get_vault_backends", return_value=[persistent]):
            backend = write_vault(creds)
            self.assertIs(backend, persistent)
            loaded, loaded_backend, reasons = read_vault()
        self.assertEqual(loaded, creds)
        self.assertIs(loaded_backend, persistent)
        self.assertEqual(reasons, [])

    def test_require_persistent_skips_ephemeral(self) -> None:
        ephemeral = FakeVault("ephemeral", persistent=False)
        persistent = FakeVault("persistent", persistent=True)
        creds = Credentials(email="user@example.com", password="pw")
        with patch.object(creds_mod, "get_vault_backends", return_value=[ephemeral, persistent]):
            backend = write_vault(creds, require_persistent=True)
        self.assertIs(backend, persistent)
        self.assertIsNone(ephemeral.payload)

    def test_write_falls_back_on_error(self) -> None:
        broken = FakeVault("broken")
        broken.fail_write = True
        working = FakeVault("working")
        creds = Credentials(email="user@example.com", password="pw")
        with patch.object(creds_mod, "get_vault_backends", return_value=[broken, working]):
            backend = write_vault(creds)
        self.assertIs(backend, working)
        self.assertIsNotNone(working.payload)

    def test_read_vault_invalid_payload(self) -> None:
        broken = FakeVault("broken")
        broken.payload = "not json"
        with (
            patch.object(creds_mod, "get_vault_backends", return_value=[broken]),
            self.assertRaisesRegex(CredentialError, "not valid JSON"),
        ):
            read_vault()


if __name__ == "__main__":
    unittest.main()
