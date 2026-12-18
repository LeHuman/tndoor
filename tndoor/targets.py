"""Resolve My2N mobile devices to door access devices and switches."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Protocol

from .constants import DEFAULT_SWITCH
from .errors import ApiError, My2nError
from .models import AccessDevice, DeviceCredentials, DoorTarget, MobileDevice


class TargetApi(Protocol):
    """API operations required to resolve door targets."""

    def list_mobile_devices(self, token: str) -> list[MobileDevice]: ...

    def phonebook(self, credentials: DeviceCredentials) -> list[AccessDevice]: ...


def _format_name_id(name: str, device_id: str) -> str:
    """Format a device name and optional ID for display."""
    label = name or "(unnamed)"
    return f"{label} (id {device_id})" if device_id else label


def format_target(target: DoorTarget) -> str:
    """Format a door target for messages and prompts."""
    return _format_name_id(target.name, target.id)


def load_targets(api: TargetApi, token: str) -> tuple[list[DoorTarget], list[str]]:
    """Fetch doors for every mobile device that has SDK credentials.

    Returns the resolved targets plus a list of non-fatal errors for mobile
    devices whose phonebook could not be loaded. Raises :class:`My2nError` if
    no targets are found and at least one phonebook lookup failed.
    """
    targets: list[DoorTarget] = []
    errors: list[str] = []
    for mobile in api.list_mobile_devices(token):
        if mobile.credentials is None:
            continue
        try:
            access_devices = api.phonebook(mobile.credentials)
        except ApiError as exc:
            errors.append(f"{_format_name_id(mobile.name, mobile.id)}: {exc}")
            continue
        for access in access_devices:
            targets.append(
                DoorTarget(
                    access=access,
                    credentials=mobile.credentials,
                    mobile_id=mobile.id,
                    mobile_name=mobile.name,
                )
            )
    if not targets and errors:
        raise My2nError("could not load door devices: " + "; ".join(errors))
    return targets, errors


def resolve_target(targets: Sequence[DoorTarget], spec: str) -> DoorTarget:
    """Resolve a door selector by access-device ID, name, legacy mobile ID, or row number."""
    spec = str(spec).strip()
    if not spec:
        raise My2nError("device selector is empty")
    for target in targets:
        if target.id == spec:
            return target
    name_matches = [target for target in targets if target.name.strip().lower() == spec.lower()]
    if len(name_matches) == 1:
        return name_matches[0]
    if len(name_matches) > 1:
        ids = ", ".join(target.id for target in name_matches)
        raise My2nError(f"multiple devices are named {spec!r} (ids: {ids}); use the device id")
    # Older credential files stored the mobile API device ID; accept it when unambiguous.
    mobile_matches = [target for target in targets if target.mobile_id == spec]
    if len(mobile_matches) == 1:
        return mobile_matches[0]
    if len(mobile_matches) > 1:
        ids = ", ".join(target.id for target in mobile_matches)
        raise My2nError(f"multiple door devices belong to mobile device {spec!r} (ids: {ids}); use the door device id")
    if spec.isdigit():
        index = int(spec)
        if 1 <= index <= len(targets):
            return targets[index - 1]
    raise My2nError(f"device {spec!r} not found; run `tndoor list` to see devices")


def ensure_openable(target: DoorTarget) -> None:
    """Raise a user-facing error if a target does not advertise API opening."""
    if not target.openable:
        raise My2nError(f"device {format_target(target)} does not offer API door opening")


def prompt_openable_device(openable: Sequence[DoorTarget]) -> DoorTarget:
    """Interactively choose one of the openable door targets."""
    print("Openable door devices:")
    for index, target in enumerate(openable, 1):
        print(f"  {index}) {_format_name_id(target.name, target.id)}")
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
            return resolve_target(openable, raw)
        except My2nError:
            pass
        print("Invalid choice.", file=sys.stderr)
    raise My2nError("no device selected")


def prompt_setup_default(openable: Sequence[DoorTarget]) -> DoorTarget | None:
    """Interactively choose a default door target during setup, or return ``None``."""
    print("Openable door devices:")
    for index, target in enumerate(openable, 1):
        print(f"  {index}) {_format_name_id(target.name, target.id)}")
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


def choose_target_for_open(
    targets: Sequence[DoorTarget],
    cli_spec: str | None,
    stored_spec: str | None,
) -> DoorTarget:
    """Pick the door target for an open command from CLI, stored default, or prompt."""
    openable = [target for target in targets if target.openable]
    if cli_spec is not None:
        target = resolve_target(targets, cli_spec)
        ensure_openable(target)
        return target
    if stored_spec is not None:
        try:
            target = resolve_target(targets, stored_spec)
        except My2nError as exc:
            raise My2nError(
                f"stored default door device {stored_spec!r} could not be resolved: {exc}. "
                "Run `tndoor list` or `tndoor setup --device <id>`."
            ) from None
        ensure_openable(target)
        return target
    if len(openable) == 1:
        return openable[0]
    if not openable:
        raise My2nError("no door devices on this account offer API door opening")
    if not sys.stdin.isatty():
        listing = ", ".join(_format_name_id(target.name, target.id) for target in openable)
        raise My2nError(
            f"multiple openable door devices found: {listing}; pass --device ID/name/# (see `tndoor list`) "
            "or save a default with `tndoor setup --device <id>`"
        )
    return prompt_openable_device(openable)


def switch_indexes(target: DoorTarget) -> list[int]:
    """Return the switch indexes offered by a door target."""
    return [switch.index for switch in target.switches]


def format_switches(target: DoorTarget) -> str:
    """Format a door's switches for table output and error messages."""
    if not target.switches:
        return "-"
    parts: list[str] = []
    for switch in target.switches:
        name = switch.name.strip()
        if name and name != str(switch.index):
            parts.append(f"{switch.index} ({name})")
        else:
            parts.append(str(switch.index))
    return ", ".join(parts)


def choose_switch(target: DoorTarget, cli_switch: int | None, stored_switch: int | None) -> int:
    """Choose and validate a switch index using CLI, stored default, or the lowest available."""
    indexes = switch_indexes(target)
    if cli_switch is not None:
        switch = cli_switch
    elif isinstance(stored_switch, int) and not isinstance(stored_switch, bool) and stored_switch >= 1:
        switch = stored_switch
    elif not indexes or DEFAULT_SWITCH in indexes:
        switch = DEFAULT_SWITCH
    else:
        switch = min(indexes)
    if not isinstance(switch, int) or isinstance(switch, bool) or switch < 1:
        raise My2nError("--switch must be >= 1")
    if indexes and switch not in indexes:
        raise My2nError(
            f"switch {switch} is not offered by {format_target(target)} (available switches: {format_switches(target)})"
        )
    return switch


def print_targets(targets: Sequence[DoorTarget]) -> None:
    """Print a table of door targets and their switches."""
    if not targets:
        print("No door devices found on this account.")
        return
    headers = ("#", "ID", "Name", "Switches", "Openable")
    rows: list[tuple[str, ...]] = []
    for index, target in enumerate(targets, 1):
        rows.append(
            (
                str(index),
                target.id or "-",
                target.name or "-",
                format_switches(target),
                "yes" if target.openable else "no",
            )
        )
    widths = [
        max(len(headers[column]), max((len(row[column]) for row in rows), default=0)) for column in range(len(headers))
    ]

    def fmt(values: Sequence[str]) -> str:
        return "  ".join(str(value).ljust(widths[index]) for index, value in enumerate(values)).rstrip()

    print(fmt(headers))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print(fmt(row))
