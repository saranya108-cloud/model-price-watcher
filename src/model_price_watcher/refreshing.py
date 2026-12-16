"""The one network path and the one writer behind ``api.refresh`` (Phase B, unit B5).

Verifies ``OPENROUTER_API_KEY`` against OpenRouter's ``/api/v1/key`` endpoint, then makes one bounded
request to the OpenRouter catalog through the accepted ``scan_openrouter`` and writes one snapshot.
The key is read from the environment variable ``OPENROUTER_API_KEY`` and from nowhere else. It is sent to
OpenRouter and to nowhere else; it is never stored and never returned. Nothing runs unless asked.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from model_price_watcher import storage
from model_price_watcher.acquisition import AcquisitionError, ScanResult, scan_openrouter
from model_price_watcher.transport import HttpResponse, HttpsTransport, HttpTransport, TransportError

KEY_VARIABLE = "OPENROUTER_API_KEY"
KEY_CHECK_URL = "https://openrouter.ai/api/v1/key"
KEY_CHECK_TIMEOUT_SECONDS = 15.0
KEY_CHECK_MAX_BYTES = 65536


class KeyMissing(Exception):
    """``OPENROUTER_API_KEY`` is not set, or holds nothing that can be sent as a key."""


class KeyRejected(Exception):
    """OpenRouter rejected OPENROUTER_API_KEY at /api/v1/key (HTTP 401 or 403)."""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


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


def _verify_key(key: str, transport: HttpTransport) -> None:
    """Verify ``key`` against OpenRouter's ``/api/v1/key`` endpoint; never retain any field."""
    try:
        response = transport.get(
            KEY_CHECK_URL,
            headers={
                "Authorization": "Bearer " + key,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            timeout_seconds=KEY_CHECK_TIMEOUT_SECONDS,
            max_response_bytes=KEY_CHECK_MAX_BYTES,
        )
    except TransportError as error:
        raise ScanFailed(error.reason) from None
    if not isinstance(response, HttpResponse) or type(response.status) is not int:
        raise ScanFailed("invalid_response")
    if response.status in (401, 403):
        raise KeyRejected(response.status)
    if response.status != 200:
        raise ScanFailed(f"http_status (HTTP {response.status})")
    if not isinstance(response.body, bytes):
        raise ScanFailed("invalid_response")
    if len(response.body) > KEY_CHECK_MAX_BYTES:
        raise ScanFailed("response_too_large")
    try:
        headers = list(response.headers)
    except TypeError:
        raise ScanFailed("invalid_response") from None
    media = []
    encodings = []
    for header in headers:
        if not isinstance(header, tuple) or len(header) != 2 or not all(isinstance(v, str) for v in header):
            raise ScanFailed("invalid_response")
        name, value = header
        if name.lower() == "content-type":
            media.append(value.split(";", 1)[0].strip().lower())
        elif name.lower() == "content-encoding":
            encodings.append(value.strip().lower())
    if media != ["application/json"]:
        raise ScanFailed("unsupported_media_type")
    if encodings not in ([], ["identity"]):
        raise ScanFailed("unsupported_encoding")
    try:
        text = response.body.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ScanFailed("invalid_utf8") from None
    if key in text:
        raise ScanFailed("credential_exposure")
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        raise ScanFailed("invalid_response") from None
    if not isinstance(payload, dict):
        raise ScanFailed("invalid_response")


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
        active_transport = HttpsTransport() if transport is None else transport
        _verify_key(key, active_transport)
        return scan_openrouter(connection, api_key=key,
                               transport=active_transport,
                               clock=_system_clock if clock is None else clock)
    except AcquisitionError as failure:
        raise ScanFailed(str(failure)) from None
    finally:
        connection.close()
