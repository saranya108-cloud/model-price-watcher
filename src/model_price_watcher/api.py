"""The candidate interface of Model Price Watcher (Phase B, unit B1): ``api_version`` 0.1.

This is the only supported import surface. Every function returns one envelope, a dict made only of
JSON types, and never raises:

    {"api_version": "0.1", "ok": true,  "command": ..., "generated_at": ..., "data": {...}}
    {"api_version": "0.1", "ok": false, "command": ..., "generated_at": ..., "error": {...}}

Unit B1 holds the envelope, the error answers, the database path, ``providers``, ``provider`` and the
three commands that have no supported source yet. A query never creates or changes a database. It is
the one production module outside ``offers/`` that imports ``offers`` (matrix row GB-3 as amended for
Phase B).
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from model_price_watcher import storage
from model_price_watcher.offers.interpret import read_offers
from model_price_watcher.offers.model import FreshnessState, Presence
from model_price_watcher.providers.cheaper_inference import STREAM_ID as CHEAPER_INFERENCE

API_VERSION = "0.1"
OPENROUTER = "openrouter"
KNOWN_PROVIDERS = (CHEAPER_INFERENCE, OPENROUTER)          # in the order every answer lists them
DATABASE_VARIABLE = "MPW_DB"
REFRESH_REMEDY = "run mpw refresh"

SUPPORTED, STALE, UNAVAILABLE, NO_SOURCE, EVIDENCE_ONLY = (
    "supported", "stale", "unavailable", "no_source", "evidence_only")


class _Refusal(Exception):
    """An answer that is an error envelope: a code of the interface and what goes with it."""

    def __init__(self, code: str, message: str, *, remedy: str | None = None, provider: str | None = None,
                 retryable: bool = False):
        super().__init__(message)
        self.code, self.message, self.remedy, self.provider, self.retryable = (
            code, message, remedy, provider, retryable)


def time_text(value: datetime) -> str:
    """UTC, ISO 8601, ending in ``Z``, with a fraction of a second only when it is not zero."""
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def default_database() -> Path:
    return Path.home() / ".model-price-watcher" / "mpw.sqlite3"


def database_path(database: str | os.PathLike | None = None) -> Path:
    """The ``database`` argument, else the environment variable ``MPW_DB``, else the default."""
    if database is not None:
        return Path(os.fspath(database))
    named = os.environ.get(DATABASE_VARIABLE)
    return Path(named) if named else default_database()


def _moment(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if type(now) is not datetime or now.tzinfo is None or now.utcoffset() is None:
        raise _Refusal("invalid_argument", "now must be a datetime with a time zone")
    return now


def _answer(command: str, now: datetime | None, body) -> dict:
    """Run ``body(moment)`` and wrap what it returns, or what it refuses, in the envelope."""
    moment = None
    try:
        moment = _moment(now)
        return {"api_version": API_VERSION, "ok": True, "command": command, "generated_at": time_text(moment),
                "data": body(moment)}
    except _Refusal as refusal:
        error = {"code": refusal.code, "message": refusal.message, "retryable": refusal.retryable}
        if refusal.remedy is not None:
            error["remedy"] = refusal.remedy
        if refusal.provider is not None:
            error["provider"] = refusal.provider
    except Exception as failure:                           # no traceback reaches a consumer
        error = {"code": "internal_error", "message": f"unexpected {type(failure).__name__}", "retryable": False}
    if moment is None:
        moment = datetime.now(timezone.utc)
    return {"api_version": API_VERSION, "ok": False, "command": command, "generated_at": time_text(moment),
            "error": error}


def _open_existing(path: Path) -> sqlite3.Connection | None:
    """The database at ``path``, or None when there is no file or the file was never initialized.
    Nothing is created and an empty file is left as it is."""
    if not path.is_file():
        return None
    try:
        probe = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            version = probe.execute("PRAGMA user_version").fetchone()[0]
        finally:
            probe.close()
        if version == 0:
            return None
        return storage.open_database(path)
    except (storage.StorageError, sqlite3.Error) as failure:
        raise _Refusal("database_invalid", f"the database cannot be opened: {failure}") from None


def _entry(connection: sqlite3.Connection | None, provider: str, moment: datetime) -> dict:
    """One provider of ``providers``: its state, last successful refresh, snapshots and offer counts."""
    snapshots = () if connection is None else storage.get_successful_snapshots(connection, provider)
    entry = {"provider": provider, "state": UNAVAILABLE, "last_successful_refresh": None,
             "snapshot_count": len(snapshots), "offers": None}
    if not snapshots:
        return entry
    latest = max(snapshot.completed_at for snapshot in snapshots)
    entry["last_successful_refresh"] = time_text(latest)
    if provider != OPENROUTER:
        entry["state"] = EVIDENCE_ONLY
        return entry
    if moment < latest:
        raise _Refusal("time_before_data", "the time of the question is earlier than the latest stored snapshot",
                       remedy="check the computer's clock")
    report = read_offers(connection, providers=(OPENROUTER,), now=moment)
    present = [evaluation for evaluation in report.evaluations if evaluation.presence is Presence.PRESENT]
    fresh = [evaluation for evaluation in present if evaluation.freshness.state is FreshnessState.FRESH]
    entry["state"] = STALE if present and not fresh else SUPPORTED
    entry["offers"] = {"present": len(present),
                       "current": sum(1 for evaluation in present if evaluation.status.current)}
    return entry


def _entries(database, moment: datetime, wanted: tuple[str, ...]) -> list[dict]:
    """The entries of ``wanted`` providers, read in one read transaction."""
    connection = _open_existing(database_path(database))
    if connection is None:
        return [_entry(None, provider, moment) for provider in wanted]
    try:
        connection.execute("BEGIN")                        # ended, with nothing written, by the close below
        return [_entry(connection, provider, moment) for provider in wanted]
    except storage.StorageError as failure:
        raise _Refusal("database_invalid", f"the database cannot be read: {failure}") from None
    finally:
        connection.close()


def providers(database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """Every known provider: state, last successful refresh, snapshot count and offer counts."""
    return _answer("providers", now, lambda moment: {"providers": _entries(database, moment, KNOWN_PROVIDERS)})


def provider(id: str, database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """One known provider, as ``providers`` lists it."""
    def body(moment: datetime) -> dict:
        if id not in KNOWN_PROVIDERS:
            raise _Refusal("invalid_argument", "unknown provider; the known providers are "
                           + ", ".join(KNOWN_PROVIDERS))
        return {"provider": _entries(database, moment, (id,))[0]}
    return _answer("provider", now, body)


def _no_source(command: str, now: datetime | None) -> dict:
    coverage = {name: {"state": NO_SOURCE, "last_successful_refresh": None} for name in KNOWN_PROVIDERS}
    return _answer(command, now, lambda moment: {"rows": [], "coverage": coverage})


def discounts(now: datetime | None = None) -> dict:
    """No supported source yet."""
    return _no_source("discounts", now)


def promos(now: datetime | None = None) -> dict:
    """No supported source yet."""
    return _no_source("promos", now)


def batch(now: datetime | None = None) -> dict:
    """No supported source yet."""
    return _no_source("batch", now)
