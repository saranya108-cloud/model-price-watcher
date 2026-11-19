"""Frame-by-frame reduction for Gate 1b (Revision 2 §C.7, §C.14, §D.1, §D.4, §D.5, §D.9; AM-14 §3–§4).

Pure functions over frames the caller has already read. Policy code is handed
in as plain functions keyed by ``PolicyRef`` (R4); nothing here reads storage,
the clock or a registry of code, and no function takes ``now``.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedTokenQuote
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

from .interpret import canonical_frames
from .model import (
    CloseReason, EmittedOffer, ModelRef, NormalizedObservation, ObservationOutcome, Offer, OfferKey, OfferState,
    Presence, SnapshotInterpretation, SnapshotOutcome, StateOccurrence,
)
from .registry import (
    Manifest, PolicyDeclaration, PolicyPosture, RecognitionOutcome, declaration_for, recognize_source,
    require_declared_discriminator,
)
from .values import EvidenceKind, EvidenceRef, PolicyRef, ProvenanceRecord

RowPolicy = Callable[[SnapshotRecord, ObservationRecord], NormalizedObservation]


class MissingPolicyError(RuntimeError):
    """A recognized, consistent snapshot names a policy with no code (R6). It must never read as "no offers"."""


class PolicyContractError(RuntimeError):
    """Policy code returned a result that breaks the reducer's contract (R7, R8). A programming
    error that propagates."""


# ---------------------------------------------------------------------------
# Arguments.

def _check_manifest_and_policies(manifest: object, policies: object) -> None:
    if type(manifest) is not Manifest:
        raise TypeError("manifest must be a Manifest")
    if type(policies) is not dict:
        raise TypeError("policies must be a dict")
    for key, code in policies.items():
        if type(key) is not PolicyRef:
            raise TypeError("policies keys must be PolicyRef")
        if not callable(code):
            raise TypeError("policies values must be callable")
    for key in policies:
        declaration_for(manifest, key)                      # RegistryError for an undeclared policy


def _check_frame(frame: object) -> SnapshotFrame:
    if type(frame) is not SnapshotFrame:
        raise TypeError("frame must be a SnapshotFrame")
    if type(frame.snapshot) is not SnapshotRecord:
        raise TypeError("snapshot must be a SnapshotRecord")
    (ordered,) = canonical_frames(frame.snapshot.provider, (frame,))
    return ordered


# ---------------------------------------------------------------------------
# One snapshot.

def _row_ref(snapshot: SnapshotRecord, row: ObservationRecord) -> EvidenceRef:
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, row.offering_id, snapshot.provider,
                       snapshot.source.location, None, "$", row.observed_at)


def _provenance_records(state) -> list[ProvenanceRecord]:
    records = [component.provenance for group in state.price_groups for component in group.components]
    records.extend(limit.provenance for limit in state.usage_limits)
    records.extend(reference.provenance for reference in state.program_references)
    return records


def _check_result(result: object, declaration: PolicyDeclaration, policy: PolicyRef,
                  ref: EvidenceRef) -> NormalizedObservation:
    """The R7 and R8 checks on one result of policy code."""
    if type(result) is not NormalizedObservation:
        raise PolicyContractError(f"{policy!r} returned {type(result).__name__}, not a NormalizedObservation")
    if result.outcome is ObservationOutcome.SUPPRESSED_BY_SNAPSHOT:
        raise PolicyContractError(f"{policy!r} returned SUPPRESSED_BY_SNAPSHOT; only the reducer suppresses")
    if result.policy != policy:
        raise PolicyContractError(f"{policy!r} returned a result naming {result.policy!r}")
    if dataclasses.replace(result.evidence, source_contract=None) != ref:
        raise PolicyContractError(f"{policy!r} returned evidence that is not the row it read")
    if declaration.posture is PolicyPosture.EVIDENCE_ONLY and result.outcome is not ObservationOutcome.EVIDENCE_ONLY:
        raise PolicyContractError(f"evidence-only {policy!r} returned {result.outcome.name}")
    for emitted in result.emitted:
        require_declared_discriminator(declaration, emitted.key.product_discriminator)   # OI-13
    for emitted in result.emitted:
        if not emitted.state.price_groups:                                   # T4, U2 decision E12
            raise PolicyContractError(f"{policy!r} emitted a state with no price group")
    for emitted in result.emitted:
        for record in _provenance_records(emitted.state):
            if record.policy != policy:
                raise PolicyContractError(f"provenance in a state built by {policy!r} names {record.policy!r}")
            if not record.evidence:
                raise PolicyContractError(f"provenance in a state built by {policy!r} holds no evidence")
            for item in record.evidence:
                if dataclasses.replace(item, source_contract=None, field_path="$") != ref:
                    raise PolicyContractError(f"provenance in a state built by {policy!r} cites another row")
    return result


# ---------------------------------------------------------------------------
# Unchanged rows (R14). A row's retained evidence becomes a key of tuples, type
# objects, ints and strs, so that comparing two keys is exact and never raises.

def _same_as_nothing() -> object:
    """A key part that equals no other key part: values of other types are never the same."""
    return object()


def _exact(value: object) -> object:
    kind = type(value)
    if value is None or kind is str or kind is int or kind is bool:
        return (kind, value)
    if kind is Decimal:
        return (kind, value.as_tuple())               # never compares Decimals, so NaN and sNaN are safe
    if kind is list:
        return (kind, tuple(_exact(item) for item in value))
    if kind is dict:
        return (kind, frozenset((_exact(key), _exact(item)) for key, item in value.items()))
    return _same_as_nothing()


def _quote_key(quote: object) -> object:
    if quote is None:
        return (None,)
    if type(quote) is not AdvertisedTokenQuote:
        return _same_as_nothing()
    basis = quote.basis
    if not dataclasses.is_dataclass(basis) or isinstance(basis, type):
        return _same_as_nothing()
    fields = tuple((field.name, _exact(getattr(basis, field.name))) for field in dataclasses.fields(basis))
    return (type(quote), type(basis), fields, _exact(quote.input_usd_per_million),
            _exact(quote.output_usd_per_million))


def _retained_key(row: ObservationRecord) -> tuple:
    """The retained evidence of a row; ``snapshot_id`` and ``observed_at`` are left out."""
    return (_exact(row.input_per_million), _exact(row.output_per_million), _exact(row.conditions),
            _exact(row.source_record), _quote_key(row.advertised_quote))


def _reused(earlier: NormalizedObservation, row: ObservationRecord) -> NormalizedObservation:
    """The earlier result with a new evidence ref; its states keep their provenance (R14)."""
    evidence = dataclasses.replace(earlier.evidence, snapshot_id=row.snapshot_id, observed_at=row.observed_at)
    return NormalizedObservation(evidence, earlier.policy, earlier.outcome, earlier.reason, earlier.emitted)


def interpret_snapshot(manifest: Manifest, policies: dict[PolicyRef, RowPolicy], frame: SnapshotFrame,
                       memo: dict | None = None) -> SnapshotInterpretation:
    """Recognize one snapshot, check it, and run its policy's code on each row (§D.1, AM-14 §3).

    ``memo`` is a dict the caller owns and passes again with the next frame of the same
    provider; a row unchanged from the previous snapshot is then not interpreted again (R14).
    Its contents are private to this module. ``None`` means no memory.
    """
    _check_manifest_and_policies(manifest, policies)
    if memo is not None and type(memo) is not dict:
        raise TypeError("memo must be a dict or None")
    return _interpret(manifest, policies, _check_frame(frame), memo)


def _interpret(manifest: Manifest, policies: dict[PolicyRef, RowPolicy], frame: SnapshotFrame,
               memo: dict | None) -> SnapshotInterpretation:
    """``interpret_snapshot`` on checked arguments and a frame already in storage order."""
    snapshot, rows = frame.snapshot, frame.observations
    recognition = recognize_source(manifest, provider=snapshot.provider, location=snapshot.source.location,
                                   metadata=snapshot.source.metadata, row_count=len(rows))
    previous = {}
    if memo is not None:                     # only the immediately preceding snapshot is remembered
        previous = dict(memo)
        memo.clear()

    if recognition.outcome is not RecognitionOutcome.RECOGNIZED:              # R16: no policy code runs
        if recognition.outcome is RecognitionOutcome.UNSUPPORTED_SOURCE:
            outcome, policy, reason = SnapshotOutcome.UNSUPPORTED_SOURCE, None, recognition.unsupported_reason
        else:
            outcome, policy, reason = (SnapshotOutcome.SNAPSHOT_INCONSISTENT, recognition.binding.policy,
                                       recognition.inconsistency_reason)
        observations = tuple(NormalizedObservation(_row_ref(snapshot, row), policy,
                                                   ObservationOutcome.SUPPRESSED_BY_SNAPSHOT, reason.name, ())
                             for row in rows)
        return SnapshotInterpretation(snapshot.id, policy, outcome, recognition.unsupported_reason,
                                      recognition.inconsistency_reason, observations)

    binding = recognition.binding
    policy = binding.policy
    if policy not in policies:
        raise MissingPolicyError(f"no policy code for {policy!r}")
    code, declaration = policies[policy], declaration_for(manifest, policy)
    remembered = {}
    results = []
    for row in rows:
        key = None if memo is None else _retained_key(row)
        earlier = previous.get(row.offering_id)
        if earlier is not None and earlier[0] == binding and earlier[1] == key:
            result = _reused(earlier[2], row)
        else:
            result = _check_result(code(snapshot, row), declaration, policy, _row_ref(snapshot, row))
        results.append(result)
        if memo is not None:
            remembered[row.offering_id] = (binding, key, result)
    observations = tuple(results)
    if memo is not None:
        memo.update(remembered)

    if declaration.posture is PolicyPosture.EVIDENCE_ONLY:
        outcome = SnapshotOutcome.EVIDENCE_ONLY
    elif any(o.outcome is ObservationOutcome.ROW_INCONSISTENT for o in observations):
        outcome = SnapshotOutcome.PARTIALLY_INTERPRETED
    else:
        outcome = SnapshotOutcome.INTERPRETED
    return SnapshotInterpretation(snapshot.id, policy, outcome, None, None, observations)


# ---------------------------------------------------------------------------
# History (§D.5; AM-14 §4).

@dataclass(frozen=True)
class Reduction:
    """One provider's history: every snapshot's interpretation in storage order, and its offers by offer_id."""

    provider: str
    snapshots: tuple[SnapshotInterpretation, ...]
    offers: tuple[Offer, ...]

    def __post_init__(self) -> None:
        if type(self.provider) is not str:
            raise TypeError("provider must be str")
        if type(self.snapshots) is not tuple or any(type(s) is not SnapshotInterpretation for s in self.snapshots):
            raise TypeError("snapshots must be a tuple of SnapshotInterpretation")
        if type(self.offers) is not tuple or any(type(o) is not Offer for o in self.offers):
            raise TypeError("offers must be a tuple of Offer")
        ids = [offer.offer_id for offer in self.offers]
        if any(later <= earlier for earlier, later in zip(ids, ids[1:])):
            raise ValueError("offers must be in strictly increasing offer_id order")


_ROW_PRESENCE = {
    ObservationOutcome.ROW_INCONSISTENT: (CloseReason.UNINTERPRETABLE, Presence.LATEST_ROW_INCONSISTENT),
    ObservationOutcome.EVIDENCE_ONLY: (CloseReason.UNINTERPRETABLE, Presence.LATEST_EVIDENCE_ONLY),
    ObservationOutcome.INTERPRETED: (CloseReason.ABSENT, Presence.ABSENT_FROM_LATEST),     # R13
    ObservationOutcome.PARTIAL: (CloseReason.ABSENT, Presence.ABSENT_FROM_LATEST),
}
_SNAPSHOT_PRESENCE = {
    SnapshotOutcome.UNSUPPORTED_SOURCE: (CloseReason.UNINTERPRETABLE, Presence.LATEST_SNAPSHOT_UNSUPPORTED),
    SnapshotOutcome.SNAPSHOT_INCONSISTENT: (CloseReason.UNINTERPRETABLE, Presence.LATEST_SNAPSHOT_INCONSISTENT),
}
_ABSENT = (CloseReason.ABSENT, Presence.ABSENT_FROM_LATEST)


class _Track:
    """The reducer's working record for one offer. Never returned."""

    __slots__ = ("key", "offer_id", "display_name", "closed", "state", "evidence", "episode", "presence")

    def __init__(self, key: OfferKey, offer_id: str) -> None:
        self.key, self.offer_id = key, offer_id
        self.display_name = None
        self.closed: list[StateOccurrence] = []
        self.state: OfferState | None = None              # the open occurrence's state, if one is open
        self.evidence: list[EvidenceRef] = []
        self.episode = -1
        self.presence: Presence | None = None

    def close(self, reason: CloseReason) -> None:
        if self.state is not None:
            self.closed.append(self._occurrence(reason))
            self.state, self.evidence = None, []

    def open(self, state: OfferState, ref: EvidenceRef, *, new_episode: bool) -> None:
        if new_episode:
            self.episode += 1
        self.state, self.evidence = state, [ref]

    def _occurrence(self, reason: CloseReason) -> StateOccurrence:
        first, last = self.evidence[0], self.evidence[-1]
        return StateOccurrence(self.offer_id, len(self.closed), self.state, self.state.content_digest,
                               first.snapshot_id, first.observed_at, last.snapshot_id, last.observed_at,
                               self.episode, reason, tuple(self.evidence))

    def offer(self) -> Offer:
        occurrences = list(self.closed)
        if self.state is not None:
            occurrences.append(self._occurrence(CloseReason.OPEN))
        key = self.key
        model = ModelRef(key.seller_id, key.commercial_channel_id, key.exact_provider_catalog_id, self.display_name)
        return Offer(key, self.offer_id, model, tuple(occurrences), self.presence)


def _emit(track: _Track, emitted: EmittedOffer, observation: NormalizedObservation,
          snapshot: SnapshotRecord, previous: SnapshotRecord | None) -> None:
    """§D.5 steps 2–3 for an offer its row emits (R10)."""
    ref, state = observation.evidence, emitted.state
    track.display_name, track.presence = emitted.display_name, Presence.PRESENT     # R15
    if track.state is None:
        track.open(state, ref, new_episode=True)
        return
    if (previous is not None and snapshot.started_at < previous.completed_at) \
            or ref.observed_at <= track.evidence[-1].observed_at:
        track.close(CloseReason.TIME_ORDER_RESET)
        track.open(state, ref, new_episode=False)
    elif state.content_digest != track.state.content_digest:
        track.close(CloseReason.CONTENT_CHANGED)
        track.open(state, ref, new_episode=False)
    else:
        track.evidence.append(ref)


def reduce_history(manifest: Manifest, policies: dict[PolicyRef, RowPolicy], provider: str,
                   frames: tuple[SnapshotFrame, ...]) -> Reduction:
    """Reduce one provider's stored history, snapshot by snapshot in storage order (§D.5, R9–R13)."""
    _check_manifest_and_policies(manifest, policies)
    ordered = canonical_frames(provider, frames)
    snapshots: list[SnapshotInterpretation] = []
    memo: dict = {}
    tracks: dict[str, _Track] = {}
    previous: SnapshotRecord | None = None
    for frame in ordered:
        interpretation = _interpret(manifest, policies, frame, memo)
        snapshots.append(interpretation)
        barrier = _SNAPSHOT_PRESENCE.get(interpretation.outcome)
        if barrier is not None:                                              # no row of it is read
            for track in tracks.values():
                track.close(barrier[0])
                track.presence = barrier[1]
        else:
            rows = {o.evidence.offering_id: o for o in interpretation.observations}
            emitted: dict[str, tuple[EmittedOffer, NormalizedObservation]] = {}
            for observation in interpretation.observations:
                for item in observation.emitted:
                    emitted[item.state.offer_id] = (item, observation)
                    if item.state.offer_id not in tracks:
                        tracks[item.state.offer_id] = _Track(item.key, item.state.offer_id)
            for track in tracks.values():
                if track.offer_id in emitted:
                    item, observation = emitted[track.offer_id]
                    _emit(track, item, observation, frame.snapshot, previous)
                    continue
                row = rows.get(track.key.exact_provider_catalog_id)
                reason, presence = _ABSENT if row is None else _ROW_PRESENCE[row.outcome]
                track.close(reason)
                track.presence = presence
        previous = frame.snapshot
    offers = tuple(tracks[offer_id].offer() for offer_id in sorted(tracks))
    return Reduction(provider, tuple(snapshots), offers)
