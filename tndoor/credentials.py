"""Credential loading, parsing, storage, and resolution."""

from __future__ import annotations

import contextlib
import getpass
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

from .constants import CREDENTIAL_FILE_NAME, DEFAULT_BASE_URL
from .errors import CredentialError, VaultError, VaultUnavailable
from .models import Credentials
from .util import ci_get, normalize_base_url
from .vaults import VaultBackend, get_vault_backends


def _is_windows() -> bool:
    """Return whether this process is running on Windows."""
    return os.name == "nt"


def _config_root() -> Path:
    """Return the per-user configuration root for this platform."""
    if _is_windows():
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base)
    xdg_base = os.environ.get("XDG_CONFIG_HOME")
    return Path(xdg_base).expanduser() if xdg_base else Path.home() / ".config"


def default_file_path() -> Path:
    """Return the platform's default credentials file path."""
    return _config_root() / "tndoor" / CREDENTIAL_FILE_NAME


def legacy_default_file_paths() -> tuple[Path, ...]:
    """Return pre-rename default credentials file paths for read fallback."""
    root = _config_root()
    return tuple(root / directory / CREDENTIAL_FILE_NAME for directory in ("2ndoor", "my2n-door"))


def _credentials_to_dict(creds: Credentials) -> dict[str, Any]:
    """Return a stable, ordered dict representation of credentials."""
    data: dict[str, Any] = {"email": creds.email, "password": creds.password}
    if creds.device is not None:
        data["device"] = creds.device
    if creds.switch is not None:
        data["switch"] = creds.switch
    if creds.base_url:
        data["base_url"] = creds.base_url
    return data


def credentials_from_dict(obj: Any, where: str) -> Credentials:
    """Validate and normalize a JSON-like credentials object."""
    if not isinstance(obj, dict):
        raise CredentialError(f"{where}: expected a JSON object with email and password")
    email = ci_get(obj, "email", "username", "user")
    password = ci_get(obj, "password")
    if not isinstance(email, str) or not email.strip():
        raise CredentialError(f"{where}: missing email")
    if not isinstance(password, str) or password == "":
        raise CredentialError(f"{where}: missing password")

    device: str | None = None
    raw_device = ci_get(obj, "device", "device_id", "default_device")
    if raw_device is not None and str(raw_device).strip():
        device = str(raw_device).strip()

    switch: int | None = None
    raw_switch = ci_get(obj, "switch", "default_switch")
    if raw_switch is not None and str(raw_switch).strip() != "":
        if isinstance(raw_switch, bool):
            raise CredentialError(f"{where}: switch must be a positive integer")
        try:
            switch_value = int(raw_switch)
        except (TypeError, ValueError):
            raise CredentialError(f"{where}: switch must be a positive integer") from None
        if switch_value < 1:
            raise CredentialError(f"{where}: switch must be >= 1")
        switch = switch_value

    base_url: str | None = None
    raw_base_url = ci_get(obj, "base_url", "baseurl", "api_url", "apiurl")
    if isinstance(raw_base_url, str) and raw_base_url.strip():
        base_url = normalize_base_url(raw_base_url)

    return Credentials(
        email=email.strip(),
        password=password,
        device=device,
        switch=switch,
        base_url=base_url,
    )


def parse_credentials_text(text: str, where: str = "credentials") -> Credentials:
    """Parse JSON or ``key=value`` credentials text."""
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
        return credentials_from_dict(data, where)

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
    return credentials_from_dict(data, where)


def read_file_credentials(path: Path | str) -> Credentials:
    """Read credentials from a JSON or key/value file, warning on loose POSIX permissions."""
    file_path = Path(path).expanduser()
    try:
        text = file_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CredentialError(f"credentials file not found: {file_path}") from None
    except OSError as exc:
        raise CredentialError(f"cannot read credentials file {file_path}: {exc}") from None
    if not _is_windows():
        try:
            mode = stat.S_IMODE(file_path.stat().st_mode)
            if mode & 0o077:
                print(
                    f"warning: {file_path} is accessible by other users (mode {mode:03o}); run: chmod 600 {file_path}",
                    file=sys.stderr,
                )
        except OSError:
            pass
    return parse_credentials_text(text, str(file_path))


def write_file_credentials(path: Path | str, creds: Credentials) -> Path:
    """Atomically write credentials to a file with restrictive permissions on POSIX."""
    file_path = Path(path).expanduser()
    try:
        parent_existed = file_path.parent.exists()
        file_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not _is_windows() and (not parent_existed or file_path.parent == default_file_path().parent):
            with contextlib.suppress(OSError):
                os.chmod(file_path.parent, 0o700)
        text = json.dumps(_credentials_to_dict(creds), indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".credentials.", suffix=".tmp", dir=str(file_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if not _is_windows():
                os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, file_path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        if not _is_windows():
            with contextlib.suppress(OSError):
                os.chmod(file_path, 0o600)
    except OSError as exc:
        raise CredentialError(f"cannot write credentials file {file_path}: {exc}") from None
    return file_path


def delete_file_credentials(path: Path | str) -> bool:
    """Delete a credentials file, returning whether it existed."""
    file_path = Path(path).expanduser()
    try:
        file_path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise CredentialError(f"cannot remove credentials file {file_path}: {exc}") from None


def prompt_credentials() -> Credentials:
    """Prompt for email and password without echoing the password."""
    try:
        email = input("My2N email: ").strip()
        password = getpass.getpass("My2N password: ")
    except (EOFError, KeyboardInterrupt):
        raise CredentialError("cancelled") from None
    if not email:
        raise CredentialError("email is required")
    if not password:
        raise CredentialError("password is required")
    return Credentials(email=email, password=password)


def serialize_credentials(creds: Credentials) -> str:
    """Serialize credentials into the compact JSON payload stored in vaults."""
    return json.dumps(_credentials_to_dict(creds), separators=(",", ":"), ensure_ascii=True)


def read_vault() -> tuple[Credentials | None, VaultBackend | None, list[str]]:
    """Read credentials from the first usable OS vault backend."""
    reasons: list[str] = []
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
        creds = credentials_from_dict(obj, backend.label)
        return creds, backend, reasons
    return None, None, reasons


def write_vault(creds: Credentials, require_persistent: bool = False) -> VaultBackend:
    """Store credentials in the first usable vault backend."""
    payload = serialize_credentials(creds)
    reasons: list[str] = []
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


def delete_vault() -> tuple[list[str], list[str]]:
    """Delete credentials from every accessible OS vault backend."""
    removed: list[str] = []
    errors: list[str] = []
    for backend in get_vault_backends():
        try:
            if backend.delete():
                removed.append(backend.label)
        except VaultUnavailable:
            continue
        except VaultError as exc:
            errors.append(f"{backend.label}: {exc}")
    return removed, errors


def resolve_base_url(cli_base_url: str | None, creds: Credentials) -> str:
    """Choose the API base URL from the CLI override, stored credentials, or default."""
    if cli_base_url:
        return normalize_base_url(cli_base_url)
    if creds.base_url:
        return normalize_base_url(creds.base_url)
    return DEFAULT_BASE_URL


def load_credentials(source: str, file_path: str | Path | None) -> tuple[Credentials, str]:
    """Load credentials from the requested source and return ``(credentials, description)``."""
    if source == "keyring":
        source = "vault"
    if source == "prompt":
        return prompt_credentials(), "user input"
    if source == "file":
        path = Path(file_path).expanduser() if file_path else default_file_path()
        if file_path is None and not path.exists():
            for legacy in legacy_default_file_paths():
                if legacy.exists():
                    path = legacy
                    break
        return read_file_credentials(path), f"file {path}"
    if source == "vault":
        creds, backend, reasons = read_vault()
        if creds is not None and backend is not None:
            return creds, backend.label
        message = "no stored credentials found in OS credential vault"
        if reasons:
            message += " (" + "; ".join(reasons) + ")"
        raise CredentialError(message)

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
    if file_path is None:
        for legacy in legacy_default_file_paths():
            try:
                legacy_exists = legacy.exists()
            except OSError:
                legacy_exists = False
            if legacy_exists:
                return read_file_credentials(legacy), f"file {legacy}"
    if sys.stdin.isatty():
        print("No stored My2N credentials found; enter them now.", file=sys.stderr)
        return prompt_credentials(), "user input"
    vault_detail = "; ".join(reasons) if reasons else "not available"
    raise CredentialError(
        f"no My2N credentials found (vault: {vault_detail}; file: {path} not found). "
        "Run `tndoor setup`, pass --source prompt, or use --file PATH."
    )
