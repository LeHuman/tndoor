"""OS credential vault backends for Windows and Linux.

Backends store an opaque UTF-8 payload (JSON produced by
:mod:`tndoor.credentials`) and never log or print secret values. Each backend
reads and deletes both the current ``tndoor`` identifiers and legacy
identifiers from earlier project names (``2ndoor`` and ``my2n-door``) so
existing installs keep working after renames.
"""

from __future__ import annotations

import ctypes
import importlib
import os
import re
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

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


def _is_windows() -> bool:
    """Return whether this process is running on Windows."""
    return os.name == "nt"


def _is_linux() -> bool:
    """Return whether this process is running on Linux."""
    return sys.platform.startswith("linux")


def _windows_last_error() -> int:
    """Return the calling thread's last Windows error code."""
    return ctypes.get_last_error()  # type: ignore[attr-defined]


def _windows_format_error(err: int) -> str:
    """Return the formatted Windows error message for ``err``."""
    return ctypes.FormatError(err).strip()  # type: ignore[attr-defined]


class VaultBackend(ABC):
    """A credential storage backend."""

    persistent: bool = True

    @property
    def label(self) -> str:
        """Return a human-readable backend name."""
        return "credential vault"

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

    persistent = True

    @property
    def label(self) -> str:
        """Return the backend's human-readable name."""
        return "Windows Credential Manager"

    def __init__(
        self,
        target: str = WINDOWS_TARGET,
        legacy_targets: Sequence[str] = (),
    ) -> None:
        self.target = target
        self.legacy_targets = tuple(legacy_targets)

    def _api(self) -> tuple[Any, type[Any]]:
        if not _is_windows():
            raise VaultUnavailable("Windows Credential Manager is only available on Windows")
        try:
            return _load_windows_api()
        except (AttributeError, OSError) as exc:
            raise VaultUnavailable(f"cannot load Windows Credential Manager API: {exc}") from None

    def _read_target(self, target: str) -> str | None:
        advapi32, credential_type = self._api()
        pcred = ctypes.POINTER(credential_type)()
        if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pcred)):
            err = _windows_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return None
            raise VaultError(f"CredReadW failed: {_windows_format_error(err)} (error {err})")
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
        cred = credential_type(
            Flags=0,
            Type=1,  # CRED_TYPE_GENERIC
            TargetName=self.target,
            Comment=VAULT_LABEL,
            CredentialBlobSize=len(data),
            CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)),
            Persist=2,  # CRED_PERSIST_LOCAL_MACHINE
            AttributeCount=0,
            Attributes=None,
            TargetAlias=None,
            UserName="tndoor",
        )
        if not advapi32.CredWriteW(ctypes.byref(cred), 0):
            err = _windows_last_error()
            raise VaultError(f"CredWriteW failed: {_windows_format_error(err)} (error {err})")

    def _delete_target(self, target: str) -> bool:
        advapi32, _ = self._api()
        if not advapi32.CredDeleteW(target, 1, 0):
            err = _windows_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return False
            raise VaultError(f"CredDeleteW failed: {_windows_format_error(err)} (error {err})")
        return True

    def delete(self) -> bool:
        deleted = self._delete_target(self.target)
        for legacy in self.legacy_targets:
            if self._delete_target(legacy):
                deleted = True
        return deleted


def _load_secret_gi() -> tuple[Any, type[Exception]] | None:
    """Import PyGObject's Secret module and its expected error type, if available."""
    try:
        gi = importlib.import_module("gi")
        gi.require_version("Secret", "1")
        secret = importlib.import_module("gi.repository.Secret")
        glib = importlib.import_module("gi.repository.GLib")
        return secret, glib.Error
    except (AttributeError, ImportError, ValueError):
        return None


class LibsecretVault(VaultBackend):
    """Linux Secret Service backend via PyGObject or the ``secret-tool`` helper."""

    persistent = True

    def __init__(self) -> None:
        self._mode: str | None = None
        self._Secret: Any = None
        self._glib_error: type[BaseException] = RuntimeError
        self._schema: Any = None
        self._legacy_schemas: list[Any] = []
        self._collection_path: str | None = None
        self._attrs = {"service": VAULT_SERVICE, "account": VAULT_ACCOUNT}
        self._legacy_attrs = [{"service": service, "account": VAULT_ACCOUNT} for service in LEGACY_VAULT_SERVICES]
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
        loaded_gi = _load_secret_gi()
        if loaded_gi is not None:
            secret, glib_error = loaded_gi
            try:
                service = secret.Service.get_sync(secret.ServiceFlags.NONE, None)
                service.load_collections_sync(None)
                collection = secret.Collection.for_alias_sync(service, "default", secret.CollectionFlags.NONE, None)
            except glib_error as exc:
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
            self._glib_error = glib_error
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
                check=False,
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

    def _read_gi(self) -> str | None:
        schemas = [(self._schema, self._attrs), *zip(self._legacy_schemas, self._legacy_attrs, strict=True)]
        try:
            for schema, attrs in schemas:
                value = self._Secret.password_lookup_sync(schema, attrs, None)
                if value:
                    return value
        except self._glib_error as exc:
            raise VaultError(f"libsecret lookup failed: {exc}") from None
        return None

    def _read_tool(self) -> str | None:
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

    def read(self) -> str | None:
        self._load()
        if self._mode == "gi":
            return self._read_gi()
        return self._read_tool()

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
            except self._glib_error as exc:
                raise VaultUnavailable(f"libsecret store failed: {exc}") from None
            if not ok:
                raise VaultError("libsecret store returned false")
            return
        proc = self._run_tool(
            ["store", "--label", VAULT_LABEL, "service", VAULT_SERVICE, "account", VAULT_ACCOUNT],
            input_text=payload,
        )
        if proc.returncode != 0:
            raise VaultUnavailable(proc.stderr.strip() or f"secret-tool store failed with exit code {proc.returncode}")

    def _delete_gi(self) -> bool:
        removed = False
        pairs = [(self._schema, self._attrs), *zip(self._legacy_schemas, self._legacy_attrs, strict=True)]
        for schema, attrs in pairs:
            try:
                existing = self._Secret.password_lookup_sync(schema, attrs, None)
                if not existing:
                    continue
                ok = self._Secret.password_clear_sync(schema, attrs, None)
            except self._glib_error as exc:
                raise VaultError(f"libsecret clear failed: {exc}") from None
            if not ok:
                raise VaultError("libsecret clear returned false")
            removed = True
        return removed

    def _delete_tool(self) -> bool:
        removed = False
        services = list(dict.fromkeys([VAULT_SERVICE, *LEGACY_VAULT_SERVICES]))
        for service in services:
            if self._lookup_tool(service) is None:
                continue
            proc = self._run_tool(["clear", "service", service, "account", VAULT_ACCOUNT])
            if proc.returncode != 0:
                raise VaultUnavailable(
                    proc.stderr.strip() or f"secret-tool clear failed with exit code {proc.returncode}"
                )
            removed = True
        return removed

    def delete(self) -> bool:
        self._load()
        if self._mode == "gi":
            return self._delete_gi()
        return self._delete_tool()


class KeyctlVault(VaultBackend):
    """Linux kernel user keyring backend via ``keyctl`` (cleared on reboot)."""

    persistent = False

    @property
    def label(self) -> str:
        """Return the backend's human-readable name."""
        return "Linux kernel keyring (keyctl)"

    def __init__(self, desc: str = KEYCTL_DESC, legacy_descs: Sequence[str] = ()) -> None:
        self.desc = desc
        self.legacy_descs = tuple(legacy_descs)
        self._tool: str | None = None

    def _load(self) -> None:
        if self._tool is not None:
            return
        if _is_windows():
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
                check=False,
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

    def _delete_all(self, desc: str | None = None) -> bool:
        target_desc = self.desc if desc is None else desc
        for attempt in range(100):
            key_id = self._search_id(target_desc)
            if key_id is None:
                return attempt > 0
            proc = self._run(["unlink", key_id, "@u"])
            if proc.returncode != 0:
                raise VaultError(proc.stderr.strip() or "keyctl unlink failed")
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
        removed = False
        for desc in (self.desc, *self.legacy_descs):
            removed = self._delete_all(desc) or removed
        return removed


def get_vault_backends() -> list[VaultBackend]:
    """Return the vault backends to try, in priority order, for this platform."""
    if _is_windows():
        return [WindowsCredentialVault(WINDOWS_TARGET, LEGACY_WINDOWS_TARGETS)]
    if _is_linux():
        return [LibsecretVault(), KeyctlVault(KEYCTL_DESC, LEGACY_KEYCTL_DESCS)]
    return []
