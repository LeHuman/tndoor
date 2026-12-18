"""Typed data models used by the My2N client and CLI."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DeviceCredentials:
    """Basic-auth credentials for the My2N mobile-video SDK endpoints."""

    id: str
    password: str


@dataclass(frozen=True, slots=True)
class MobileDevice:
    """A My2N device entry from the mobile API, including optional SDK credentials."""

    id: str
    name: str
    type: str = ""
    credentials: DeviceCredentials | None = None

    @property
    def openable(self) -> bool:
        """Whether the entry carries credentials for the SDK endpoints."""
        return self.credentials is not None


@dataclass(frozen=True, slots=True)
class DoorSwitch:
    """A switch configured on a door access device."""

    index: int
    name: str = ""
    dtmf_code: str | None = None


@dataclass(frozen=True, slots=True)
class AccessDevice:
    """A door/intercom from the mvsdk phonebook endpoint."""

    id: str
    name: str
    switches: tuple[DoorSwitch, ...] = ()
    features: tuple[str, ...] = ()
    openable: bool = True


@dataclass(frozen=True, slots=True)
class DoorTarget:
    """An access device paired with the mobile-device credentials needed to open it."""

    access: AccessDevice
    credentials: DeviceCredentials
    mobile_id: str
    mobile_name: str

    @property
    def id(self) -> str:
        """Access-device ID sent as ``deviceId`` in the open-door request."""
        return self.access.id

    @property
    def name(self) -> str:
        """Human-readable door name."""
        return self.access.name

    @property
    def switches(self) -> tuple[DoorSwitch, ...]:
        """Switches offered by the door."""
        return self.access.switches

    @property
    def openable(self) -> bool:
        """Whether the door advertises API opening support."""
        return self.access.openable


@dataclass(frozen=True, slots=True)
class Credentials:
    """User account credentials and optional defaults stored locally."""

    email: str
    password: str
    device: str | None = None
    switch: int | None = None
    base_url: str | None = None
