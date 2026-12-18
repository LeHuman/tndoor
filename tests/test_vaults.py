"""Tests for platform vault backend selection and optional keyctl support."""

from __future__ import annotations

import os
import shutil
import sys
import unittest
import uuid

from my2n_door.vaults import KeyctlVault, LibsecretVault, WindowsCredentialVault, get_vault_backends


class VaultSelectionTests(unittest.TestCase):
    """Platform-specific backend ordering."""

    def test_backend_types(self) -> None:
        backends = get_vault_backends()
        if os.name == "nt":
            self.assertEqual([type(backend) for backend in backends], [WindowsCredentialVault])
        elif sys.platform.startswith("linux"):
            self.assertEqual([type(backend) for backend in backends], [LibsecretVault, KeyctlVault])
        else:
            self.assertEqual(backends, [])


@unittest.skipUnless(os.name != "nt" and shutil.which("keyctl"), "keyctl not available")
class KeyctlVaultTests(unittest.TestCase):
    """Round-trip a temporary keyctl entry without touching the default entry."""

    def test_roundtrip(self) -> None:
        desc = f"my2n-door-selftest:{os.getpid()}:{uuid.uuid4().hex[:8]}"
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


if __name__ == "__main__":
    unittest.main()
