"""Command-line interface for TNDoor."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .api import My2nApi
from .constants import COMMANDS, DEFAULT_BASE_URL, DEFAULT_SWITCH
from .credentials import (
    default_file_path,
    delete_file_credentials,
    delete_vault,
    legacy_default_file_paths,
    load_credentials,
    resolve_base_url,
    write_file_credentials,
    write_vault,
)
from .errors import CredentialError, My2nError, VaultError
from .models import Credentials, DoorTarget
from .targets import (
    choose_switch,
    choose_target_for_open,
    ensure_openable,
    load_targets,
    print_targets,
    prompt_setup_default,
    resolve_target,
)
from .util import normalize_base_url
from .vaults import VaultBackend


def _resolve_source(args: argparse.Namespace) -> str:
    """Return the effective credential source for a parsed command."""
    source = args.source or ("file" if args.file else "auto")
    if source == "keyring":
        return "vault"
    return source


def _report_stored_vault(backend: VaultBackend) -> None:
    """Report successful vault storage, including non-persistent backend caveats."""
    print(f"Stored My2N credentials in {backend.label}.")
    if not backend.persistent:
        print(
            "Note: the Linux kernel keyring is cleared on reboot; "
            "use `tndoor setup --store file` if you want it to survive reboots.",
            file=sys.stderr,
        )


def _report_stored_file(path: Path) -> None:
    """Report successful file storage."""
    print(f"Stored My2N credentials in {path}.")


def _prompt_setup_credentials() -> tuple[str, str]:
    """Prompt for account credentials and reject empty values."""
    try:
        email = input("My2N email: ").strip()
        password = getpass.getpass("My2N password: ")
    except (EOFError, KeyboardInterrupt):
        raise CredentialError("cancelled") from None
    if not email:
        raise CredentialError("email is required")
    if not password:
        raise CredentialError("password is required")
    return email, password


def _choose_setup_target(args: argparse.Namespace, targets: list[DoorTarget]) -> DoorTarget | None:
    """Resolve or prompt for a default door during setup."""
    openable = [target for target in targets if target.openable]
    if args.device:
        selected = resolve_target(targets, args.device)
        ensure_openable(selected)
        return selected
    if len(openable) == 1:
        return openable[0]
    if len(openable) > 1:
        if sys.stdin.isatty():
            return prompt_setup_default(openable)
        print(
            f"warning: {len(openable)} openable door devices found; no default device saved (pass --device)",
            file=sys.stderr,
        )
        return None
    print(
        "warning: login succeeded, but no door devices with API opening were found",
        file=sys.stderr,
    )
    return None


def _verify_setup_target(
    args: argparse.Namespace,
    base_url: str,
    email: str,
    password: str,
) -> DoorTarget | None:
    """Verify credentials with My2N and resolve an optional default door."""
    api = My2nApi(base_url)
    token = api.login(email, password)
    targets, errors = load_targets(api, token)
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)
    return _choose_setup_target(args, targets)


def _setup_defaults(
    args: argparse.Namespace,
    selected: DoorTarget | None,
    verified: bool,
    switch: int,
) -> tuple[str | None, int | None]:
    """Derive the optional device and switch values to store."""
    stored_device = selected.id if selected else None
    if not verified and args.device:
        stored_device = str(args.device).strip()
    stored_switch = switch if selected or args.switch is not None else None
    return stored_device, stored_switch


def _store_setup_credentials(args: argparse.Namespace, path: Path, creds: Credentials) -> None:
    """Store setup credentials in the selected backend, using file fallback for auto."""
    if args.store == "file":
        _report_stored_file(write_file_credentials(path, creds))
        return
    if args.store == "vault":
        try:
            backend = write_vault(creds, require_persistent=False)
        except VaultError as exc:
            raise CredentialError(f"could not store credentials in OS vault: {exc}") from None
        _report_stored_vault(backend)
        return

    stored_vault: VaultBackend | None = None
    reason: str | None = None
    try:
        stored_vault = write_vault(creds, require_persistent=True)
    except VaultError as exc:
        reason = str(exc)
    if stored_vault is None:
        saved_path = write_file_credentials(path, creds)
        if reason is not None:
            print(f"note: OS credential vault not used ({reason})", file=sys.stderr)
        _report_stored_file(saved_path)
    else:
        _report_stored_vault(stored_vault)


def cmd_open(args: argparse.Namespace) -> None:
    """Open the selected door with the configured credentials."""
    if args.switch is not None and args.switch < 1:
        raise My2nError("--switch must be >= 1")
    creds, _ = load_credentials(_resolve_source(args), args.file)
    base_url = resolve_base_url(args.base_url, creds)
    api = My2nApi(base_url)
    token = api.login(creds.email, creds.password)
    targets, errors = load_targets(api, token)
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)
    if not targets:
        raise My2nError("no door devices found on this account")
    target = choose_target_for_open(targets, args.device, creds.device)
    switch = choose_switch(target, args.switch, creds.switch)
    api.open_door(target.credentials, target.id, switch)
    print(f"Opened {target.name or target.id} (device {target.id}, switch {switch}).")


def cmd_list(args: argparse.Namespace) -> None:
    """List door devices and switches available on the account."""
    creds, _ = load_credentials(_resolve_source(args), args.file)
    base_url = resolve_base_url(args.base_url, creds)
    api = My2nApi(base_url)
    token = api.login(creds.email, creds.password)
    targets, errors = load_targets(api, token)
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)
    print_targets(targets)


def cmd_setup(args: argparse.Namespace) -> None:
    """Interactively collect credentials and optionally store a default door and switch."""
    if args.switch is not None and args.switch < 1:
        raise My2nError("--switch must be >= 1")
    email, password = _prompt_setup_credentials()
    base_url = normalize_base_url(args.base_url or DEFAULT_BASE_URL)
    verified = not args.no_verify
    selected = _verify_setup_target(args, base_url, email, password) if verified else None
    switch = choose_switch(selected, args.switch, None) if selected else args.switch or DEFAULT_SWITCH
    stored_device, stored_switch = _setup_defaults(args, selected, verified, switch)
    creds = Credentials(
        email=email,
        password=password,
        device=stored_device,
        switch=stored_switch,
        base_url=base_url if args.base_url else None,
    )
    path = Path(args.file).expanduser() if args.file else default_file_path()
    _store_setup_credentials(args, path, creds)

    if selected:
        print(f"Default device: {selected.name or selected.id} (id {selected.id}), switch {switch}.")
    elif verified:
        print("Tip: run `tndoor list`, then `tndoor --device <id>` or `tndoor setup --device <id>`.")


def cmd_forget(args: argparse.Namespace) -> None:
    """Remove stored credentials from the OS vault and/or the credentials file."""
    deleted: list[str] = []
    errors: list[str] = []
    if args.source in ("all", "vault"):
        labels, vault_errors = delete_vault()
        deleted.extend(labels)
        errors.extend(vault_errors)
    if args.source in ("all", "file"):
        if args.file:
            paths = [Path(args.file).expanduser()]
        else:
            paths = list(dict.fromkeys([default_file_path(), *legacy_default_file_paths()]))
        for path in paths:
            if delete_file_credentials(path):
                deleted.append(f"file {path}")
    if deleted:
        print("Removed My2N credentials from: " + ", ".join(deleted) + ".")
    else:
        print("No stored My2N credentials found.")
    for error in errors:
        print(f"warning: {error}", file=sys.stderr)


def _add_credential_options(parser: argparse.ArgumentParser) -> None:
    """Add options shared by ``open`` and ``list`` (and analogous flags for other commands)."""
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
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="tndoor",
        description="Open a My2N-connected door via the My2N cloud API (no call needed).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  tndoor                       Open the default door using auto credentials\n"
            "  tndoor --device 123456       Open a specific door device id\n"
            "  tndoor list                  List door devices and switches on the account\n"
            "  tndoor setup                 Store credentials + default door device\n"
            "  tndoor setup --store file    Store credentials in ~/.config/tndoor/\n"
            "  tndoor --source prompt       Ask for email/password this run\n"
            "  tndoor --source file --file ~/tndoor.json\n"
            "  tndoor forget                Remove stored credentials\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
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
    p_setup.add_argument(
        "--no-verify", action="store_true", help="Store without logging in or resolving a default device"
    )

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


def _configure_output_streams() -> None:
    """Replace encoding errors when the active text streams support reconfiguration."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        with contextlib.suppress(OSError, ValueError):
            reconfigure(errors="replace")


def _normalize_argv(argv: Sequence[str] | None) -> list[str]:
    """Insert the default ``open`` subcommand when the user omitted a command."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        return ["open"]
    if args_list[0] not in COMMANDS and args_list[0] not in ("-h", "--help", "--version"):
        args_list.insert(0, "open")
    return args_list


def _dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Run the selected CLI command."""
    handlers = {
        "open": cmd_open,
        "list": cmd_list,
        "setup": cmd_setup,
        "forget": cmd_forget,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return 2
    handler(args)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return an exit status."""
    _configure_output_streams()
    parser = build_parser()
    args = parser.parse_args(_normalize_argv(argv))
    try:
        return _dispatch(args, parser)
    except My2nError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
