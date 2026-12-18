"""TNDoor (pronounced "tandoor"): open a My2N-connected door via the My2N cloud API.

The package uses only the Python standard library at runtime. It reimplements
the HTTP requests made by the My2N Android app for login, device discovery,
phonebook lookup, and opening a door without placing a call.
"""

from __future__ import annotations

__version__ = "0.3.0"

__all__ = ["__version__"]
