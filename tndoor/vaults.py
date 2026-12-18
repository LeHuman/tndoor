"""OS credential vault backends for Windows and Linux.

Backends store an opaque UTF-8 payload (JSON produced by
:mod:`tndoor.credentials`) and never log or print secret values. Each backend
reads and deletes both the current ``tndoor`` identifiers and legacy
identifiers from earlier project names (``2ndoor`` and ``my2n-door``) so
existing installs keep working after renames.
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from functools import lru_cache
from typing import Any, Sequence

from .constants import (
    KEYCTL_DESC,
    LEGACY_KEYCTL_DESCS,
    LEGACY_LIBSECRET_SCHEMAS,
    LEGACY_VAULT_SERVICES,
    LEGACY_WINDOWS_TARGETS,
    LIBSECRET_SCHEMA,
    VAULT_ACCOUNT,
    VAULT_LABEL,
    VAULT_SERVICE,
    WINDOWS_TARGET,
)
from .errors import VaultError, VaultUnavailable


class VaultBackend(ABC):
    """A credential storage backend."""

    label: str = "credential vault"
    persistent: bool = True

    @abstractmethod
    def read(self) -> str | None:
        """Return the stored payload, or ``None`` if no entry exists."""

    @abstractmethod
    def write(self, payload: str) -> None:
        """Store or replace the payload."""

    @abstractmethod
    def delete(self) -> bool:
        """Delete the stored entry and return whether one existed."""


@lru_cache(maxsize=1)
def _load_windows_api() -> tuple[Any, type[Any]]:
    """Load and configure the Windows Credential Manager functions."""
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return advapi32, CREDENTIALW


class WindowsCredentialVault(VaultBackend):
    """Windows Credential Manager generic credential."""

    label = "Windows Credential Manager"
    persistent = True

    def __init__(
        self,
        target: str = WINDOWS_TARGET,
        legacy_targets: Sequence[str] = (),
    ) -> None:
        self.target = target
        self.legacy_targets = tuple(legacy_targets)

    def _api(self) -> tuple[Any, type[Any]]:
        if os.name != "nt":
            raise VaultUnavailable("Windows Credential Manager is only available on Windows")
        try:
            return _load_windows_api()
        except Exception as exc:
            raise VaultUnavailable(f"cannot load Windows Credential Manager API: {exc}") from None

    def _read_target(self, target: str) -> str | None:
        advapi32, credential_type = self._api()
        pcred = ctypes.POINTER(credential_type)()
        if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pcred)):
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return None
            raise VaultError(f"CredReadW failed: {ctypes.FormatError(err).strip()} (error {err})")
        try:
            cred = pcred.contents
            size = cred.CredentialBlobSize
            if size == 0:
                return None
            raw = ctypes.string_at(cred.CredentialBlob, size)
            try:
                return raw.decode("utf-16-le")
            except UnicodeDecodeError as exc:
                raise VaultError(f"could not decode Windows Credential Manager secret: {exc}") from None
        finally:
            advapi32.CredFree(ctypes.cast(pcred, ctypes.c_void_p))

    def read(self) -> str | None:
        value = self._read_target(self.target)
        if value is not None:
            return value
        for legacy in self.legacy_targets:
            value = self._read_target(legacy)
            if value is not None:
                return value
        return None

    def write(self, payload: str) -> None:
        advapi32, credential_type = self._api()
        data = payload.encode("utf-16-le")
        buf = (ctypes.c_char * len(data)).from_buffer_copy(data)
        cred = credential_type()
        cred.Flags = 0
        cred.Type = 1  # CRED_TYPE_GENERIC
        cred.TargetName = self.target
        cred.Comment = VAULT_LABEL
        cred.CredentialBlobSize = len(data)
        cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
        cred.AttributeCount = 0
        cred.Attributes = None
        cred.TargetAlias = None
        cred.UserName = "tndoor"
        if not advapi32.CredWriteW(ctypes.byref(cred), 0):
            err = ctypes.get_last_error()
            raise VaultError(f"CredWriteW failed: {ctypes.FormatError(err).strip()} (error {err})")

    def _delete_target(self, target: str) -> bool:
        advapi32, _ = self._api()
        if not advapi32.CredDeleteW(target, 1, 0):
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return False
            raise VaultError(f"CredDeleteW failed: {ctypes.FormatError(err).strip()} (error {err})")
        return True

    def delete(self) -> bool:
        deleted = self._delete_target(self.target)
        for legacy in self.legacy_targets:
            if self._delete_target(legacy):
                deleted = True
        return deleted


def _load_secret_gi() -> Any | None:
    """Import PyGObject's Secret module, or return ``None`` when unavailable."""
    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("Secret", "1")
        from gi.repository import Secret  # type: ignore[import-not-found]

        return Secret
    except Exception:
        return None


class LibsecretVault(VaultBackend):
    """Linux Secret Service backend via PyGObject or the ``secret-tool`` helper."""

    persistent = True

    def __init__(self) -> None:
        self._mode: str | None = None
        self._Secret: Any = None
        self._schema: Any = None
        self._legacy_schemas: list[Any] = []
        self._collection_path: str | None = None
        self._attrs = {"service": VAULT_SERVICE, "account": VAULT_ACCOUNT}
        self._legacy_attrs = [
            {"service": service, "account": VAULT_ACCOUNT} for service in LEGACY_VAULT_SERVICES
        ]
        self._tool: str | None = None

    @property
    def label(self) -> str:
        """Human-readable backend name reflecting the active implementation."""
        if self._mode == "tool":
            return "Linux Secret Service (secret-tool)"
        return "Linux Secret Service (GNOME Keyring)"

    def _load(self) -> None:
        """Select the GI bindings or ``secret-tool`` and verify a default collection."""
        if self._mode is not None:
            return
        secret = _load_secret_gi()
        if secret is not None:
            try:
                service = secret.Service.get_sync(secret.ServiceFlags.NONE, None)
                service.load_collections_sync(None)
                collection = secret.Collection.for_alias_sync(
                    service, "default", secret.CollectionFlags.NONE, None
                )
            except Exception as exc:
                raise VaultUnavailable(f"libsecret error: {exc}") from None
            if collection is None:
                raise VaultUnavailable(
                    "no default keyring collection exists (create/unlock a login keyring, or use --store file)"
                )
            if collection.get_locked():
                raise VaultUnavailable("default keyring collection is locked")
            self._Secret = secret
            attribute_types = {
                "service": secret.SchemaAttributeType.STRING,
                "account": secret.SchemaAttributeType.STRING,
            }
            self._schema = secret.Schema.new(LIBSECRET_SCHEMA, secret.SchemaFlags.NONE, dict(attribute_types))
            self._legacy_schemas = [
                secret.Schema.new(schema_name, secret.SchemaFlags.NONE, dict(attribute_types))
                for schema_name in LEGACY_LIBSECRET_SCHEMAS
            ]
            self._collection_path = collection.get_object_path()
            self._mode = "gi"
            return
        tool = shutil.which("secret-tool")
        if tool:
            self._tool = tool
            self._mode = "tool"
            return
        raise VaultUnavailable("libsecret Python bindings and secret-tool are not installed")

    def _run_tool(self, args: list[str], input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        assert self._tool is not None
        try:
            return subprocess.run(
                [self._tool, *args],
                input=input_text,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            raise VaultUnavailable("secret-tool timed out (is the keyring unlocked?)") from None
        except OSError as exc:
            raise VaultUnavailable(f"secret-tool failed to run: {exc}") from None

    def _lookup_tool(self, service: str) -> str | None:
        proc = self._run_tool(["lookup", "service", service, "account", VAULT_ACCOUNT])
        if proc.returncode == 0:
            value = proc.stdout.rstrip("\r\n")
            return value if value else None
        stderr = proc.stderr.strip()
        lowered = stderr.lower()
        if proc.returncode == 1 and (not stderr or "not find" in lowered or "not found" in lowered):
            return None
        raise VaultUnavailable(stderr or f"secret-tool lookup failed with exit code {proc.returncode}")

    def read(self) -> str | None:
        self._load()
        if self._mode == "gi":
            try:
                value = self._Secret.password_lookup_sync(self._schema, self._attrs, None)
                if value:
                    return value
                for schema, attrs in zip(self._legacy_schemas, self._legacy_attrs):
                    value = self._Secret.password_lookup_sync(schema, attrs, None)
                    if value:
                        return value
            except Exception as exc:
                raise VaultError(f"libsecret lookup failed: {exc}") from None
            return None
        value = self._lookup_tool(VAULT_SERVICE)
        if value is not None:
            return value
        for service in LEGACY_VAULT_SERVICES:
            if service == VAULT_SERVICE:
                continue
            value = self._lookup_tool(service)
            if value is not None:
                return value
        return None

    def write(self, payload: str) -> None:
        self._load()
        if self._mode == "gi":
            try:
                ok = self._Secret.password_store_sync(
                    self._schema,
                    self._attrs,
                    self._collection_path,
                    VAULT_LABEL,
                    payload,
                    None,
                )
            except Exception as exc:
                raise VaultUnavailable(f"libsecret store failed: {exc}") from None
            if not ok:
                raise VaultError("libsecret store returned false")
            return
        proc = self._run_tool(
            ["store", "--label", VAULT_LABEL, "service", VAULT_SERVICE, "account", VAULT_ACCOUNT],
            input_text=payload,
        )
        if proc.returncode != 0:
            raise VaultUnavailable(
                proc.stderr.strip() or f"secret-tool store failed with exit code {proc.returncode}"
            )

    def delete(self) -> bool:
        self._load()
        if self._mode == "gi":
            removed = False
            pairs = [(self._schema, self._attrs), *zip(self._legacy_schemas, self._legacy_attrs)]
            for schema, attrs in pairs:
                try:
                    existing = self._Secret.password_lookup_sync(schema, attrs, None)
                    if not existing:
                        continue
                    ok = self._Secret.password_clear_sync(schema, attrs, None)
                except Exception as exc:
                    raise VaultError(f"libsecret clear failed: {exc}") from None
                if not ok:
                    raise VaultError("libsecret clear returned false")
                removed = True
            return removed
        removed = False
        services = list(dict.fromkeys([VAULT_SERVICE, *LEGACY_VAULT_SERVICES]))
        for service in services:
            proc = self._run_tool(["lookup", "service", service, "account", VAULT_ACCOUNT])
            if proc.returncode != 0:
                continue
            proc = self._run_tool(["clear", "service", service, "account", VAULT_ACCOUNT])
            if proc.returncode != 0:
                raise VaultUnavailable(
                    proc.stderr.strip() or f"secret-tool clear failed with exit code {proc.returncode}"
                )
            removed = True
        return removed


class KeyctlVault(VaultBackend):
    """Linux kernel user keyring backend via ``keyctl`` (cleared on reboot)."""

    label = "Linux kernel keyring (keyctl)"
    persistent = False

    def __init__(self, desc: str = KEYCTL_DESC, legacy_descs: Sequence[str] = ()) -> None:
        self.desc = desc
        self.legacy_descs = tuple(legacy_descs)
        self._tool: str | None = None

    def _load(self) -> None:
        if self._tool is not None:
            return
        if os.name == "nt":
            raise VaultUnavailable("keyctl is only available on Linux")
        tool = shutil.which("keyctl")
        if not tool:
            raise VaultUnavailable("keyctl not installed")
        self._tool = tool
        proc = self._run(["show", "@u"])
        if proc.returncode != 0:
            self._tool = None
            raise VaultUnavailable(proc.stderr.strip() or "cannot access Linux kernel user keyring")

    def _run(self, args: list[str], input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        assert self._tool is not None
        try:
            return subprocess.run(
                [self._tool, *args],
                input=input_text,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=10,
            )
        except subprocess.TimeoutExpired:
            raise VaultUnavailable("keyctl timed out") from None
        except OSError as exc:
            raise VaultUnavailable(f"keyctl failed to run: {exc}") from None

    def _search_id(self, desc: str | None = None) -> str | None:
        target_desc = self.desc if desc is None else desc
        proc = self._run(["search", "@u", "user", target_desc])
        if proc.returncode != 0:
            return None
        match = re.search(r"\b(\d+)\b", proc.stdout)
        return match.group(1) if match else None

    def read(self) -> str | None:
        self._load()
        for desc in (self.desc, *self.legacy_descs):
            key_id = self._search_id(desc)
            if key_id is None:
                continue
            proc = self._run(["pipe", key_id])
            if proc.returncode != 0:
                raise VaultError(proc.stderr.strip() or "keyctl pipe failed")
            return proc.stdout
        return None

    def _delete_all(self, desc: str | None = None) -> int:
        target_desc = self.desc if desc is None else desc
        removed = 0
        for _ in range(100):
            key_id = self._search_id(target_desc)
            if key_id is None:
                return removed
            proc = self._run(["unlink", key_id, "@u"])
            if proc.returncode != 0:
                raise VaultError(proc.stderr.strip() or "keyctl unlink failed")
            removed += 1
        raise VaultError("too many duplicate keyring entries")

    def write(self, payload: str) -> None:
        self._load()
        for desc in (self.desc, *self.legacy_descs):
            self._delete_all(desc)
        proc = self._run(["padd", "user", self.desc, "@u"], input_text=payload)
        if proc.returncode != 0:
            raise VaultUnavailable(proc.stderr.strip() or f"keyctl padd failed with exit code {proc.returncode}")

    def delete(self) -> bool:
        self._load()
        removed = 0
        for desc in (self.desc, *self.legacy_descs):
            removed += self._delete_all(desc)
        return removed > 0


def get_vault_backends() -> list[VaultBackend]:
    """Return the vault backends to try, in priority order, for this platform."""
    if os.name == "nt":
        return [WindowsCredentialVault(WINDOWS_TARGET, LEGACY_WINDOWS_TARGETS)]
    if sys.platform.startswith("linux"):
        return [LibsecretVault(), KeyctlVault(KEYCTL_DESC, LEGACY_KEYCTL_DESCS)]
    return []
