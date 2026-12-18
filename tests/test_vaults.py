"""Tests for platform vault backend selection and optional keyctl support."""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import unittest
import uuid

from tndoor.errors import VaultError
from tndoor.vaults import KeyctlVault, LibsecretVault, WindowsCredentialVault, get_vault_backends


def _is_windows() -> bool:
    """Return whether this test process is running on Windows."""
    return os.name == "nt"


def _is_linux() -> bool:
    """Return whether this test process is running on Linux."""
    return sys.platform.startswith("linux")


class VaultSelectionTests(unittest.TestCase):
    """Platform-specific backend ordering."""

    def test_backend_types(self) -> None:
        backends = get_vault_backends()
        if _is_windows():
            self.assertEqual([type(backend) for backend in backends], [WindowsCredentialVault])
            backend = backends[0]
            if not isinstance(backend, WindowsCredentialVault):
                self.fail("expected Windows Credential Manager backend")
            self.assertEqual(backend.legacy_targets, ("2ndoor:credentials", "my2n-door:credentials"))
        elif _is_linux():
            self.assertEqual([type(backend) for backend in backends], [LibsecretVault, KeyctlVault])
            backend = backends[1]
            if not isinstance(backend, KeyctlVault):
                self.fail("expected keyctl backend")
            self.assertEqual(backend.legacy_descs, ("2ndoor:credentials", "my2n-door:credentials"))
        else:
            self.assertEqual(backends, [])

    def test_windows_legacy_target_fallback_logic(self) -> None:
        class MemoryWindowsVault(WindowsCredentialVault):
            def __init__(self, store: dict[str, str]) -> None:
                super().__init__("tndoor:credentials", ("2ndoor:credentials", "my2n-door:credentials"))
                self.store = store

            def _read_target(self, target: str) -> str | None:
                return self.store.get(target)

            def _delete_target(self, target: str) -> bool:
                return self.store.pop(target, None) is not None

        vault = MemoryWindowsVault({"my2n-door:credentials": "legacy-payload"})
        self.assertEqual(vault.read(), "legacy-payload")
        self.assertTrue(vault.delete())
        self.assertEqual(vault.store, {})
        self.assertIsNone(vault.read())


def _keyctl_roundtrip_available() -> bool:
    """Return whether this environment allows writing and reading a temporary key."""
    desc = f"tndoor-selftest:probe:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    vault = KeyctlVault(desc)
    try:
        vault.write("probe")
        return vault.read() == "probe"
    except VaultError:
        return False
    finally:
        with contextlib.suppress(VaultError):
            vault.delete()


@unittest.skipUnless(os.name != "nt" and shutil.which("keyctl"), "keyctl not available")
class KeyctlVaultTests(unittest.TestCase):
    """Round-trip temporary keyctl entries without touching the default entry."""

    _keyctl_usable: bool

    @classmethod
    def setUpClass(cls) -> None:
        cls._keyctl_usable = _keyctl_roundtrip_available()

    def setUp(self) -> None:
        if not self._keyctl_usable:
            self.skipTest("keyctl user keyring is not readable in this environment")

    def _new_desc(self, prefix: str) -> str:
        return f"tndoor-selftest:{prefix}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    def test_roundtrip(self) -> None:
        desc = self._new_desc("new")
        vault = KeyctlVault(desc)
        try:
            payload = '{"email":"user@example.com","password":"pw"}'
            vault.write(payload)
            self.assertEqual(vault.read(), payload)
            updated = '{"email":"user@example.com","password":"pw2"}'
            vault.write(updated)
            self.assertEqual(vault.read(), updated)
            self.assertTrue(vault.delete())
            self.assertIsNone(vault.read())
            self.assertFalse(vault.delete())
        finally:
            with contextlib.suppress(VaultError):
                vault.delete()

    def test_legacy_desc_fallback(self) -> None:
        new_desc = self._new_desc("new")
        old_desc = self._new_desc("old")
        old_vault = KeyctlVault(old_desc)
        vault = KeyctlVault(new_desc, (old_desc,))
        try:
            payload = '{"email":"user@example.com","password":"pw"}'
            old_vault.write(payload)
            self.assertEqual(vault.read(), payload)
            self.assertTrue(vault.delete())
            self.assertIsNone(old_vault.read())
        finally:
            for temp in (old_vault, vault):
                with contextlib.suppress(VaultError):
                    temp.delete()


if __name__ == "__main__":
    unittest.main()
