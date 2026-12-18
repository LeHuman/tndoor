"""Small shared helpers."""

from __future__ import annotations

from typing import Any

from .constants import DEFAULT_BASE_URL


def ci_get(mapping: Any, *names: str) -> Any:
    """Return the first value for any case-insensitive key in ``names``.

    My2N responses use both camelCase and uppercase keys depending on the
    service. Returns ``None`` if ``mapping`` is not a dict or no key matches.
    """
    if not isinstance(mapping, dict):
        return None
    for name in names:
        if name in mapping:
            return mapping[name]
    lowered = {str(key).lower(): value for key, value in mapping.items() if isinstance(key, str)}
    for name in names:
        key = name.lower()
        if key in lowered:
            return lowered[key]
    return None


def normalize_base_url(url: str | None) -> str:
    """Mirror the Android app's base URL normalizer.

    The app performs case-sensitive prefix checks, upgrades ``http://`` to
    ``https://``, prepends ``https://`` when no scheme is present, appends a
    trailing slash, and strips legacy middleware path segments.
    """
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
