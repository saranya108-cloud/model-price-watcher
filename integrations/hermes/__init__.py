"""Hermes Agent plugin registration for Model Price Watcher."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from integrations.hermes.commands import register_commands
from integrations.hermes.tools import register_tools

SKILL_NAME = "model-price-watcher"
SKILL_PATH = Path(__file__).resolve().parent / "skills" / "model-price-watcher" / "SKILL.md"


def make_db_path_getter(ctx: Any) -> Callable[[], str | None]:
    """Create a per-call db_path resolver reading `ctx.get_config('db_path', default='')`."""

    def get_db_path() -> str | None:
        if not hasattr(ctx, "get_config"):
            return None
        try:
            value = ctx.get_config("db_path", default="")
        except TypeError:
            value = ctx.get_config("db_path", "")
        if isinstance(value, os.PathLike):
            value = os.fspath(value)
        if not isinstance(value, str):
            return None
        stripped = value.strip()
        return stripped if stripped else None

    return get_db_path


def register(ctx: Any) -> None:
    """Register MPW tools, slash commands, and skill on a Hermes PluginContext."""
    db_path_getter = make_db_path_getter(ctx)
    register_tools(ctx, db_path_getter=db_path_getter)
    register_commands(ctx, db_path_getter=db_path_getter)
    if hasattr(ctx, "register_skill"):
        ctx.register_skill(SKILL_NAME, str(SKILL_PATH))
