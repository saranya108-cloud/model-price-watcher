"""The one network path and the one writer behind ``api.refresh`` (Phase B, unit B5).

One bounded request to the OpenRouter catalog through the accepted ``scan_openrouter``, then one write.
The key is read from the environment variable ``OPENROUTER_API_KEY`` and from nowhere else. It is sent to
OpenRouter and to nowhere else; it is never stored and never returned. Nothing runs unless asked.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from model_price_watcher import storage
from model_price_watcher.acquisition import AcquisitionError, ScanResult, scan_openrouter
from model_price_watcher.transport import HttpsTransport, HttpTransport

KEY_VARIABLE = "OPENROUTER_API_KEY"


class KeyMissing(Exception):
    """``OPENROUTER_API_KEY`` is not set, or holds nothing that can be sent as a key."""


class Unopenable(Exception):
    """The database, or its folder, cannot be created or opened as the supported schema."""


class ScanFailed(Exception):
    """The scan failed after a request was attempted; ``reason`` is the acquisition reason."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _system_clock() -> datetime:
    return datetime.now(timezone.utc)


def usable_key() -> str:
    """The key of the environment, or ``KeyMissing``. The test is the one ``scan_openrouter`` applies."""
    key = os.environ.get(KEY_VARIABLE, "")
    if not key.strip() or any(ord(char) < 32 or ord(char) >= 127 for char in key):
        raise KeyMissing(KEY_VARIABLE)
    return key


def openrouter(path: Path, *, transport: HttpTransport | None = None,
               clock: Callable[[], datetime] | None = None) -> ScanResult:
    """Scan OpenRouter once into the database at ``path``, which is created with its folder when it does
    not exist. Without a usable key nothing is opened or created. A failed scan leaves stored history
    untouched; an error of storage while writing is not translated."""
    key = usable_key()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = storage.open_database(path)
    except (OSError, sqlite3.Error, storage.StorageError) as failure:
        raise Unopenable(str(failure)) from None
    try:
        return scan_openrouter(connection, api_key=key,
                               transport=HttpsTransport() if transport is None else transport,
                               clock=_system_clock if clock is None else clock)
    except AcquisitionError as failure:
        raise ScanFailed(str(failure)) from None
    finally:
        connection.close()
