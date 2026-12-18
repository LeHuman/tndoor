"""Tests for platform vault backend selection and optional keyctl support."""

from __future__ import annotations

import os
import shutil
import sys
import unittest
import uuid

from tndoor.vaults import KeyctlVault, LibsecretVault, WindowsCredentialVault, get_vault_backends


class VaultSelectionTests(unittest.TestCase):
    """Platform-specific backend ordering."""

    def test_backend_types(self) -> None:
        backends = get_vault_backends()
        if os.name == "nt":
            self.assertEqual([type(backend) for backend in backends], [WindowsCredentialVault])
            self.assertEqual(
                backends[0].legacy_targets, ("2ndoor:credentials", "my2n-door:credentials")
            )
        elif sys.platform.startswith("linux"):
            self.assertEqual([type(backend) for backend in backends], [LibsecretVault, KeyctlVault])
            self.assertEqual(
                backends[1].legacy_descs, ("2ndoor:credentials", "my2n-door:credentials")
            )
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


@unittest.skipUnless(os.name != "nt" and shutil.which("keyctl"), "keyctl not available")
class KeyctlVaultTests(unittest.TestCase):
    """Round-trip temporary keyctl entries without touching the default entry."""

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
            try:
                vault.delete()
            except Exception:
                pass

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
                try:
                    temp.delete()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
