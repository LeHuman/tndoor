#!/usr/bin/env python3
"""Open a My2N-connected door from the command line via the My2N cloud API.

Credentials can come from:
  - user input (interactive prompt)
  - a local file (JSON or key=value lines)
  - the OS credential store:
      Windows: Credential Manager (generic credential)
      Linux:   Secret Service (GNOME Keyring / libsecret)
               or the kernel user keyring via keyctl (cleared on reboot)

By default (--source auto) it tries the OS vault, then the credentials file,
then prompts if running interactively.

Only use this for doors on your own account that you are allowed to open.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import getpass
import gzip
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

DEFAULT_BASE_URL = "https://my2n.com/"
AUTH_PATH = "middleware/api/mobile/v1/auth"
DEVICES_PATH = "middleware/api/mobile/v1/users/current/devices"
PHONEBOOK_PATH = "middleware/api/mvsdk/v1/phonebook-with-device-list"
OPEN_DOOR_PATH = "middleware/api/mvsdk/v1/users/current/open-door"
DEFAULT_SWITCH = 1
HTTP_TIMEOUT = 25
MAX_REDIRECTS = 5
USER_AGENT = "okhttp/4.12.0"
JSON_MEDIA_TYPE = "application/json; charset=UTF-8"  # app's Moshi converter (i85.b)

VAULT_SERVICE = "my2n-door"
VAULT_ACCOUNT = "credentials"
VAULT_LABEL = "My2N door credentials"
WINDOWS_TARGET = "my2n-door:credentials"
KEYCTL_DESC = "my2n-door:credentials"

COMMANDS = ("open", "list", "setup", "forget")


class My2nError(Exception):
    """User-facing error."""


class CredentialError(My2nError):
    """Credentials could not be loaded/parsed/stored."""


class VaultError(CredentialError):
    """An OS credential vault operation failed."""


class VaultUnavailable(VaultError):
    """This vault backend is not usable on this system/session."""


class ApiError(My2nError):
    """My2N cloud API call failed."""


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _ci_get(mapping: Any, *names: str) -> Any:
    """Case-insensitive dict lookup; returns the first present name's value."""
    if not isinstance(mapping, dict):
        return None
    for name in names:
        if name in mapping:
            return mapping[name]
    lowered = {str(k).lower(): v for k, v in mapping.items() if isinstance(k, str)}
    for name in names:
        key = name.lower()
        if key in lowered:
            return lowered[key]
    return None


def normalize_base_url(url: Optional[str]) -> str:
    """Mirror the app's it9.a base URL normalizer (case-sensitive prefix checks)."""
    value = (url or "").strip() or DEFAULT_BASE_URL
    if not value.startswith("https://"):
        if value.startswith("http://"):
            value = value.replace("http://", "https://", 1)
        else:
            value = "https://" + value
    if not value.endswith("/"):
        value += "/"
    value = value.replace("middleware/api/hipmo/", "")
    value = value.replace("middleware/api/hipmc/v1/", "")
    return value


def default_file_path() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "my2n-door" / "credentials.json"
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "my2n-door" / "credentials.json"


def _normalize_credentials(obj: Any, where: str) -> dict:
    if not isinstance(obj, dict):
        raise CredentialError(f"{where}: expected a JSON object with email and password")
    email = _ci_get(obj, "email", "username", "user")
    password = _ci_get(obj, "password")
    if not isinstance(email, str) or not email.strip():
        raise CredentialError(f"{where}: missing email")
    if not isinstance(password, str) or password == "":
        raise CredentialError(f"{where}: missing password")
    out: dict = {"email": email.strip(), "password": password}

    device = _ci_get(obj, "device", "device_id", "default_device")
    if device is not None and str(device).strip():
        out["device"] = str(device).strip()

    switch = _ci_get(obj, "switch", "default_switch")
    if switch is not None and str(switch).strip() != "":
        if isinstance(switch, bool):
            raise CredentialError(f"{where}: switch must be a positive integer")
        try:
            sw = int(switch)
        except (TypeError, ValueError):
            raise CredentialError(f"{where}: switch must be a positive integer") from None
        if sw < 1:
            raise CredentialError(f"{where}: switch must be >= 1")
        out["switch"] = sw

    base_url = _ci_get(obj, "base_url", "baseurl", "api_url", "apiurl")
    if isinstance(base_url, str) and base_url.strip():
        out["base_url"] = normalize_base_url(base_url)
    return out


def parse_credentials_text(text: str, where: str = "credentials") -> dict:
    text = text.lstrip("\ufeff")
    if not text.strip():
        raise CredentialError(f"{where}: empty credentials")

    parsed_json = False
    data: Any = None
    try:
        data = json.loads(text)
        parsed_json = True
    except json.JSONDecodeError as exc:
        if text.lstrip().startswith(("{", "[")):
            raise CredentialError(f"{where}: invalid JSON: {exc}") from None
    if parsed_json:
        return _normalize_credentials(data, where)

    data = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
        elif ":" in line:
            key, _, value = line.partition(":")
        else:
            raise CredentialError(f"{where}: line {lineno}: expected key=value")
        key = key.strip().lower().replace("-", "_")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key in ("email", "username", "user"):
            data["email"] = value
        elif key in ("password", "pass"):
            data["password"] = value
        elif key in ("device", "device_id", "default_device"):
            data["device"] = value
        elif key in ("switch", "default_switch"):
            data["switch"] = value
        elif key in ("base_url", "baseurl", "api_url", "apiurl"):
            data["base_url"] = value
        else:
            raise CredentialError(f"{where}: line {lineno}: unknown field {key!r}")
    return _normalize_credentials(data, where)


def read_file_credentials(path: Path) -> dict:
    p = Path(path).expanduser()
    try:
        text = p.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CredentialError(f"credentials file not found: {p}") from None
    except OSError as exc:
        raise CredentialError(f"cannot read credentials file {p}: {exc}") from None
    if os.name != "nt":
        try:
            mode = stat.S_IMODE(p.stat().st_mode)
            if mode & 0o077:
                print(
                    f"warning: {p} is accessible by other users (mode {mode:03o}); run: chmod 600 {p}",
                    file=sys.stderr,
                )
        except OSError:
            pass
    return parse_credentials_text(text, str(p))


def write_file_credentials(path: Path, creds: dict) -> Path:
    p = Path(path).expanduser()
    try:
        parent_existed = p.parent.exists()
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt" and (not parent_existed or p.parent == default_file_path().parent):
            try:
                os.chmod(p.parent, 0o700)
            except OSError:
                pass
        data = {k: creds[k] for k in ("email", "password", "device", "switch", "base_url") if k in creds}
        text = json.dumps(data, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".credentials.", suffix=".tmp", dir=str(p.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            if os.name != "nt":
                os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, p)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        if os.name != "nt":
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
    except OSError as exc:
        raise CredentialError(f"cannot write credentials file {p}: {exc}") from None
    return p


def delete_file_credentials(path: Path) -> bool:
    p = Path(path).expanduser()
    try:
        p.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise CredentialError(f"cannot remove credentials file {p}: {exc}") from None


def prompt_credentials() -> dict:
    try:
        email = input("My2N email: ").strip()
        password = getpass.getpass("My2N password: ")
    except (EOFError, KeyboardInterrupt):
        raise CredentialError("cancelled") from None
    if not email:
        raise CredentialError("email is required")
    if not password:
        raise CredentialError("password is required")
    return {"email": email, "password": password}


# ---------------------------------------------------------------------------
# OS credential vaults
# ---------------------------------------------------------------------------


class VaultBackend:
    label = "credential vault"
    persistent = True

    def read(self) -> Optional[str]:
        raise NotImplementedError

    def write(self, payload: str) -> None:
        raise NotImplementedError

    def delete(self) -> bool:
        raise NotImplementedError


_WINDOWS_API = None


def _load_windows_api():
    global _WINDOWS_API
    if _WINDOWS_API is not None:
        return _WINDOWS_API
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

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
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
    _WINDOWS_API = (advapi32, CREDENTIALW)
    return _WINDOWS_API


class WindowsCredentialVault(VaultBackend):
    label = "Windows Credential Manager"
    persistent = True

    def __init__(self, target: str = WINDOWS_TARGET):
        self.target = target

    def _api(self):
        if os.name != "nt":
            raise VaultUnavailable("Windows Credential Manager is only available on Windows")
        try:
            return _load_windows_api()
        except Exception as exc:
            raise VaultUnavailable(f"cannot load Windows Credential Manager API: {exc}") from None

    def read(self) -> Optional[str]:
        advapi32, CREDENTIALW = self._api()
        pcred = ctypes.POINTER(CREDENTIALW)()
        if not advapi32.CredReadW(self.target, 1, 0, ctypes.byref(pcred)):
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

    def write(self, payload: str) -> None:
        advapi32, CREDENTIALW = self._api()
        data = payload.encode("utf-16-le")
        buf = (ctypes.c_char * len(data)).from_buffer_copy(data)
        cred = CREDENTIALW()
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
        cred.UserName = "my2n-door"
        if not advapi32.CredWriteW(ctypes.byref(cred), 0):
            err = ctypes.get_last_error()
            raise VaultError(f"CredWriteW failed: {ctypes.FormatError(err).strip()} (error {err})")

    def delete(self) -> bool:
        advapi32, _ = self._api()
        if not advapi32.CredDeleteW(self.target, 1, 0):
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return False
            raise VaultError(f"CredDeleteW failed: {ctypes.FormatError(err).strip()} (error {err})")
        return True


def _load_secret_gi():
    try:
        import gi  # type: ignore

        gi.require_version("Secret", "1")
        from gi.repository import Secret  # type: ignore

        return Secret
    except Exception:
        return None


class LibsecretVault(VaultBackend):
    persistent = True

    def __init__(self):
        self._mode: Optional[str] = None
        self._Secret = None
        self._schema = None
        self._collection_path: Optional[str] = None
        self._attrs = {"service": VAULT_SERVICE, "account": VAULT_ACCOUNT}
        self._tool: Optional[str] = None

    @property
    def label(self) -> str:
        if self._mode == "tool":
            return "Linux Secret Service (secret-tool)"
        return "Linux Secret Service (GNOME Keyring)"

    def _load(self) -> None:
        if self._mode is not None:
            return
        Secret = _load_secret_gi()
        if Secret is not None:
            try:
                service = Secret.Service.get_sync(Secret.ServiceFlags.NONE, None)
                service.load_collections_sync(None)
                col = Secret.Collection.for_alias_sync(
                    service, "default", Secret.CollectionFlags.NONE, None
                )
            except Exception as exc:
                raise VaultUnavailable(f"libsecret error: {exc}") from None
            if col is None:
                raise VaultUnavailable(
                    "no default keyring collection exists (create/unlock a login keyring, or use --store file)"
                )
            if col.get_locked():
                raise VaultUnavailable("default keyring collection is locked")
            self._Secret = Secret
            self._schema = Secret.Schema.new(
                "com.my2n-door.credentials",
                Secret.SchemaFlags.NONE,
                {
                    "service": Secret.SchemaAttributeType.STRING,
                    "account": Secret.SchemaAttributeType.STRING,
                },
            )
            self._collection_path = col.get_object_path()
            self._mode = "gi"
            return
        tool = shutil.which("secret-tool")
        if tool:
            self._tool = tool
            self._mode = "tool"
            return
        raise VaultUnavailable("libsecret Python bindings and secret-tool are not installed")

    def _run_tool(self, args: list, input_text: Optional[str] = None):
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

    def read(self) -> Optional[str]:
        self._load()
        if self._mode == "gi":
            try:
                value = self._Secret.password_lookup_sync(self._schema, self._attrs, None)
            except Exception as exc:
                raise VaultError(f"libsecret lookup failed: {exc}") from None
            return value if value else None
        proc = self._run_tool(["lookup", "service", VAULT_SERVICE, "account", VAULT_ACCOUNT])
        if proc.returncode == 0:
            value = proc.stdout.rstrip("\r\n")
            return value if value else None
        stderr = proc.stderr.strip()
        lowered = stderr.lower()
        if proc.returncode == 1 and (not stderr or "not find" in lowered or "not found" in lowered):
            return None
        raise VaultUnavailable(stderr or f"secret-tool lookup failed with exit code {proc.returncode}")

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
            [
                "store",
                "--label",
                VAULT_LABEL,
                "service",
                VAULT_SERVICE,
                "account",
                VAULT_ACCOUNT,
            ],
            input_text=payload,
        )
        if proc.returncode != 0:
            raise VaultUnavailable(proc.stderr.strip() or f"secret-tool store failed with exit code {proc.returncode}")

    def delete(self) -> bool:
        self._load()
        if self._mode == "gi":
            try:
                existing = self._Secret.password_lookup_sync(self._schema, self._attrs, None)
                if not existing:
                    return False
                ok = self._Secret.password_clear_sync(self._schema, self._attrs, None)
            except Exception as exc:
                raise VaultError(f"libsecret clear failed: {exc}") from None
            if not ok:
                raise VaultError("libsecret clear returned false")
            return True
        proc = self._run_tool(["lookup", "service", VAULT_SERVICE, "account", VAULT_ACCOUNT])
        if proc.returncode != 0:
            return False
        proc = self._run_tool(["clear", "service", VAULT_SERVICE, "account", VAULT_ACCOUNT])
        if proc.returncode != 0:
            raise VaultUnavailable(proc.stderr.strip() or f"secret-tool clear failed with exit code {proc.returncode}")
        return True


class KeyctlVault(VaultBackend):
    label = "Linux kernel keyring (keyctl)"
    persistent = False

    def __init__(self, desc: str = KEYCTL_DESC):
        self.desc = desc
        self._tool: Optional[str] = None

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

    def _run(self, args: list, input_text: Optional[str] = None):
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

    def _search_id(self) -> Optional[str]:
        proc = self._run(["search", "@u", "user", self.desc])
        if proc.returncode != 0:
            return None
        match = re.search(r"\b(\d+)\b", proc.stdout)
        return match.group(1) if match else None

    def read(self) -> Optional[str]:
        self._load()
        kid = self._search_id()
        if kid is None:
            return None
        proc = self._run(["pipe", kid])
        if proc.returncode != 0:
            raise VaultError(proc.stderr.strip() or "keyctl pipe failed")
        return proc.stdout

    def _delete_all(self) -> int:
        removed = 0
        for _ in range(100):
            kid = self._search_id()
            if kid is None:
                return removed
            proc = self._run(["unlink", kid, "@u"])
            if proc.returncode != 0:
                raise VaultError(proc.stderr.strip() or "keyctl unlink failed")
            removed += 1
        raise VaultError("too many duplicate keyring entries")

    def write(self, payload: str) -> None:
        self._load()
        self._delete_all()
        proc = self._run(["padd", "user", self.desc, "@u"], input_text=payload)
        if proc.returncode != 0:
            raise VaultUnavailable(proc.stderr.strip() or f"keyctl padd failed with exit code {proc.returncode}")

    def delete(self) -> bool:
        self._load()
        return self._delete_all() > 0


def get_vault_backends() -> list:
    if os.name == "nt":
        return [WindowsCredentialVault()]
    if sys.platform.startswith("linux"):
        return [LibsecretVault(), KeyctlVault()]
    return []


def _serialize_creds(creds: dict) -> str:
    data = {k: creds[k] for k in ("email", "password", "device", "switch", "base_url") if k in creds}
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True)


def read_vault():
    reasons = []
    for backend in get_vault_backends():
        try:
            payload = backend.read()
        except VaultError as exc:
            reasons.append(f"{backend.label}: {exc}")
            continue
        if not payload:
            continue
        try:
            obj = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise CredentialError(f"credentials stored in {backend.label} are not valid JSON: {exc}") from None
        creds = _normalize_credentials(obj, backend.label)
        return creds, backend, reasons
    return None, None, reasons


def write_vault(creds: dict, require_persistent: bool = False) -> VaultBackend:
    payload = _serialize_creds(creds)
    reasons = []
    for backend in get_vault_backends():
        if require_persistent and not backend.persistent:
            reasons.append(f"{backend.label}: not persistent across reboot")
            continue
        try:
            backend.write(payload)
            return backend
        except VaultError as exc:
            reasons.append(f"{backend.label}: {exc}")
    raise VaultError("; ".join(reasons) if reasons else "no OS credential vault available on this platform")


def delete_vault():
    removed = []
    errors = []
    for backend in get_vault_backends():
        try:
            if backend.delete():
                removed.append(backend.label)
        except VaultUnavailable:
            continue
        except VaultError as exc:
            errors.append(f"{backend.label}: {exc}")
    return removed, errors


# ---------------------------------------------------------------------------
# Credential resolution
# ---------------------------------------------------------------------------


def load_credentials(source: str, file_path: Optional[str]):
    if source == "prompt":
        return prompt_credentials(), "user input"
    if source == "file":
        path = Path(file_path).expanduser() if file_path else default_file_path()
        return read_file_credentials(path), f"file {path}"
    if source == "vault":
        creds, backend, reasons = read_vault()
        if creds is not None and backend is not None:
            return creds, backend.label
        msg = "no stored credentials found in OS credential vault"
        if reasons:
            msg += " (" + "; ".join(reasons) + ")"
        raise CredentialError(msg)

    # auto: OS vault -> file -> interactive prompt
    creds, backend, reasons = read_vault()
    if creds is not None and backend is not None:
        return creds, backend.label
    path = Path(file_path).expanduser() if file_path else default_file_path()
    try:
        exists = path.exists()
    except OSError:
        exists = False
    if exists:
        return read_file_credentials(path), f"file {path}"
    if sys.stdin.isatty():
        print("No stored My2N credentials found; enter them now.", file=sys.stderr)
        return prompt_credentials(), "user input"
    vault_detail = "; ".join(reasons) if reasons else "not available"
    raise CredentialError(
        f"no My2N credentials found (vault: {vault_detail}; file: {path} not found). "
        "Run `my2n-door setup`, pass --source prompt, or use --file PATH."
    )


def resolve_base_url(cli_base_url: Optional[str], creds: dict) -> str:
    if cli_base_url:
        return normalize_base_url(cli_base_url)
    if creds.get("base_url"):
        return normalize_base_url(creds["base_url"])
    return DEFAULT_BASE_URL


# ---------------------------------------------------------------------------
# My2N API
# ---------------------------------------------------------------------------


def _compact_json(obj: Any) -> bytes:
    """Serialize like Moshi's generated adapters: compact, field order preserved, raw UTF-8."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _origin(parts: urllib.parse.SplitResult):
    scheme = parts.scheme.lower()
    port = parts.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, (parts.hostname or "").lower(), port


def _proxy_for(scheme: str, host: str):
    try:
        proxies = urllib.request.getproxies()
        if not proxies or urllib.request.proxy_bypass(host):
            return None
        raw = proxies.get(scheme) or proxies.get("all")
    except Exception:
        return None
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    p = urllib.parse.urlsplit(raw)
    if not p.hostname:
        return None
    auth = None
    if p.username is not None:
        user = urllib.parse.unquote(p.username)
        password = urllib.parse.unquote(p.password or "")
        auth = f"{user}:{password}"
    port = p.port or (443 if p.scheme.lower() == "https" else 80)
    return p.hostname, port, auth


def _ordered_headers(parts: urllib.parse.SplitResult, app_headers, data: Optional[bytes]):
    """Lay out headers like Retrofit, OkHttp BridgeInterceptor, and the app's traceparent interceptor."""
    # Retrofit @Header values come first; BridgeInterceptor then appends Content-Type and
    # Content-Length (OkHttp's Request.Builder.header() removes any existing name and appends).
    final = list(app_headers)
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
    final.append(("Host", host))
    final.append(("Connection", "Keep-Alive"))
    final.append(("Accept-Encoding", "gzip"))
    final.append(("User-Agent", USER_AGENT))
    # el4.a adds the cl4 network interceptor, which appends a W3C traceparent to every API request.
    final.append(("traceparent", "00-" + uuid.uuid4().hex + "-" + uuid.uuid4().hex[:16] + "-01"))
    return final


def _single_http_request(
    method: str, url: str, app_headers, data: Optional[bytes], timeout: int
):
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise ApiError(f"invalid My2N URL: {url}")
    try:
        port = parts.port
    except ValueError:
        raise ApiError(f"invalid port in My2N URL: {url}") from None
    host = parts.hostname
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    headers = _ordered_headers(parts, app_headers, data)

    if scheme == "https":
        context = ssl.create_default_context()
        proxy = _proxy_for(scheme, host)
        if proxy:
            p_host, p_port, p_auth = proxy
            conn = http.client.HTTPSConnection(p_host, p_port, timeout=timeout, context=context)
            tunnel_headers = {}
            if p_auth:
                token = base64.b64encode(p_auth.encode("utf-8")).decode("ascii")
                tunnel_headers["Proxy-Authorization"] = "Basic " + token
            conn.set_tunnel(host, port or 443, headers=tunnel_headers)
        else:
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        for name, value in headers:
            conn.putheader(name, value)
        conn.endheaders(data)
        resp = conn.getresponse()
        status = resp.status
        resp_headers = {k: v for k, v in resp.getheaders()}
        body = resp.read()
    except (TimeoutError, socket.timeout):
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
    finally:
        conn.close()

    encoding = _ci_get(resp_headers, "Content-Encoding")
    if body and isinstance(encoding, str) and "gzip" in encoding.lower():
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError):
            pass
    return status, resp_headers, body


def _http_request(
    method: str,
    url: str,
    headers,
    data: Optional[bytes] = None,
    timeout: int = HTTP_TIMEOUT,
):
    current_method = method
    current_url = url
    current_headers = list(headers)
    current_data = data
    for _ in range(MAX_REDIRECTS + 1):
        status, resp_headers, body = _single_http_request(
            current_method, current_url, current_headers, current_data, timeout
        )
        if status not in (301, 302, 303, 307, 308):
            return status, resp_headers, body
        location = _ci_get(resp_headers, "Location")
        if not isinstance(location, str) or not location.strip():
            return status, resp_headers, body
        new_url = urllib.parse.urljoin(current_url, location.strip())
        try:
            old_parts = urllib.parse.urlsplit(current_url)
            new_parts = urllib.parse.urlsplit(new_url)
            if _origin(new_parts)[0] not in ("http", "https") or not new_parts.hostname:
                return status, resp_headers, body
            origin_changed = _origin(old_parts) != _origin(new_parts)
        except ValueError:
            return status, resp_headers, body
        if status in (301, 302, 303) and current_method not in ("GET", "HEAD"):
            current_method = "GET"
            current_data = None
            current_headers = [
                (k, v)
                for k, v in current_headers
                if k.lower() not in ("content-type", "content-length", "transfer-encoding")
            ]
        if origin_changed:
            current_headers = [
                (k, v) for k, v in current_headers if k.lower() != "authorization"
            ]
        current_url = new_url
    raise ApiError(f"too many redirects from My2N ({url})")


def _try_json(body: bytes) -> Any:
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _error_detail(body: bytes) -> str:
    obj = _try_json(body)
    if isinstance(obj, dict):
        parts = []
        for key in ("errorCode", "message", "error", "error_description", "title", "detail"):
            value = _ci_get(obj, key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                part = str(value).strip()
                if part not in parts:
                    parts.append(part)
        if parts:
            return " - ".join(parts)
    if body:
        text = body.decode("utf-8", errors="replace").strip()
        text = " ".join(text.split())
        if text:
            return text[:300]
    return ""


def api_login(base_url: str, email: str, password: str) -> str:
    url = base_url + AUTH_PATH
    # Moshi AuthRequest adapter writes {"username":...,"password":...} in this order.
    payload = _compact_json({"username": email, "password": password})
    status, _, body = _http_request("POST", url, [], data=payload)
    if 200 <= status < 300:
        obj = _try_json(body)
        token = None
        if isinstance(obj, dict):
            token = _ci_get(obj, "accessToken", "access_token", "token")
        if not isinstance(token, str) or not token.strip():
            raise ApiError("login response did not contain an access token")
        return token.strip()
    detail = _error_detail(body)
    if status == 401:
        msg = "login failed (HTTP 401): invalid email or password"
    elif status == 403:
        msg = "login failed (HTTP 403): account rejected the login"
    else:
        msg = f"login failed (HTTP {status})"
    if detail:
        msg += f" [{detail}]"
    raise ApiError(msg)


def auth_headers(token: str) -> list:
    # Mirrors yc8.c(): "ory_..." tokens use Authorization: Bearer, others x-api-key.
    if token.startswith("ory_"):
        return [("Authorization", "Bearer " + token)]
    return [("x-api-key", token)]


def _extract_service_credentials(services: Any) -> Optional[dict]:
    if not isinstance(services, dict):
        return None
    entry = _ci_get(services, "CREDENTIALS")
    if not isinstance(entry, dict):
        return None
    cid = _ci_get(entry, "id")
    pwd = _ci_get(entry, "password")
    if cid is None or pwd is None:
        return None
    cid_s = str(cid).strip()
    pwd_s = str(pwd)
    if not cid_s or pwd_s == "":
        return None
    return {"id": cid_s, "password": pwd_s}


def api_list_devices(base_url: str, token: str) -> list:
    url = base_url + DEVICES_PATH + "?limit=1000&offset=0"
    status, _, body = _http_request("GET", url, auth_headers(token))
    if not (200 <= status < 300):
        msg = f"could not list devices (HTTP {status})"
        if status in (401, 403):
            msg += ": token was rejected"
        detail = _error_detail(body)
        if detail:
            msg += f": {detail}"
        raise ApiError(msg)
    obj = _try_json(body)
    raw_devices: Any = None
    if isinstance(obj, list):
        raw_devices = obj
    elif isinstance(obj, dict):
        raw_devices = _ci_get(obj, "results", "devices", "items")
        if isinstance(raw_devices, dict):
            raw_devices = _ci_get(raw_devices, "results", "devices", "items")
    if not isinstance(raw_devices, list):
        raise ApiError("unexpected device list response from My2N")
    devices = []
    for item in raw_devices:
        if not isinstance(item, dict):
            continue
        did = _ci_get(item, "id")
        name = _ci_get(item, "name")
        dtype = _ci_get(item, "type")
        cred = _extract_service_credentials(_ci_get(item, "services"))
        devices.append(
            {
                "id": "" if did is None else str(did),
                "name": "" if name is None else str(name),
                "type": "" if dtype is None else str(dtype),
                "credentials": cred,
                "openable": cred is not None,
            }
        )
    return devices


def api_phonebook(base_url: str, credentials: dict) -> list:
    """List the access devices (doors/intercoms) reachable through a mobile device's credentials."""
    url = base_url + PHONEBOOK_PATH
    headers = [("Authorization", _basic_auth(credentials["id"], credentials["password"]))]
    status, _, body = _http_request("GET", url, headers)
    if not (200 <= status < 300):
        if status == 401:
            msg = "could not load door devices (HTTP 401): device credentials were rejected"
        else:
            msg = f"could not load door devices (HTTP {status})"
            detail = _error_detail(body)
            if detail:
                msg += f": {detail}"
        raise ApiError(msg)
    obj = _try_json(body)
    raw_devices: Any = None
    if isinstance(obj, dict):
        raw_devices = _ci_get(obj, "devices", "results", "items")
    elif isinstance(obj, list):
        raw_devices = obj
    if not isinstance(raw_devices, list):
        raise ApiError("unexpected door device list response from My2N")

    doors = []
    for item in raw_devices:
        if not isinstance(item, dict):
            continue
        did = _ci_get(item, "deviceId", "id")
        did_s = "" if did is None else str(did).strip()
        if not did_s:
            continue
        name = _ci_get(item, "name")
        features_raw = _ci_get(item, "features")
        features = [str(f) for f in features_raw] if isinstance(features_raw, list) else []
        if isinstance(features_raw, list):
            openable = any(f.upper() == "UNLOCK_OVER_API" for f in features)
        else:
            openable = True
        switches = []
        raw_switches = _ci_get(item, "switches")
        if isinstance(raw_switches, list):
            for sw in raw_switches:
                if not isinstance(sw, dict):
                    continue
                raw_index = _ci_get(sw, "index")
                try:
                    index = int(raw_index)
                except (TypeError, ValueError):
                    continue
                sw_name = _ci_get(sw, "name")
                dtmf = _ci_get(sw, "dtmfCode", "dtmf_code")
                switches.append(
                    {
                        "index": index,
                        "name": "" if sw_name is None else str(sw_name),
                        "dtmf_code": None if dtmf is None else str(dtmf),
                    }
                )
        switches.sort(key=lambda s: s["index"])
        doors.append(
            {
                "id": did_s,
                "name": "" if name is None else str(name),
                "features": features,
                "switches": switches,
                "openable": openable,
            }
        )
    return doors


def _basic_auth(cred_id: str, cred_password: str) -> str:
    try:
        raw = f"{cred_id}:{cred_password}".encode("iso-8859-1")
    except UnicodeEncodeError:
        raise ApiError("device credentials contain characters outside ISO-8859-1; cannot build Basic auth") from None
    return "Basic " + base64.b64encode(raw).decode("ascii")


def api_open_door(base_url: str, credentials: dict, device_id: str, switch: int) -> None:
    url = base_url + OPEN_DOOR_PATH
    # z32.c declares @Header("Authorization") before @Body; BridgeInterceptor adds Content-Type/Length after.
    headers = [("Authorization", _basic_auth(credentials["id"], credentials["password"]))]
    # Moshi OpenDoorRequest adapter writes {"deviceId":"...","switch":N} in this order.
    # device_id is the access device id from phonebook-with-device-list (not the mobile API device id).
    payload = _compact_json({"deviceId": str(device_id), "switch": int(switch)})
    status, _, body = _http_request("POST", url, headers, data=payload)
    if 200 <= status < 300:
        return
    obj = _try_json(body)
    code = None
    if isinstance(obj, dict):
        ec = _ci_get(obj, "errorCode", "error_code")
        if isinstance(ec, (str, int)):
            code = str(ec).strip()
    detail = _error_detail(body)
    if status == 403:
        if code == "IV78":
            msg = "door not authorized (IV78): this account/device is not allowed to open the door"
        elif code == "IV79":
            msg = "door switch not supported (IV79); try a different --switch"
        else:
            msg = "door open forbidden (HTTP 403)"
            if detail:
                msg += f": {detail}"
        raise ApiError(msg)
    if status == 401:
        msg = "door open unauthorized (HTTP 401): device credentials were rejected"
    elif status in (500, 503):
        msg = f"My2N door service is temporarily unavailable (HTTP {status})"
    elif status == 504:
        msg = "door open timed out at My2N (HTTP 504)"
    else:
        msg = f"door open failed (HTTP {status})"
    if detail and status != 403:
        msg += f": {detail}"
    raise ApiError(msg)


# ---------------------------------------------------------------------------
# Device selection / display
# ---------------------------------------------------------------------------


def _fmt_device(device: dict) -> str:
    name = device["name"] or "(unnamed)"
    return f"{name} (id {device['id']})" if device["id"] else name


def resolve_device(devices: list, spec: str) -> dict:
    spec = str(spec).strip()
    if not spec:
        raise My2nError("device selector is empty")
    for device in devices:
        if device["id"] == spec:
            return device
    name_matches = [d for d in devices if d["name"].strip().lower() == spec.lower()]
    if len(name_matches) == 1:
        return name_matches[0]
    if len(name_matches) > 1:
        ids = ", ".join(d["id"] for d in name_matches)
        raise My2nError(f"multiple devices are named {spec!r} (ids: {ids}); use the device id")
    if spec.isdigit():
        index = int(spec)
        if 1 <= index <= len(devices):
            return devices[index - 1]
    raise My2nError(f"device {spec!r} not found; run `my2n-door list` to see devices")


def resolve_target(targets: list, spec: str) -> dict:
    try:
        return resolve_device(targets, spec)
    except My2nError:
        spec_s = str(spec).strip()
        mobile_matches = [t for t in targets if t.get("mobile_id") == spec_s]
        if len(mobile_matches) == 1:
            return mobile_matches[0]
        if len(mobile_matches) > 1:
            ids = ", ".join(t["id"] for t in mobile_matches)
            raise My2nError(
                f"multiple door devices belong to mobile device {spec!r} (ids: {ids}); use the door device id"
            ) from None
        raise


def _ensure_openable(device: dict) -> None:
    if not device.get("openable") or not device.get("credentials"):
        raise My2nError(f"device {_fmt_device(device)} does not offer API door opening")


def _prompt_openable_device(openable: list) -> dict:
    print("Openable door devices:")
    for index, device in enumerate(openable, 1):
        print(f"  {index}) {device['name'] or '(unnamed)'} (id {device['id']})")
    for _ in range(3):
        try:
            raw = input(f"Choose device [1-{len(openable)}]: ").strip()
        except EOFError:
            break
        if raw.isdigit():
            index = int(raw)
            if 1 <= index <= len(openable):
                return openable[index - 1]
        try:
            device = resolve_target(openable, raw)
            return device
        except My2nError:
            pass
        print("Invalid choice.", file=sys.stderr)
    raise My2nError("no device selected")


def _prompt_setup_default(openable: list) -> Optional[dict]:
    print("Openable door devices:")
    for index, device in enumerate(openable, 1):
        print(f"  {index}) {device['name'] or '(unnamed)'} (id {device['id']})")
    try:
        raw = input(f"Default device [1-{len(openable)}, Enter to skip]: ").strip()
    except EOFError:
        return None
    if not raw:
        return None
    if raw.isdigit():
        index = int(raw)
        if 1 <= index <= len(openable):
            return openable[index - 1]
    try:
        return resolve_target(openable, raw)
    except My2nError as exc:
        print(f"warning: {exc}; no default device saved", file=sys.stderr)
        return None


def choose_target_for_open(targets: list, cli_spec: Optional[str], stored_spec: Optional[str]) -> dict:
    openable = [d for d in targets if d["openable"]]
    if cli_spec is not None:
        target = resolve_target(targets, cli_spec)
        _ensure_openable(target)
        return target
    if stored_spec is not None:
        try:
            target = resolve_target(targets, stored_spec)
        except My2nError as exc:
            raise My2nError(
                f"stored default door device {stored_spec!r} could not be resolved: {exc}. "
                "Run `my2n-door list` or `my2n-door setup --device <id>`."
            ) from None
        _ensure_openable(target)
        return target
    if len(openable) == 1:
        return openable[0]
    if not openable:
        raise My2nError("no door devices on this account offer API door opening")
    if not sys.stdin.isatty():
        listing = ", ".join(f"{d['name'] or '?'} (id {d['id']})" for d in openable)
        raise My2nError(
            f"multiple openable door devices found: {listing}; pass --device ID/name/# (see `my2n-door list`) "
            "or save a default with `my2n-door setup --device <id>`"
        )
    return _prompt_openable_device(openable)


def _switch_indexes(target: dict) -> list:
    switches = target.get("switches") or []
    return [sw["index"] for sw in switches if isinstance(sw, dict) and isinstance(sw.get("index"), int)]


def _fmt_switches(target: dict) -> str:
    switches = target.get("switches") or []
    if not switches:
        return "-"
    parts = []
    for sw in switches:
        index = sw.get("index")
        name = (sw.get("name") or "").strip()
        if name and name != str(index):
            parts.append(f"{index} ({name})")
        else:
            parts.append(str(index))
    return ", ".join(parts)


def _available_switches_msg(target: dict) -> str:
    return _fmt_switches(target)


def choose_switch(target: dict, cli_switch: Optional[int], stored_switch: Optional[int]) -> int:
    indexes = _switch_indexes(target)
    if cli_switch is not None:
        switch = cli_switch
    elif isinstance(stored_switch, int) and stored_switch >= 1:
        switch = stored_switch
    elif not indexes or DEFAULT_SWITCH in indexes:
        switch = DEFAULT_SWITCH
    else:
        switch = min(indexes)
    if not isinstance(switch, int) or switch < 1:
        raise My2nError("--switch must be >= 1")
    if indexes and switch not in indexes:
        raise My2nError(
            f"switch {switch} is not offered by {_fmt_device(target)} "
            f"(available switches: {_available_switches_msg(target)})"
        )
    return switch


def load_targets(base_url: str, token: str):
    """Resolve mobile devices to their phonebook access devices (doors/intercoms)."""
    devices = api_list_devices(base_url, token)
    targets = []
    errors = []
    for mobile in devices:
        cred = mobile.get("credentials")
        if not cred:
            continue
        try:
            access_devices = api_phonebook(base_url, cred)
        except ApiError as exc:
            errors.append(f"{_fmt_device(mobile)}: {exc}")
            continue
        for access in access_devices:
            target = dict(access)
            target["credentials"] = cred
            target["mobile_id"] = mobile["id"]
            target["mobile_name"] = mobile["name"]
            targets.append(target)
    if not targets and errors:
        raise My2nError("could not load door devices: " + "; ".join(errors))
    return targets, errors


def print_targets(targets: list) -> None:
    if not targets:
        print("No door devices found on this account.")
        return
    headers = ("#", "ID", "Name", "Switches", "Openable")
    rows = []
    for index, target in enumerate(targets, 1):
        rows.append(
            (
                str(index),
                target["id"] or "-",
                target["name"] or "-",
                _fmt_switches(target),
                "yes" if target["openable"] else "no",
            )
        )
    widths = [max(len(headers[c]), max((len(r[c]) for r in rows), default=0)) for c in range(len(headers))]

    def fmt(values) -> str:
        return "  ".join(str(v).ljust(widths[i]) for i, v in enumerate(values)).rstrip()

    print(fmt(headers))
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------


def _resolve_source(args) -> str:
    source = args.source or ("file" if args.file else "auto")
    if source == "keyring":
        return "vault"
    return source


def _report_stored_vault(backend: VaultBackend) -> None:
    print(f"Stored My2N credentials in {backend.label}.")
    if not backend.persistent:
        print(
            "Note: the Linux kernel keyring is cleared on reboot; "
            "use `my2n-door setup --store file` if you want it to survive reboots.",
            file=sys.stderr,
        )


def _report_stored_file(path: Path) -> None:
    print(f"Stored My2N credentials in {path}.")


def cmd_open(args) -> None:
    if args.switch is not None and args.switch < 1:
        raise My2nError("--switch must be >= 1")
    creds, _source = load_credentials(_resolve_source(args), args.file)
    base_url = resolve_base_url(args.base_url, creds)
    token = api_login(base_url, creds["email"], creds["password"])
    targets, errors = load_targets(base_url, token)
    for err in errors:
        print(f"warning: {err}", file=sys.stderr)
    if not targets:
        raise My2nError("no door devices found on this account")
    target = choose_target_for_open(targets, args.device, creds.get("device"))
    switch = choose_switch(target, args.switch, creds.get("switch"))
    api_open_door(base_url, target["credentials"], target["id"], switch)
    print(f"Opened {target['name'] or target['id']} (device {target['id']}, switch {switch}).")


def cmd_list(args) -> None:
    creds, _source = load_credentials(_resolve_source(args), args.file)
    base_url = resolve_base_url(args.base_url, creds)
    token = api_login(base_url, creds["email"], creds["password"])
    targets, errors = load_targets(base_url, token)
    for err in errors:
        print(f"warning: {err}", file=sys.stderr)
    print_targets(targets)


def cmd_setup(args) -> None:
    if args.switch is not None and args.switch < 1:
        raise My2nError("--switch must be >= 1")
    try:
        email = input("My2N email: ").strip()
        password = getpass.getpass("My2N password: ")
    except (EOFError, KeyboardInterrupt):
        raise CredentialError("cancelled") from None
    if not email:
        raise CredentialError("email is required")
    if not password:
        raise CredentialError("password is required")

    base_url = normalize_base_url(args.base_url or DEFAULT_BASE_URL)
    creds: dict = {"email": email, "password": password}
    if args.base_url:
        creds["base_url"] = base_url
    selected = None
    switch = args.switch if args.switch is not None else DEFAULT_SWITCH
    verified = not args.no_verify

    if verified:
        token = api_login(base_url, email, password)
        targets, errors = load_targets(base_url, token)
        for err in errors:
            print(f"warning: {err}", file=sys.stderr)
        openable = [d for d in targets if d["openable"]]
        if args.device:
            selected = resolve_target(targets, args.device)
            _ensure_openable(selected)
        elif len(openable) == 1:
            selected = openable[0]
        elif len(openable) > 1:
            if sys.stdin.isatty():
                selected = _prompt_setup_default(openable)
            else:
                print(
                    f"warning: {len(openable)} openable door devices found; no default device saved (pass --device)",
                    file=sys.stderr,
                )
        else:
            print(
                "warning: login succeeded, but no door devices with API opening were found",
                file=sys.stderr,
            )
        if selected:
            switch = choose_switch(selected, args.switch, None)
            creds["device"] = selected["id"]
            creds["switch"] = switch
        elif args.switch is not None:
            creds["switch"] = switch
    else:
        if args.device:
            creds["device"] = str(args.device).strip()
        if args.switch is not None:
            creds["switch"] = switch

    path = Path(args.file).expanduser() if args.file else default_file_path()
    if args.store == "file":
        saved_path = write_file_credentials(path, creds)
        _report_stored_file(saved_path)
    elif args.store == "vault":
        try:
            backend = write_vault(creds, require_persistent=False)
        except VaultError as exc:
            raise CredentialError(f"could not store credentials in OS vault: {exc}") from None
        _report_stored_vault(backend)
    else:  # auto
        backend = None
        reason = None
        try:
            backend = write_vault(creds, require_persistent=True)
        except VaultError as exc:
            reason = str(exc)
        if backend is not None:
            _report_stored_vault(backend)
        else:
            saved_path = write_file_credentials(path, creds)
            if reason:
                print(f"note: OS credential vault not used ({reason})", file=sys.stderr)
            _report_stored_file(saved_path)

    if selected:
        print(f"Default device: {selected['name'] or selected['id']} (id {selected['id']}), switch {switch}.")
    elif verified:
        print("Tip: run `my2n-door list`, then `my2n-door --device <id>` or `my2n-door setup --device <id>`.")


def cmd_forget(args) -> None:
    deleted = []
    errors = []
    if args.source in ("all", "vault"):
        labels, errs = delete_vault()
        deleted.extend(labels)
        errors.extend(errs)
    if args.source in ("all", "file"):
        path = Path(args.file).expanduser() if args.file else default_file_path()
        if delete_file_credentials(path):
            deleted.append(f"file {path}")
    if deleted:
        print("Removed My2N credentials from: " + ", ".join(deleted) + ".")
    else:
        print("No stored My2N credentials found.")
    for err in errors:
        print(f"warning: {err}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Argument parsing / entry point
# ---------------------------------------------------------------------------


def _add_credential_options(parser) -> None:
    parser.add_argument(
        "--source",
        choices=("auto", "file", "vault", "keyring", "prompt"),
        default=None,
        help=(
            "Where to read credentials: auto (OS vault, then file, then prompt), "
            "file, vault/keyring (OS keystore), or prompt "
            "(default: auto, or file if --file is given)"
        ),
    )
    parser.add_argument(
        "--file",
        metavar="PATH",
        help=f"Credentials file (JSON or email=/password= lines); default: {default_file_path()}",
    )
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help="My2N API base URL (default: https://my2n.com/)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="my2n-door",
        description="Open a My2N-connected door via the My2N cloud API (no call needed).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  my2n-door                     Open the default door using auto credentials\n"
            "  my2n-door --device 123456     Open a specific door device id\n"
            "  my2n-door list                List door devices and switches on the account\n"
            "  my2n-door setup               Store credentials + default door device\n"
            "  my2n-door setup --store file  Store credentials in ~/.config/my2n-door/\n"
            "  my2n-door --source prompt     Ask for email/password this run\n"
            "  my2n-door --source file --file ~/my2n.json\n"
            "  my2n-door forget              Remove stored credentials\n"
        ),
    )
    sub = parser.add_subparsers(dest="command")

    p_open = sub.add_parser("open", help="Open the door (default command)")
    _add_credential_options(p_open)
    p_open.add_argument("--device", metavar="ID|NAME|#", help="Door device id, name, or row # from `list`")
    p_open.add_argument("--switch", type=int, metavar="N", help="Door switch index (default: stored value or 1)")

    p_list = sub.add_parser("list", help="List door devices on the account, their switches, and API availability")
    _add_credential_options(p_list)

    p_setup = sub.add_parser("setup", help="Store credentials and an optional default door device")
    p_setup.add_argument(
        "--store",
        choices=("auto", "vault", "file"),
        default="auto",
        help="Where to save: auto (persistent OS vault if available, else file), vault, or file (default: auto)",
    )
    p_setup.add_argument(
        "--file",
        metavar="PATH",
        help=f"Credentials file path (used with --store file or auto fallback); default: {default_file_path()}",
    )
    p_setup.add_argument("--base-url", metavar="URL", help="My2N API base URL (default: https://my2n.com/)")
    p_setup.add_argument("--device", metavar="ID|NAME|#", help="Save this door device as the default")
    p_setup.add_argument("--switch", type=int, metavar="N", help="Default door switch index (default: 1)")
    p_setup.add_argument("--no-verify", action="store_true", help="Store without logging in or resolving a default device")

    p_forget = sub.add_parser("forget", help="Remove stored credentials from the OS vault and/or file")
    p_forget.add_argument(
        "--source",
        choices=("all", "vault", "file"),
        default="all",
        help="Where to remove credentials from (default: all)",
    )
    p_forget.add_argument(
        "--file",
        metavar="PATH",
        help=f"Credentials file path; default: {default_file_path()}",
    )
    return parser


def main(argv: Optional[list] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        args_list = ["open"]
    elif args_list[0] not in COMMANDS and args_list[0] not in ("-h", "--help"):
        args_list = ["open"] + args_list

    parser = build_parser()
    args = parser.parse_args(args_list)
    try:
        if args.command == "open":
            cmd_open(args)
        elif args.command == "list":
            cmd_list(args)
        elif args.command == "setup":
            cmd_setup(args)
        elif args.command == "forget":
            cmd_forget(args)
        else:
            parser.print_help()
            return 2
    except My2nError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
