"""Interpretation inputs for Gate 1b: storage order and the input fingerprint (AM-8 §2; Revision 2 §D.5, §D.7).

Pure functions over frames the caller has already read. Nothing here reads
storage, the clock or the registry. ``input_tree`` is the definition of the
fingerprint; ``input_digest`` produces the same digest one snapshot at a time,
so a long history is never held in tree form (H9).
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import Decimal

from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedQuoteBasis, AdvertisedTokenQuote, SourceMetadata
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

from .canonical import Tagged, canonical_number, canonical_timestamp, encode_tagged
from .model import FreshnessBasisKind, FreshnessCategory, Offer, OfferEvaluation, Presence
from .temporal import assess_freshness, evaluate_restriction, require_now, summarize_status
from .values import known

_INPUT_PREFIX = "mpw-input-v1"
_QUOTE_BASIS_FIELDS = ("stream_id", "price_kind", "currency", "unit", "billing_dimension", "tier",
                       "interpretation_policy", "conditions_key")


# ---------------------------------------------------------------------------
# Storage order (H5) and structural checks (H6).

def _require_type(name: str, value: object, kind: type) -> None:
    if type(value) is not kind:
        raise TypeError(f"{name} must be {kind.__name__}")


def _require_aware(name: str, value: object) -> None:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")


def _check_frame_types(frame: object) -> None:
    _require_type("frame", frame, SnapshotFrame)
    snapshot = frame.snapshot
    _require_type("snapshot", snapshot, SnapshotRecord)
    _require_type("snapshot id", snapshot.id, int)
    _require_type("snapshot provider", snapshot.provider, str)
    _require_type("snapshot source", snapshot.source, SourceMetadata)
    _require_type("source location", snapshot.source.location, str)
    _require_type("source metadata", snapshot.source.metadata, dict)
    _require_type("observations", frame.observations, tuple)
    for row in frame.observations:
        _require_type("observation", row, ObservationRecord)
        _require_type("observation snapshot_id", row.snapshot_id, int)
        _require_type("offering_id", row.offering_id, str)


def _check_frame_values(provider: str, frame: SnapshotFrame) -> None:
    snapshot = frame.snapshot
    if snapshot.provider != provider:
        raise ValueError(f"snapshot {snapshot.id} belongs to {snapshot.provider!r}, not {provider!r}")
    _require_aware("started_at", snapshot.started_at)
    _require_aware("completed_at", snapshot.completed_at)
    offering_ids = set()
    for row in frame.observations:
        if row.snapshot_id != snapshot.id:
            raise ValueError(f"a row of snapshot {row.snapshot_id} is filed under snapshot {snapshot.id}")
        if row.offering_id in offering_ids:
            raise ValueError(f"offering_id {row.offering_id!r} repeats in snapshot {snapshot.id}")
        offering_ids.add(row.offering_id)
        _require_aware("observed_at", row.observed_at)


def canonical_frames(provider: str, frames: tuple[SnapshotFrame, ...]) -> tuple[SnapshotFrame, ...]:
    """Check one provider's frames and return them in storage order: snapshots by
    ``(completed_at, id)``, rows by ``offering_id`` code point. The input is not altered."""
    _require_type("provider", provider, str)
    _require_type("frames", frames, tuple)
    for frame in frames:
        _check_frame_types(frame)
    if not provider.strip():
        raise ValueError("provider must be nonblank")
    ids = set()
    for frame in frames:
        _check_frame_values(provider, frame)
        if frame.snapshot.id in ids:
            raise ValueError(f"snapshot id {frame.snapshot.id} repeats")
        ids.add(frame.snapshot.id)

    ordered = []
    for frame in sorted(frames, key=lambda f: (f.snapshot.completed_at, f.snapshot.id)):
        rows = tuple(sorted(frame.observations, key=lambda row: row.offering_id))
        ordered.append(frame if rows == frame.observations else SnapshotFrame(frame.snapshot, rows))
    return tuple(ordered)


# ---------------------------------------------------------------------------
# Tagged forms (H4, H7, H8, H10).

def _money(value: object) -> Tagged:
    if value is None:
        return ("n",)
    if type(value) is not Decimal:
        raise TypeError("a money value must be a Decimal or None")
    return ("d", canonical_number(value))


def _json_tag(value: object) -> Tagged:
    """The tagged form of a JSON-shaped value; any other type at any depth raises TypeError.

    Same output as ``canonical.tag`` for these types, but tuples, PreTagged trees,
    datetimes, enum members and dataclasses are rejected, so two inputs that differ
    can never share a fingerprint.
    """
    kind = type(value)
    if value is None:
        return ("n",)
    if kind is bool:
        return ("b", value)
    if kind is str:
        return ("s", value)
    if kind is int or kind is Decimal:
        return ("d", canonical_number(value))
    if kind is list:
        return ("a", tuple(_json_tag(item) for item in value))
    if kind is dict:
        for key in value:
            if type(key) is not str:
                raise TypeError("evidence object keys must be str")
        return ("o", tuple((key, _json_tag(value[key])) for key in sorted(value)))
    raise TypeError(f"evidence must be JSON-shaped, not {kind.__name__}")


def _evidence(name: str, value: object) -> Tagged:
    _require_type(name, value, dict)
    return _json_tag(value)


def _quote(quote: object) -> Tagged:
    if quote is None:
        return ("n",)
    _require_type("advertised_quote", quote, AdvertisedTokenQuote)
    _require_type("quote basis", quote.basis, AdvertisedQuoteBasis)
    fields = []
    for name in _QUOTE_BASIS_FIELDS:
        value = getattr(quote.basis, name)
        _require_type(f"quote basis {name}", value, str)
        fields.append((name, ("s", value)))
    fields.append(("input_usd_per_million", _money(quote.input_usd_per_million)))
    fields.append(("output_usd_per_million", _money(quote.output_usd_per_million)))
    return ("r", "AdvertisedTokenQuote", tuple(fields))


def _observation_tree(row: ObservationRecord) -> Tagged:
    return ("a", (
        ("d", canonical_number(row.snapshot_id)),
        ("s", row.offering_id),
        ("t", canonical_timestamp(row.observed_at)),
        _money(row.input_per_million),
        _money(row.output_per_million),
        _evidence("conditions", row.conditions),
        _evidence("source_record", row.source_record),
        _quote(row.advertised_quote),
    ))


def _snapshot_tree(frame: SnapshotFrame) -> Tagged:
    snapshot = frame.snapshot
    return ("a", (
        ("d", canonical_number(snapshot.id)),
        ("s", snapshot.provider),
        ("t", canonical_timestamp(snapshot.started_at)),
        ("t", canonical_timestamp(snapshot.completed_at)),
        ("s", snapshot.source.location),
        _evidence("source metadata", snapshot.source.metadata),
        ("a", tuple(_observation_tree(row) for row in frame.observations)),
    ))


def _ordered_providers(frames_by_provider: object) -> list[tuple[str, tuple[SnapshotFrame, ...]]]:
    _require_type("frames_by_provider", frames_by_provider, dict)
    for name in frames_by_provider:
        _require_type("provider name", name, str)
    return [(name, canonical_frames(name, frames_by_provider[name])) for name in sorted(frames_by_provider)]


def input_tree(frames_by_provider: dict[str, tuple[SnapshotFrame, ...]]) -> Tagged:
    """The definition of the input fingerprint as one tagged tree. For tests and small inputs."""
    return ("a", tuple(
        ("a", (("s", name), ("a", tuple(_snapshot_tree(frame) for frame in frames))))
        for name, frames in _ordered_providers(frames_by_provider)))


def input_digest(frames_by_provider: dict[str, tuple[SnapshotFrame, ...]]) -> str:
    """``digest("mpw-input-v1", input_tree(frames_by_provider))``, hashed one snapshot at a time.

    The framing text below is exactly what ``encode_tagged`` writes for the
    arrays of ``input_tree``: ``["a",[`` items joined by commas ``]]``.
    """
    providers = _ordered_providers(frames_by_provider)
    hasher = hashlib.sha256((_INPUT_PREFIX + "\n").encode("utf-8"))
    hasher.update(b'["a",[')
    for provider_index, (name, frames) in enumerate(providers):
        if provider_index:
            hasher.update(b",")
        hasher.update(b'["a",[' + encode_tagged(("s", name)).encode("utf-8") + b',["a",[')
        for frame_index, frame in enumerate(frames):
            if frame_index:
                hasher.update(b",")
            hasher.update(encode_tagged(_snapshot_tree(frame)).encode("utf-8"))
        hasher.update(b"]]]]")
    hasher.update(b"]]")
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# An offer at ``now`` (§F.3, §F.4; AM-15 §5–§6; T2, T3).

def evaluate_offer(offer: Offer, now: datetime) -> OfferEvaluation:
    """The facts about one offer at ``now``. A PRESENT offer's evidence is live-feed evidence
    observed at its open occurrence's last observation; an offer that is not PRESENT has only
    its presence, with no fallback to an earlier state."""
    _require_type("offer", offer, Offer)
    require_now(now)
    if offer.presence is not Presence.PRESENT:
        return OfferEvaluation(offer.offer_id, offer.presence, None, (), summarize_status(offer.presence, None, ()))
    occurrence = offer.last_known_occurrence
    freshness = assess_freshness(FreshnessCategory.LIVE_FEED, FreshnessBasisKind.OBSERVED,
                                 known(occurrence.last_observed_at), now)
    group_states = tuple(evaluate_restriction(group.applicability.time_restriction, now)
                         for group in occurrence.state.price_groups)
    return OfferEvaluation(offer.offer_id, offer.presence, freshness, group_states,
                           summarize_status(offer.presence, freshness.state, group_states))
