"""Allow running the CLI with ``python -m my2n_door``."""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
