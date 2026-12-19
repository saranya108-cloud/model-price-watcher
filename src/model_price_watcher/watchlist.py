"""Optional, provider-agnostic local watchlist storage (max 6 models).

Stored as a small JSON file alongside the SQLite catalog database (default
``~/.model-price-watcher/watchlist.json``, or overridden via ``MPW_WATCHLIST``) so
that catalog queries keep SQLite strictly read-only and users can opt in without
any database migration.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path

MAX_WATCHLIST_MODELS = 6
MAX_MODEL_LENGTH = 200
WATCHLIST_VERSION = 1
WATCHLIST_VARIABLE = "MPW_WATCHLIST"
WATCHLIST_FILENAME = "watchlist.json"


class WatchlistError(Exception):
    """Raised when the watchlist file is unreadable or invalid."""


class WatchlistFullError(Exception):
    """Raised when attempting to add beyond MAX_WATCHLIST_MODELS."""


class WatchlistNotFoundError(Exception):
    """Raised when attempting to remove a model that is not on the watchlist."""


def watchlist_path(database_file: Path) -> Path:
    """Resolve the watchlist JSON path from ``MPW_WATCHLIST`` or sibling to ``database_file``."""
    named = os.environ.get(WATCHLIST_VARIABLE)
    if named and named.strip():
        return Path(named.strip())
    return database_file.parent / WATCHLIST_FILENAME


def normalize_model(model: str) -> str:
    """Validate and trim a provider-agnostic model query string."""
    if type(model) is not str:
        raise ValueError("model must be a string")
    cleaned = model.strip()
    if not cleaned:
        raise ValueError("model cannot be blank")
    if len(cleaned) > MAX_MODEL_LENGTH:
        raise ValueError(f"model must be at most {MAX_MODEL_LENGTH} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("model cannot contain control characters")
    return cleaned


def load_watchlist(path: Path) -> list[str]:
    """Read watched model entries from ``path``, or return ``[]`` if the file does not exist.

    Never creates or modifies any file on disk.
    """
    if not path.exists():
        return []
    if not path.is_file():
        raise WatchlistError(f"watchlist path is not a file: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
        payload = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WatchlistError(f"watchlist file cannot be read: {exc}") from None

    if not isinstance(payload, dict):
        raise WatchlistError("watchlist file must be a JSON object")
    version = payload.get("version")
    if version != WATCHLIST_VERSION:
        raise WatchlistError(f"unsupported watchlist version: {version!r}")
    models = payload.get("models")
    if not isinstance(models, list):
        raise WatchlistError("watchlist 'models' must be a list")

    cleaned: list[str] = []
    seen: set[str] = set()
    for item in models:
        try:
            entry = normalize_model(item)
        except ValueError as exc:
            raise WatchlistError(f"invalid watchlist entry: {exc}") from None
        key = entry.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(entry)
    if len(cleaned) > MAX_WATCHLIST_MODELS:
        raise WatchlistError(
            f"watchlist has {len(cleaned)} models, exceeding maximum of {MAX_WATCHLIST_MODELS}"
        )
    return cleaned


def save_watchlist(path: Path, models: Sequence[str]) -> None:
    """Atomically write ``models`` to ``path`` (creating parent directory if needed)."""
    validated: list[str] = []
    seen: set[str] = set()
    for item in models:
        entry = normalize_model(item)
        key = entry.casefold()
        if key not in seen:
            seen.add(key)
            validated.append(entry)
    if len(validated) > MAX_WATCHLIST_MODELS:
        raise WatchlistFullError(
            f"watchlist can hold at most {MAX_WATCHLIST_MODELS} models"
        )

    payload = json.dumps(
        {"version": WATCHLIST_VERSION, "models": validated},
        indent=2,
        ensure_ascii=False,
    ) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=".watchlist-",
            suffix=".tmp",
            dir=str(path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise WatchlistError(f"watchlist file cannot be written: {exc}") from None


def add_model(path: Path, model: str) -> tuple[list[str], str, bool]:
    """Add ``model`` to the watchlist at ``path``.

    Returns ``(models, stored_entry, added)`` where ``added`` is ``False`` if the model
    was already present (case-insensitive). Raises ``WatchlistFullError`` if full.
    """
    cleaned = normalize_model(model)
    models = load_watchlist(path)
    target = cleaned.casefold()
    for existing in models:
        if existing.casefold() == target:
            return models, existing, False
    if len(models) >= MAX_WATCHLIST_MODELS:
        raise WatchlistFullError(
            f"watchlist is full ({MAX_WATCHLIST_MODELS}/{MAX_WATCHLIST_MODELS} models); "
            "remove a model before adding another"
        )
    updated = [*models, cleaned]
    save_watchlist(path, updated)
    return updated, cleaned, True


def remove_model(path: Path, model: str) -> tuple[list[str], str]:
    """Remove ``model`` (case-insensitive) from the watchlist at ``path``.

    Returns ``(remaining_models, removed_entry)`` or raises ``WatchlistNotFoundError``.
    """
    cleaned = normalize_model(model)
    models = load_watchlist(path)
    target = cleaned.casefold()
    removed: str | None = None
    remaining: list[str] = []
    for existing in models:
        if removed is None and existing.casefold() == target:
            removed = existing
        else:
            remaining.append(existing)
    if removed is None:
        raise WatchlistNotFoundError(f"model {cleaned!r} is not on the watchlist")
    save_watchlist(path, remaining)
    return remaining, removed


def clear_watchlist(path: Path) -> int:
    """Clear all watched models from ``path`` and return the number cleared."""
    models = load_watchlist(path)
    count = len(models)
    if path.exists():
        save_watchlist(path, [])
    return count


def matching_models(offering_id: str, models: Sequence[str]) -> list[str]:
    """Return watched model queries that match ``offering_id`` (case-insensitive substring)."""
    lowered = offering_id.casefold()
    return [entry for entry in models if entry.casefold() in lowered]
