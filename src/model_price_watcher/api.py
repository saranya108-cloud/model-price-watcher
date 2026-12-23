"""The candidate interface of Model Price Watcher (Phase B, units B1 to B5): ``api_version`` 0.1.

This is the only supported import surface. Every function returns one envelope, a dict made only of
JSON types, and never raises:

    {"api_version": "0.1", "ok": true,  "command": ..., "generated_at": ..., "data": {...}}
    {"api_version": "0.1", "ok": false, "command": ..., "generated_at": ..., "error": {...}}

Unit B1 holds the envelope, the error answers, the database path, ``providers``, ``provider`` and the
three commands that have no supported source yet. Unit B2 adds the offer row and ``price``. Unit B3
adds ``free`` and its list of free runs that ended. Unit B4 adds ``deals``. Unit B5 adds ``refresh``,
the only function that uses the network or writes, and the answer to a command line that cannot be
read. A query opens the database for reading only, so it never creates or changes one. It is the one
production module outside ``offers/`` that imports ``offers`` (matrix row GB-3 as amended for Phase B).

Every fact about an offer comes from the report of ``offers.interpret.read_offers``. This module adds
no pricing rule: it selects, orders and labels records that report already holds.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from model_price_watcher import refreshing, storage, watchlist as watchlist_store
from model_price_watcher.offers.interpret import read_offers
from model_price_watcher.offers.model import (
    CloseReason, FreeWarningCode, FreshnessState, Presence, TimeRestrictionKind,
)
from model_price_watcher.offers.values import ValueState
from model_price_watcher.providers.cheaper_inference import STREAM_ID as CHEAPER_INFERENCE

API_VERSION = "0.1"
OPENROUTER = "openrouter"
KNOWN_PROVIDERS = (CHEAPER_INFERENCE, OPENROUTER)          # in the order every answer lists them
DATABASE_VARIABLE = "MPW_DB"
REFRESH_REMEDY = "run mpw refresh"
SUGGESTION_LIMIT = 20
RECENT = timedelta(days=30)                                # the recent period of spec section 7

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


def amount_text(value: Decimal) -> str:
    """A decimal in plain notation: no exponent and no trailing zeros."""
    return "0" if value == 0 else format(value.normalize(), "f")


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
    The one connection is read-only from the start, so nothing can be created or changed through it."""
    if not path.is_file():
        return None
    connection = None
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
        connection.row_factory = sqlite3.Row
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            connection.close()
            return None
        if version != storage.SCHEMA_VERSION:
            raise storage.StorageError(f"schema version {version} is not the supported version")
        connection.execute("PRAGMA foreign_keys = ON")
        storage._verify_schema(connection, version)        # the check ``storage.open_database`` makes
        return connection
    except (storage.StorageError, sqlite3.Error) as failure:
        if connection is not None:
            connection.close()
        if not path.is_file():                             # it went away after the first look: no database
            return None
        raise _Refusal("database_invalid", f"the database cannot be opened: {failure}") from None


@contextmanager
def _reading(database):
    """Open a read-only snapshot. The report releases it once all reads finish.
    Closing the connection also ends it on early returns and errors."""
    connection = _open_existing(database_path(database))
    try:
        if connection is not None:
            connection.execute("BEGIN")
        yield connection
    except storage.StorageError as failure:
        raise _Refusal("database_invalid", f"the database cannot be read: {failure}") from None
    finally:
        if connection is not None:
            connection.close()


def _report(connection: sqlite3.Connection, snapshots: tuple, moment: datetime):
    """The report of OpenRouter's stored history at ``moment``; ``snapshots`` is not empty."""
    if moment < max(snapshot.completed_at for snapshot in snapshots):
        raise _Refusal("time_before_data", "the time of the question is earlier than the latest stored snapshot",
                       remedy="check the computer's clock")
    # This private connection is read-only. Release its snapshot after the last storage
    # read so a refresh can commit while the detached frames are being interpreted.
    return read_offers(connection, providers=(OPENROUTER,), now=moment, after_read=connection.rollback)


def _state(report) -> str:
    """``stale`` when the latest snapshot has offers and none of them is fresh, else ``supported``."""
    present = [evaluation for evaluation in report.evaluations if evaluation.presence is Presence.PRESENT]
    fresh = [evaluation for evaluation in present if evaluation.freshness.state is FreshnessState.FRESH]
    return STALE if present and not fresh else SUPPORTED


def _entry(connection: sqlite3.Connection | None, provider: str, snapshots: tuple, moment: datetime) -> dict:
    """One provider of ``providers``: its state, last successful refresh, snapshots and offer counts."""
    entry = {"provider": provider, "state": UNAVAILABLE, "last_successful_refresh": None,
             "snapshot_count": len(snapshots), "offers": None}
    if not snapshots:
        return entry
    entry["last_successful_refresh"] = time_text(max(snapshot.completed_at for snapshot in snapshots))
    if provider != OPENROUTER:
        entry["state"] = EVIDENCE_ONLY
        return entry
    report = _report(connection, snapshots, moment)
    present = [evaluation for evaluation in report.evaluations if evaluation.presence is Presence.PRESENT]
    entry["state"] = _state(report)
    entry["offers"] = {"present": len(present),
                       "current": sum(1 for evaluation in present if evaluation.status.current)}
    return entry


def _entries(database, moment: datetime, wanted: tuple[str, ...]) -> list[dict]:
    """The entries of ``wanted`` providers, read in one read transaction."""
    with _reading(database) as connection:
        # Capture every provider's metadata before the OpenRouter report releases the snapshot.
        snapshots = {name: storage.get_successful_snapshots(connection, name) if connection is not None else ()
                     for name in wanted}
        return [_entry(connection, name, snapshots[name], moment) for name in wanted]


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


# ---------------------------------------------------------------------------
# The offer row and ``price`` (interface spec section 6).

class _View:
    """One report of OpenRouter, with what a row needs to find by offer, occurrence and snapshot."""

    def __init__(self, connection: sqlite3.Connection | None, moment: datetime):
        snapshots = () if connection is None else storage.get_successful_snapshots(connection, OPENROUTER)
        if not snapshots:
            raise _Refusal("no_data", "there is no OpenRouter data yet", remedy=REFRESH_REMEDY)
        self.report = report = _report(connection, snapshots, moment)
        self.evaluations = {item.offer_id: item for item in report.evaluations}
        self.policies = {item.snapshot_id: item.policy
                         for reduction in report.reductions for item in reduction.snapshots}
        self.assessments = {(item.offer_id, item.occurrence_index, item.group_index): item
                            for item in report.free_assessments}
        self.free_occurrences = {(item.offer_id, item.occurrence_index) for item in report.free_assessments}
        self.following = dict(zip((snapshot.id for snapshot in snapshots), snapshots[1:]))
        entry = {"state": _state(report),
                 "last_successful_refresh": time_text(max(snapshot.completed_at for snapshot in snapshots))}
        if entry["state"] == STALE:
            entry["remedy"] = REFRESH_REMEDY
        self.coverage = {CHEAPER_INFERENCE: {"state": NO_SOURCE, "last_successful_refresh": None},
                         OPENROUTER: entry}

    def free_since(self, offer, index: int) -> datetime:
        """The first observation of the free run that holds occurrence ``index``: the longest series of
        consecutive occurrences, in one presence episode, each with a FREE assessment."""
        episode, start = offer.occurrences[index].presence_episode, index
        while (start > 0 and offer.occurrences[start - 1].presence_episode == episode
               and (offer.offer_id, start - 1) in self.free_occurrences):
            start -= 1
        return offer.occurrences[start].first_observed_at


def _known(value):
    return value.value if value.state is ValueState.KNOWN else None


def _price(component) -> dict:
    amount, unit = _known(component.amount), _known(component.unit)
    row = {"dimension": component.dimension.kind.value, "role": component.commercial_role.value,
           "amount": None if amount is None else amount_text(amount),
           "amount_state": component.amount.state.value,
           "currency": _known(component.currency),
           "unit": None if unit is None else {"kind": unit.kind, "quantity": unit.quantity}}
    if component.dimension.other is not None:
        row["dimension_other"] = component.dimension.other
    return row


def _free(view: _View, offer, index: int, group_index: int, group) -> dict | None:
    """The FREE assessment of one price group of the latest occurrence, or None when it has none."""
    assessment = view.assessments.get((offer.offer_id, index, group_index))
    if assessment is None:
        return None
    restriction = group.applicability.time_restriction
    end = _known(restriction.end) if restriction.kind is TimeRestrictionKind.BOUNDED else None
    return {"assurance": assessment.assurance.value,
            "warnings": [{"code": warning.code.value,
                          "amount": None if warning.amount is None else amount_text(warning.amount)}
                         for warning in assessment.warnings],
            "unresolved": list(assessment.unresolved),
            "free_since": time_text(view.free_since(offer, index)),
            "stated_end": None if end is None else time_text(end)}


def _offer_row(view: _View, offer) -> dict:
    """The row that ``price``, ``free`` and ``deals`` share (spec section 6.1), about the offer's latest
    occurrence. No price is shown for an offer that is not current."""
    evaluation = view.evaluations[offer.offer_id]
    index = len(offer.occurrences) - 1
    occurrence = offer.occurrences[index]
    (location,) = {ref.source_location for ref in occurrence.evidence
                   if ref.snapshot_id == occurrence.last_snapshot_id}
    policy, freshness = view.policies[occurrence.last_snapshot_id], evaluation.freshness
    groups = None
    if evaluation.status.current:
        groups = [{"group_index": group_index,
                   "prices": [_price(component) for component in group.components],
                   "free": _free(view, offer, index, group_index, group)}
                  for group_index, group in enumerate(occurrence.state.price_groups)]
    return {"provider": OPENROUTER,
            "offering_id": offer.offer_key.exact_provider_catalog_id,
            "offer_id": offer.offer_id,
            "observed_at": time_text(occurrence.last_observed_at),
            "source": {"snapshot_id": occurrence.last_snapshot_id, "location": location},
            "policy": {"id": policy.policy_id, "version": policy.version},
            "freshness": None if freshness is None else {
                "state": freshness.state.value,
                "deadline": None if freshness.deadline is None else time_text(freshness.deadline)},
            "status": {"current": evaluation.status.current,
                       "reasons": [reason.value for reason in evaluation.status.all_reasons]},
            "groups": groups,
            "unresolved_programs": [{"reference": fact.reference, "kind": fact.kind.value}
                                    for fact in view.report.unresolved_programs
                                    if (fact.offer_id, fact.occurrence_index) == (offer.offer_id, index)]}


def price(text: str, database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """The list prices of the OpenRouter offering with exactly this id, or, when there is none, the ids
    that contain the text ("did you mean"). No price is compared and no equivalence is implied."""
    def body(moment: datetime) -> dict:
        if type(text) is not str or not text.strip(" "):
            raise _Refusal("invalid_argument", "price needs the text of an offering id")
        with _reading(database) as connection:
            view = _View(connection, moment)
            matches = [offer for offer in view.report.offers
                       if offer.offer_key.exact_provider_catalog_id == text]
            if matches:
                (offer,) = matches
                return {"kind": "match", "query": text, "offer": _offer_row(view, offer), "suggestions": None,
                        "coverage": view.coverage}
            found = sorted({offer.offer_key.exact_provider_catalog_id for offer in view.report.offers
                            if offer.presence is Presence.PRESENT
                            and text in offer.offer_key.exact_provider_catalog_id})
            return {"kind": "suggestions", "query": text, "offer": None,
                    "suggestions": {"offering_ids": found[:SUGGESTION_LIMIT], "total": len(found)},
                    "coverage": view.coverage}
    return _answer("price", now, body)


# ---------------------------------------------------------------------------
# ``free`` and the free runs that ended (interface spec section 7.1).

_ENDINGS = {CloseReason.CONTENT_CHANGED: "no_longer_free", CloseReason.TIME_ORDER_RESET: "no_longer_free",
            CloseReason.ABSENT: "absent", CloseReason.UNINTERPRETABLE: "not_readable"}


def _free_runs(view: _View, offer) -> list[tuple[int, int]]:
    """The free runs of one offer, each as the indexes of its first and last occurrence: the longest
    series of consecutive occurrences, in one presence episode, each with a FREE assessment."""
    runs: list[tuple[int, int]] = []
    for index, occurrence in enumerate(offer.occurrences):
        if (offer.offer_id, index) not in view.free_occurrences:
            continue
        if runs and runs[-1][1] == index - 1 \
                and offer.occurrences[index - 1].presence_episode == occurrence.presence_episode:
            runs[-1] = (runs[-1][0], index)
        else:
            runs.append((index, index))
    return runs


def _ended(view: _View, offer, moment: datetime) -> list[dict]:
    """One row for each free run of the offer that has closed and whose end is in the recent period."""
    rows = []
    for first, last in _free_runs(view, offer):
        closing = offer.occurrences[last]
        if closing.close_reason is CloseReason.OPEN:
            continue
        reason = _ENDINGS[closing.close_reason]
        if reason == "no_longer_free":                     # the occurrence that follows, in the same episode
            following = offer.occurrences[last + 1]
            ended_at, ended_snapshot_id = following.first_observed_at, following.first_snapshot_id
        else:                                              # the first stored snapshot after the run's last one
            snapshot = view.following[closing.last_snapshot_id]
            ended_at, ended_snapshot_id = snapshot.completed_at, snapshot.id
        if moment - ended_at < RECENT:
            rows.append({"provider": OPENROUTER,
                         "offering_id": offer.offer_key.exact_provider_catalog_id,
                         "offer_id": offer.offer_id,
                         "reason": reason,
                         "free_since": time_text(offer.occurrences[first].first_observed_at),
                         "last_free_at": time_text(closing.last_observed_at),
                         "last_free_snapshot_id": closing.last_snapshot_id,
                         "ended_at": time_text(ended_at),
                         "ended_snapshot_id": ended_snapshot_id})
    return rows


def free(database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """Every OpenRouter offer with a FREE price group that is currently discoverable, at any assurance and
    with every warning in its row, and the free runs that ended in the recent period."""
    def body(moment: datetime) -> dict:
        with _reading(database) as connection:
            view = _View(connection, moment)
            discoveries = view.report.free_discoveries
            listed = {item.offer_id for item in discoveries if item.current_discoverable}
            fresh = {item.offer_id for item in discoveries
                     if item.freshness is not None and item.freshness.state is FreshnessState.FRESH}
            offers = sorted(view.report.offers,
                            key=lambda offer: (offer.offer_key.exact_provider_catalog_id, offer.offer_id))
            ended = []
            if view.coverage[OPENROUTER]["state"] != STALE:
                for offer in offers:
                    ended.extend(sorted(_ended(view, offer, moment), key=lambda row: row["ended_snapshot_id"]))
            return {"rows": [_offer_row(view, offer) for offer in offers if offer.offer_id in listed],
                    "ended": ended,
                    "not_listed": {"not_applicable_now": len(fresh - listed)},
                    "coverage": view.coverage}
    return _answer("free", now, body)


# ---------------------------------------------------------------------------
# ``deals`` (interface spec section 7.2).

def _change(item) -> dict:
    """One dimension of an observed change, changed or not."""
    row = {"dimension": item.dimension.kind.value,
           "previous": None if item.previous is None else amount_text(item.previous),
           "current": None if item.current is None else amount_text(item.current),
           "direction": item.direction.value}
    if item.dimension.other is not None:
        row["dimension_other"] = item.dimension.other
    return row


def _reasons(view: _View, changes: dict, candidate, moment: datetime) -> tuple[list[dict], bool, bool]:
    """The reasons a deal candidate is listed for: its observed decreases of the recent period, its FREE
    reasons whose usage limit is not unknown, and its qualified savings. Then whether it has a decrease
    that is not recent, and whether it has a FREE reason whose usage limit is unknown."""
    place, reasons, old, unknown = (candidate.offer_id, candidate.occurrence_index), [], False, False
    for group_index in candidate.observed_decreases:
        change = changes[(*place, group_index)]
        if moment - change.observed_at < RECENT:
            reasons.append({"kind": "observed_price_decrease", "group_index": group_index,
                            "observed_at": time_text(change.observed_at),
                            "changes": [_change(item) for item in change.dimension_changes]})
        else:
            old = True
    for item in candidate.free:
        warnings = view.assessments[(*place, item.group_index)].warnings
        if any(warning.code is FreeWarningCode.USAGE_LIMIT_UNKNOWN for warning in warnings):
            unknown = True
        else:
            reasons.append({"kind": "free", "group_index": item.group_index, "reason": item.reason.value})
    for item in candidate.savings:
        reasons.append({"kind": "saving", "qualifier": item.qualifier.value, "outcome": item.outcome.value,
                        "group_index": item.candidate.group_index,
                        "reference_group_index": item.reference.group_index})
    return reasons, old, unknown


def _deal_rows(view: _View, moment: datetime) -> tuple[list[dict], dict[str, int]]:
    """Build all listable deal rows and not_listed counts from a ``_View``."""
    offers = {offer.offer_id: offer for offer in view.report.offers}
    changes = {(item.offer_id, item.to_occurrence, item.to_group): item for item in view.report.changes}
    rows, counts = [], {"candidates": 0, "decrease_not_recent": 0, "free_usage_limit_unknown": 0}
    for candidate in view.report.deal_candidates:
        reasons, old, unknown = _reasons(view, changes, candidate, moment)
        if reasons:
            rows.append(dict(_offer_row(view, offers[candidate.offer_id]), reasons=reasons))
        else:
            counts["candidates"] += 1
            counts["decrease_not_recent"] += int(old)
            counts["free_usage_limit_unknown"] += int(unknown)
    rows.sort(key=lambda row: (row["offering_id"], row["offer_id"]))
    return rows, counts


def _load_watchlist_models(database) -> tuple[Path, list[str]]:
    path = watchlist_store.watchlist_path(database_path(database))
    try:
        models = watchlist_store.load_watchlist(path)
    except watchlist_store.WatchlistError as failure:
        raise _Refusal("watchlist_invalid", str(failure)) from None
    return path, models


def deals(database: str | os.PathLike | None = None, now: datetime | None = None, *,
          watchlist_only: bool = False) -> dict:
    """The deal candidates of the report that have a reason to be listed, each as its offer row with the
    reasons. A decrease is an observed price decrease: it is never called a discount or a promotion.
    When ``watchlist_only`` is true, filters rows to offerings matching the user's optional watchlist."""
    def body(moment: datetime) -> dict:
        if type(watchlist_only) is not bool:
            raise _Refusal("invalid_argument", "watchlist_only must be a boolean")
        watched_models: list[str] | None = None
        if watchlist_only:
            _, watched_models = _load_watchlist_models(database)
        with _reading(database) as connection:
            view = _View(connection, moment)
            rows, counts = _deal_rows(view, moment)
            if watchlist_only:
                assert watched_models is not None
                total_unfiltered = len(rows)
                filtered_rows = []
                for row in rows:
                    matched = watchlist_store.matching_models(row["offering_id"], watched_models)
                    if matched:
                        filtered_rows.append(dict(row, matched_watchlist=matched))
                return {
                    "rows": filtered_rows,
                    "not_listed": counts,
                    "coverage": view.coverage,
                    "watchlist": {
                        "configured": bool(watched_models),
                        "models": watched_models,
                        "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
                        "total_unfiltered_rows": total_unfiltered,
                    },
                }
            return {"rows": rows, "not_listed": counts, "coverage": view.coverage}
    return _answer("deals", now, body)


# ---------------------------------------------------------------------------
# Optional provider-agnostic watchlist (max 6 models).

def watchlist(database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """List the user's optional provider-agnostic watchlist (read-only, never creates files)."""
    def body(moment: datetime) -> dict:
        path, models = _load_watchlist_models(database)
        return {
            "action": "list",
            "configured": bool(models),
            "models": models,
            "count": len(models),
            "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
            "path": str(path),
        }
    return _answer("watchlist", now, body)


def watchlist_add(model: str, database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """Add a provider-agnostic model query to the optional watchlist (max 6 models)."""
    def body(moment: datetime) -> dict:
        path = watchlist_store.watchlist_path(database_path(database))
        try:
            models, stored, added = watchlist_store.add_model(path, model)
        except ValueError as failure:
            raise _Refusal("invalid_argument", str(failure)) from None
        except watchlist_store.WatchlistFullError as failure:
            raise _Refusal(
                "watchlist_full",
                str(failure),
                remedy="remove a model with 'mpw watchlist remove <model>' before adding another",
            ) from None
        except watchlist_store.WatchlistError as failure:
            raise _Refusal("watchlist_invalid", str(failure)) from None
        return {
            "action": "add",
            "configured": bool(models),
            "model": stored,
            "added": added,
            "already_present": not added,
            "models": models,
            "count": len(models),
            "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
            "path": str(path),
        }
    return _answer("watchlist", now, body)


def watchlist_remove(model: str, database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """Remove a model query from the optional watchlist (case-insensitive)."""
    def body(moment: datetime) -> dict:
        path = watchlist_store.watchlist_path(database_path(database))
        try:
            models, removed = watchlist_store.remove_model(path, model)
        except ValueError as failure:
            raise _Refusal("invalid_argument", str(failure)) from None
        except watchlist_store.WatchlistNotFoundError as failure:
            raise _Refusal("not_found", str(failure)) from None
        except watchlist_store.WatchlistError as failure:
            raise _Refusal("watchlist_invalid", str(failure)) from None
        return {
            "action": "remove",
            "configured": bool(models),
            "model": removed,
            "removed": True,
            "models": models,
            "count": len(models),
            "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
            "path": str(path),
        }
    return _answer("watchlist", now, body)


def watchlist_clear(database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """Clear all entries from the optional watchlist."""
    def body(moment: datetime) -> dict:
        path = watchlist_store.watchlist_path(database_path(database))
        try:
            cleared = watchlist_store.clear_watchlist(path)
        except watchlist_store.WatchlistError as failure:
            raise _Refusal("watchlist_invalid", str(failure)) from None
        return {
            "action": "clear",
            "configured": False,
            "cleared_count": cleared,
            "models": [],
            "count": 0,
            "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
            "path": str(path),
        }
    return _answer("watchlist", now, body)


def watchlist_check(database: str | os.PathLike | None = None, now: datetime | None = None) -> dict:
    """Check all watched models against all supported providers in the local catalog (read-only)."""
    def body(moment: datetime) -> dict:
        path, models = _load_watchlist_models(database)
        if not models:
            entries = _entries(database, moment, KNOWN_PROVIDERS)
            coverage = {
                item["provider"]: {
                    "state": item["state"],
                    "last_successful_refresh": item["last_successful_refresh"],
                }
                for item in entries
            }
            return {
                "action": "check",
                "configured": False,
                "models": [],
                "count": 0,
                "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
                "path": str(path),
                "entries": [],
                "deals": [],
                "coverage": coverage,
            }

        with _reading(database) as connection:
            view = _View(connection, moment)
            present_offers = sorted(
                (offer for offer in view.report.offers if offer.presence is Presence.PRESENT),
                key=lambda offer: (offer.offer_key.exact_provider_catalog_id, offer.offer_id),
            )
            all_deals, _ = _deal_rows(view, moment)
            all_ended: list[dict] = []
            if view.coverage[OPENROUTER]["state"] != STALE:
                for offer in sorted(
                    view.report.offers,
                    key=lambda item: (item.offer_key.exact_provider_catalog_id, item.offer_id),
                ):
                    all_ended.extend(sorted(_ended(view, offer, moment), key=lambda row: row["ended_snapshot_id"]))

            entries_out = []
            for query in models:
                matched_offers = [
                    _offer_row(view, offer)
                    for offer in present_offers
                    if watchlist_store.matching_models(offer.offer_key.exact_provider_catalog_id, (query,))
                ]
                matched_deals = [
                    row for row in all_deals
                    if watchlist_store.matching_models(row["offering_id"], (query,))
                ]
                matched_ended = [
                    row for row in all_ended
                    if watchlist_store.matching_models(row["offering_id"], (query,))
                ]
                entries_out.append({
                    "query": query,
                    "matched_count": len(matched_offers),
                    "offers": matched_offers,
                    "deals": matched_deals,
                    "ended_free": matched_ended,
                })

            watched_deals = []
            for row in all_deals:
                matched = watchlist_store.matching_models(row["offering_id"], models)
                if matched:
                    watched_deals.append(dict(row, matched_watchlist=matched))

            return {
                "action": "check",
                "configured": True,
                "models": models,
                "count": len(models),
                "max_models": watchlist_store.MAX_WATCHLIST_MODELS,
                "path": str(path),
                "entries": entries_out,
                "deals": watched_deals,
                "coverage": view.coverage,
            }
    return _answer("watchlist", now, body)


# ---------------------------------------------------------------------------
# ``refresh`` (interface spec section 9) and a command line that cannot be read (section 10).

def refresh(database: str | os.PathLike | None = None, *, transport=None, clock=None) -> dict:
    """Scan OpenRouter once and store the snapshot. The key is read from ``OPENROUTER_API_KEY`` only; the
    answer says that it was sent, never what it is. ``transport`` and ``clock`` are for tests."""
    def body(moment: datetime) -> dict:
        try:
            result = refreshing.openrouter(database_path(database), transport=transport, clock=clock)
        except refreshing.KeyMissing:
            raise _Refusal("credential_missing", f"{refreshing.KEY_VARIABLE} is not set to a usable key; "
                           "no request was made and nothing was opened or created",
                           remedy=f"set {refreshing.KEY_VARIABLE} to your OpenRouter API key") from None
        except refreshing.KeyRejected as failure:
            raise _Refusal("credential_invalid", f"{refreshing.KEY_VARIABLE} was rejected by OpenRouter "
                           f"(HTTP {failure.status}); no catalog snapshot was stored",
                           remedy=f"set {refreshing.KEY_VARIABLE} to a valid, active OpenRouter API key",
                           provider=OPENROUTER, retryable=False) from None
        except refreshing.ScanFailed as failure:
            raise _Refusal("refresh_failed", f"the OpenRouter scan failed: {failure.reason}; a request was "
                           f"attempted with the key of {refreshing.KEY_VARIABLE}; stored history is untouched",
                           provider=OPENROUTER, retryable=True) from None
        except refreshing.Unopenable as failure:
            raise _Refusal("database_invalid", f"the database cannot be opened: {failure}") from None
        return {"providers": [{"provider": OPENROUTER, "result": "ok", "snapshot_id": result.snapshot.id,
                               "observation_count": result.observation_count,
                               "completed_at": time_text(result.snapshot.completed_at), "key_sent": True,
                               "key_verified": True}]}
    try:
        now = None if clock is None else clock()           # the time of the answer: the clock's first reading
    except Exception as failure:
        def body(moment: datetime, failure=failure) -> dict:
            raise failure
        now = None
    return _answer("refresh", now, body)


def unreadable(message: str, now: datetime | None = None) -> dict:
    """The answer to a command line that cannot be read: ``invalid_argument``, for the command ``mpw``."""
    def body(moment: datetime) -> dict:
        raise _Refusal("invalid_argument", message)
    return _answer("mpw", now, body)
