"""Hermes Agent v2 plugin entry point for Model Price Watcher."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


def _ensure_plugin_root_on_path() -> None:
    root = str(Path(__file__).resolve().parent)
    if root not in sys.path:
        sys.path.insert(0, root)


def register(ctx: Any) -> None:
    """Register Model Price Watcher tools, slash commands, and skill with Hermes."""
    _ensure_plugin_root_on_path()
    from integrations.hermes import register as hermes_register

    hermes_register(ctx)
