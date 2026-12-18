"""User-facing exception hierarchy."""

from __future__ import annotations


class My2nError(Exception):
    """Base class for errors that should be shown to the user."""


class CredentialError(My2nError):
    """Credentials could not be loaded, parsed, or stored."""


class VaultError(CredentialError):
    """An OS credential vault operation failed."""


class VaultUnavailable(VaultError):
    """A vault backend is not usable on this system or session."""


class ApiError(My2nError):
    """A My2N cloud API call failed."""
