"""Interpretation for Gate 1b: inputs, facts at ``now``, result fingerprints and the entry points
(AM-8 §2, §4–§5; AM-15 §5–§6; Revision 2 §C.15, §D.2, §D.5–§D.7, §F.3–§F.4).

Everything here except ``read_offers`` is a pure function over frames the caller
has already read; ``now`` is always a parameter and no clock is read.
``read_offers`` is the only function in the offers package that touches storage,
through storage's public reader, in one read transaction.

``input_tree`` and ``semantic_tree`` are the definitions of their fingerprints;
``input_digest`` and ``semantic_digest`` produce the same digests one snapshot
(or offer) at a time, so a long history is never held in tree form (H9, T8).
``reduce`` and ``compare`` import this module, so this module imports them only
inside functions (T15).
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Callable

from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedQuoteBasis, AdvertisedTokenQuote, SourceMetadata
from model_price_watcher.storage import ObservationRecord, SnapshotRecord, get_successful_history

from . import changes_ci_v1, classify
from .canonical import Tagged, canonical_number, canonical_timestamp, digest, encode_tagged, tag
from .changes import deal_candidate, project_observed
from .free import RULE_FREE, FreeRules, assess_free, free_classification, free_discovery
from .identity import content_tree, identity_tree
from .model import (
    IDENTITY_SCHEME, BillingScope, Classification, ClassificationKind, CurrentStatus, DealCandidate, Dimension,
    FreeAssessment, FreeDiscovery, FreshnessAssessment, FreshnessBasisKind, FreshnessCategory, ObservedPriceChange,
    Offer, OfferEvaluation, Presence, SavingsQualification, SavingsQualifier, SnapshotInterpretation,
    StateOccurrence, UnresolvedProgramFact, ZeroRateFact,
)
from .policies import ci_v1, ci_v2, openrouter
from .registry import POLICY_MANIFEST, Manifest, RegistryError, declaration_for, manifest_digest
from .temporal import assess_freshness, evaluate_restriction, require_now, summarize_status
from .values import EvidenceRef, PolicyRef, known

_INPUT_PREFIX = "mpw-input-v1"
_SEMANTIC_PREFIX = "mpw-semantic-v1"
_EVALUATION_PREFIX = "mpw-evaluation-v1"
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


# ---------------------------------------------------------------------------
# Result fingerprints (AM-8 §4–§5; T5–T9). ``semantic_tree`` and ``evaluation_tree``
# are the definitions; ``semantic_digest`` hashes the same text one snapshot or one
# offer at a time (T8).

def _number(value: int) -> Tagged:
    return ("d", canonical_number(value))


def _time(value: datetime) -> Tagged:
    return ("t", canonical_timestamp(value))


def _member(member) -> Tagged:
    return ("e", member.name)


def _optional_member(member) -> Tagged:
    return ("n",) if member is None else ("e", member.name)


def _ref_tree(ref: EvidenceRef) -> Tagged:
    contract = ("n",) if ref.source_contract is None else ("s", ref.source_contract)
    return ("a", (_member(ref.kind), _number(ref.snapshot_id), ("s", ref.offering_id), ("s", ref.snapshot_provider),
                  ("s", ref.source_location), contract, ("s", ref.field_path), _time(ref.observed_at)))


def _interpretation_tree(item: SnapshotInterpretation) -> Tagged:
    """A snapshot's policy, outcome, reason and affected rows; not every observation (T6)."""
    policy = ("n",) if item.policy is None else ("a", (("s", item.policy.policy_id), _number(item.policy.version)))
    reason = item.unsupported_reason if item.unsupported_reason is not None else item.inconsistency_reason
    affected = tuple(("a", (_ref_tree(ref), ("s", why))) for ref, why in item.affected)
    return ("a", (_number(item.snapshot_id), policy, _member(item.outcome), _optional_member(reason),
                  ("a", affected)))


def _occurrence_tree(occurrence: StateOccurrence) -> Tagged:
    """An occurrence with its content and supporting evidence refs; provenance stays out (T7)."""
    state = occurrence.state
    content = content_tree(price_groups=state.price_groups, conditions=state.conditions,
                           eligibility=state.eligibility, usage_limits=state.usage_limits,
                           program_references=state.program_references, uninterpreted=state.uninterpreted)
    return ("a", (
        _number(occurrence.occurrence_index), content, ("s", occurrence.content_digest),
        _number(occurrence.first_snapshot_id), _time(occurrence.first_observed_at),
        _number(occurrence.last_snapshot_id), _time(occurrence.last_observed_at),
        _number(occurrence.presence_episode), _member(occurrence.close_reason),
        ("a", tuple(_ref_tree(ref) for ref in occurrence.evidence)),
    ))


def _offer_tree(offer: Offer) -> Tagged:
    model = offer.model_ref
    model_tree = ("a", (("s", model.seller_id), ("s", model.commercial_channel_id),
                        ("s", model.exact_provider_catalog_id), tag(model.display_name)))
    return ("a", (identity_tree(offer.offer_key), ("s", offer.offer_id), model_tree, _member(offer.presence),
                  ("a", tuple(_occurrence_tree(occurrence) for occurrence in offer.occurrences))))


def _check_semantic_arguments(manifest_fingerprint: object, input_fingerprint: object, reductions: object) -> None:
    from .reduce import Reduction                                            # T15

    _require_type("manifest_fingerprint", manifest_fingerprint, str)
    _require_type("input_fingerprint", input_fingerprint, str)
    _require_type("reductions", reductions, tuple)
    for reduction in reductions:
        _require_type("reduction", reduction, Reduction)
    names = [reduction.provider for reduction in reductions]
    if any(later <= earlier for earlier, later in zip(names, names[1:])):
        raise ValueError("reductions must be in strictly increasing provider order")


def _offers_by_id(reductions: tuple) -> dict:
    return {offer.offer_id: offer for reduction in reductions for offer in reduction.offers}


def _change_key(change: ObservedPriceChange) -> tuple:
    """The report order of changes (V11): by offer and later occurrence, then the changes that name a group
    of the earlier occurrence, in its order, then those that do not, in the later occurrence's group order."""
    if change.from_group is not None:
        return (change.offer_id, change.to_occurrence, 0, change.from_group)
    return (change.offer_id, change.to_occurrence, 1, change.to_group)


def _check_changes(changes: object, reductions: tuple) -> None:
    """C36: ``changes`` is a tuple of ObservedPriceChange in strictly increasing ``_change_key`` order, each
    joining two adjacent occurrences of one offer of ``reductions`` in one presence episode and naming only
    price groups those occurrences have."""
    _require_type("changes", changes, tuple)
    for change in changes:
        _require_type("change", change, ObservedPriceChange)
    keys = [_change_key(change) for change in changes]
    if any(later <= earlier for earlier, later in zip(keys, keys[1:])):
        raise ValueError("changes must be in strictly increasing (offer_id, to_occurrence, group) order")
    offers = _offers_by_id(reductions)
    for change in changes:
        offer = offers.get(change.offer_id)
        if offer is None:
            raise ValueError(f"a change names offer {change.offer_id}, which is not in the reductions")
        if change.to_occurrence >= len(offer.occurrences):
            raise ValueError(f"offer {change.offer_id} has no occurrence {change.to_occurrence}")
        before, after = offer.occurrences[change.from_occurrence], offer.occurrences[change.to_occurrence]
        if (before.last_snapshot_id != change.from_snapshot_id or after.first_snapshot_id != change.to_snapshot_id
                or after.first_observed_at != change.observed_at):
            raise ValueError(f"a change of offer {change.offer_id} does not match its occurrences")
        if before.presence_episode != after.presence_episode:
            raise ValueError(f"a change of offer {change.offer_id} joins two presence episodes")
        if change.from_group is not None and change.from_group >= len(before.state.price_groups):
            raise ValueError(f"a change of offer {change.offer_id} names a group its earlier occurrence lacks")
        if change.to_group is not None and change.to_group >= len(after.state.price_groups):
            raise ValueError(f"a change of offer {change.offer_id} names a group its later occurrence lacks")


# Derived facts (V24, V25): the checks the trees, the digests and the report share.

_KIND_ORDER = {kind: index for index, kind in enumerate(ClassificationKind)}
_QUALIFIER_ORDER = {qualifier: index for index, qualifier in enumerate(SavingsQualifier)}


def _require_records(name: str, items: object, kind: type) -> None:
    _require_type(name, items, tuple)
    for item in items:
        _require_type(f"an item of {name}", item, kind)


def _require_increasing(name: str, keys: list) -> None:
    if any(later <= earlier for earlier, later in zip(keys, keys[1:])):
        raise ValueError(f"{name} must be in strictly increasing report order")


def _require_place(offers: dict, offer_id: str, occurrence_index: int, group_index: int | None) -> None:
    """The offer is in the reductions, it has the occurrence and, unless ``group_index`` is None, the
    occurrence has the price group."""
    offer = offers.get(offer_id)
    if offer is None:
        raise ValueError(f"offer {offer_id} is not in the reductions")
    if occurrence_index >= len(offer.occurrences):
        raise ValueError(f"offer {offer_id} has no occurrence {occurrence_index}")
    if group_index is not None and group_index >= len(offer.occurrences[occurrence_index].state.price_groups):
        raise ValueError(f"occurrence {occurrence_index} of offer {offer_id} has no price group {group_index}")


def _classification_key(item: Classification) -> tuple:
    group = -1 if item.group_index is None else item.group_index
    return (item.offer_id, item.occurrence_index, _KIND_ORDER[item.kind], group)


def _qualification_key(item: SavingsQualification) -> tuple:
    candidate, reference = item.candidate, item.reference
    return (candidate.offer_id, candidate.occurrence_index, _QUALIFIER_ORDER[item.qualifier], candidate.group_index,
            reference.offer_id, reference.occurrence_index, reference.group_index)


def _check_facts(reductions: tuple, classifications: object, zero_rate_facts: object, unresolved_programs: object,
                 free_assessments: object) -> None:
    """V24: the four time-independent collections, in report order, about offers, occurrences and price
    groups the reductions have, with one FREE assessment beside each FREE classification."""
    _require_records("classifications", classifications, Classification)
    _require_records("zero_rate_facts", zero_rate_facts, ZeroRateFact)
    _require_records("unresolved_programs", unresolved_programs, UnresolvedProgramFact)
    _require_records("free_assessments", free_assessments, FreeAssessment)
    _require_increasing("classifications", [_classification_key(item) for item in classifications])
    _require_increasing("zero_rate_facts", [(item.offer_id, item.occurrence_index, item.group_index)
                                            for item in zero_rate_facts])
    keys = [(item.offer_id, item.occurrence_index) for item in unresolved_programs]
    if any(later < earlier for earlier, later in zip(keys, keys[1:])):
        raise ValueError("unresolved_programs must be in offer and occurrence order")
    if len(set(unresolved_programs)) != len(unresolved_programs):
        raise ValueError("an unresolved program is reported twice")
    offers = _offers_by_id(reductions)
    for item in classifications + zero_rate_facts:
        _require_place(offers, item.offer_id, item.occurrence_index, item.group_index)
    for item in unresolved_programs:
        _require_place(offers, item.offer_id, item.occurrence_index, None)
    free = [(item.offer_id, item.occurrence_index, item.group_index) for item in classifications
            if item.kind is ClassificationKind.FREE]
    if free != [(item.offer_id, item.occurrence_index, item.group_index) for item in free_assessments]:
        raise ValueError("the FREE assessments must be those of the FREE classifications, in the same order")


def _check_facts_at_now(evaluations: tuple, qualifications: object, free_discoveries: object,
                        deal_candidates: object) -> None:
    """V25: the three collections at ``now``, in report order, about offers that have an evaluation."""
    _require_records("qualifications", qualifications, SavingsQualification)
    _require_records("free_discoveries", free_discoveries, FreeDiscovery)
    _require_records("deal_candidates", deal_candidates, DealCandidate)
    _require_increasing("qualifications", [_qualification_key(item) for item in qualifications])
    _require_increasing("free_discoveries", [(item.offer_id, item.occurrence_index, item.group_index)
                                             for item in free_discoveries])
    _require_increasing("deal_candidates", [item.offer_id for item in deal_candidates])
    evaluated = {evaluation.offer_id for evaluation in evaluations}
    named = ([item.candidate.offer_id for item in qualifications] + [item.offer_id for item in free_discoveries]
             + [item.offer_id for item in deal_candidates])
    if any(name not in evaluated for name in named):
        raise ValueError("a fact at now names an offer that has no evaluation")


def semantic_tree(manifest_fingerprint: str, input_fingerprint: str, reductions: tuple, changes: tuple = (), *,
                  classifications: tuple = (), zero_rate_facts: tuple = (), unresolved_programs: tuple = (),
                  free_assessments: tuple = ()) -> Tagged:
    """The definition of the semantic fingerprint as one tagged tree. For tests and small inputs."""
    _check_semantic_arguments(manifest_fingerprint, input_fingerprint, reductions)
    _check_changes(changes, reductions)
    facts = (classifications, zero_rate_facts, unresolved_programs, free_assessments)
    _check_facts(reductions, *facts)
    head = (("s", IDENTITY_SCHEME), ("s", manifest_fingerprint), ("s", input_fingerprint), ("a", tuple(
        ("a", (("s", reduction.provider),
               ("a", tuple(_interpretation_tree(item) for item in reduction.snapshots)),
               ("a", tuple(_offer_tree(offer) for offer in reduction.offers))))
        for reduction in reductions)))
    return ("a", head + tuple(("a", tuple(tag(item) for item in items)) for items in (changes,) + facts))


def semantic_digest(manifest_fingerprint: str, input_fingerprint: str, reductions: tuple, changes: tuple = (), *,
                    classifications: tuple = (), zero_rate_facts: tuple = (), unresolved_programs: tuple = (),
                    free_assessments: tuple = ()) -> str:
    """``digest("mpw-semantic-v1", semantic_tree(...))``, hashed one snapshot, offer or record at a time.

    The framing text below is exactly what ``encode_tagged`` writes for the arrays
    of ``semantic_tree``: ``["a",[`` items joined by commas ``]]``.
    """
    _check_semantic_arguments(manifest_fingerprint, input_fingerprint, reductions)
    _check_changes(changes, reductions)
    facts = (classifications, zero_rate_facts, unresolved_programs, free_assessments)
    _check_facts(reductions, *facts)

    def encoded(tree: Tagged) -> bytes:
        return encode_tagged(tree).encode("utf-8")

    hasher = hashlib.sha256((_SEMANTIC_PREFIX + "\n").encode("utf-8"))
    hasher.update(b'["a",[' + encoded(("s", IDENTITY_SCHEME)) + b"," + encoded(("s", manifest_fingerprint))
                  + b"," + encoded(("s", input_fingerprint)) + b',["a",[')
    for reduction_index, reduction in enumerate(reductions):
        if reduction_index:
            hasher.update(b",")
        hasher.update(b'["a",[' + encoded(("s", reduction.provider)) + b',["a",[')
        for index, item in enumerate(reduction.snapshots):
            if index:
                hasher.update(b",")
            hasher.update(encoded(_interpretation_tree(item)))
        hasher.update(b']],["a",[')
        for index, offer in enumerate(reduction.offers):
            if index:
                hasher.update(b",")
            hasher.update(encoded(_offer_tree(offer)))
        hasher.update(b"]]]]")
    for items in (changes,) + facts:
        hasher.update(b']],["a",[')
        for index, item in enumerate(items):
            if index:
                hasher.update(b",")
            hasher.update(encoded(tag(item)))
    hasher.update(b"]]]]")
    return hasher.hexdigest()


def _freshness_tree(freshness: FreshnessAssessment | None) -> Tagged:
    if freshness is None:
        return ("n",)
    deadline = ("n",) if freshness.deadline is None else _time(freshness.deadline)
    return ("a", (_member(freshness.category), _member(freshness.basis_kind), tag(freshness.basis_time), deadline,
                  _optional_member(freshness.cap_source), _member(freshness.state)))


def _status_tree(status: CurrentStatus) -> Tagged:
    return ("a", (("b", status.current), _optional_member(status.primary_reason),
                  ("a", tuple(_member(reason) for reason in status.all_reasons))))


def evaluation_tree(semantic_fingerprint: str, evaluated_at: datetime, evaluations: tuple, *,
                    qualifications: tuple = (), free_discoveries: tuple = (), deal_candidates: tuple = ()) -> Tagged:
    """The definition of the evaluation fingerprint: the semantic digest, ``now``, each offer's facts at
    ``now`` (T9), then the savings qualifications, FREE discoveries and deal candidates."""
    _require_type("semantic_fingerprint", semantic_fingerprint, str)
    _require_type("evaluations", evaluations, tuple)
    for evaluation in evaluations:
        _require_type("evaluation", evaluation, OfferEvaluation)
    ids = [evaluation.offer_id for evaluation in evaluations]
    if any(later <= earlier for earlier, later in zip(ids, ids[1:])):
        raise ValueError("evaluations must be in strictly increasing offer_id order")
    facts = (qualifications, free_discoveries, deal_candidates)
    _check_facts_at_now(evaluations, *facts)
    head = (("s", semantic_fingerprint), _time(evaluated_at), ("a", tuple(
        ("a", (("s", evaluation.offer_id), _freshness_tree(evaluation.freshness),
               ("a", tuple(_member(state) for state in evaluation.group_states)), _status_tree(evaluation.status)))
        for evaluation in evaluations)))
    return ("a", head + tuple(("a", tuple(tag(item) for item in items)) for items in facts))


def evaluation_digest(semantic_fingerprint: str, evaluated_at: datetime, evaluations: tuple, *,
                      qualifications: tuple = (), free_discoveries: tuple = (), deal_candidates: tuple = ()) -> str:
    """``digest("mpw-evaluation-v1", evaluation_tree(...))``. Small, so not streamed."""
    return digest(_EVALUATION_PREFIX, evaluation_tree(
        semantic_fingerprint, evaluated_at, evaluations, qualifications=qualifications,
        free_discoveries=free_discoveries, deal_candidates=deal_candidates))


# ---------------------------------------------------------------------------
# The report and the pure entry points (§C.15, §D.2, §D.6; T10–T13).

@dataclass(frozen=True)
class InterpretationReport:
    """What interpretation produces from one set of inputs at one ``now`` (§C.15; T11).

    The semantic digest covers the reductions and the facts about the history, which do not depend on
    ``now``: ``changes``, ``classifications``, ``zero_rate_facts``, ``unresolved_programs`` and
    ``free_assessments``. The evaluation digest covers the semantic digest, ``evaluated_at``,
    ``evaluations`` and the facts at ``now``: ``qualifications``, ``free_discoveries`` and
    ``deal_candidates``. §C.15's ``diagnostics`` is not a field (Human Chair, December 1)."""

    identity_scheme: str
    manifest: Manifest
    manifest_digest: str
    input_digest: str
    semantic_digest: str
    evaluation_digest: str
    evaluated_at: datetime
    reductions: tuple
    evaluations: tuple[OfferEvaluation, ...]
    changes: tuple[ObservedPriceChange, ...]
    classifications: tuple[Classification, ...]
    zero_rate_facts: tuple[ZeroRateFact, ...]
    unresolved_programs: tuple[UnresolvedProgramFact, ...]
    free_assessments: tuple[FreeAssessment, ...]
    qualifications: tuple[SavingsQualification, ...]
    free_discoveries: tuple[FreeDiscovery, ...]
    deal_candidates: tuple[DealCandidate, ...]

    def __post_init__(self) -> None:
        from .reduce import Reduction                                        # T15

        _require_type("identity_scheme", self.identity_scheme, str)
        _require_type("manifest", self.manifest, Manifest)
        for name in ("manifest_digest", "input_digest", "semantic_digest", "evaluation_digest"):
            _require_type(name, getattr(self, name), str)
        _require_type("reductions", self.reductions, tuple)
        for reduction in self.reductions:
            _require_type("reduction", reduction, Reduction)
        _require_type("evaluations", self.evaluations, tuple)
        for evaluation in self.evaluations:
            _require_type("evaluation", evaluation, OfferEvaluation)
        if self.identity_scheme != IDENTITY_SCHEME:
            raise ValueError(f"identity_scheme must be {IDENTITY_SCHEME!r}")
        _require_aware("evaluated_at", self.evaluated_at)
        names = [reduction.provider for reduction in self.reductions]
        if any(later <= earlier for earlier, later in zip(names, names[1:])):
            raise ValueError("reductions must be in strictly increasing provider order")
        ids = [evaluation.offer_id for evaluation in self.evaluations]
        if any(later <= earlier for earlier, later in zip(ids, ids[1:])):
            raise ValueError("evaluations must be in strictly increasing offer_id order")
        if ids != [offer.offer_id for offer in self.offers]:
            raise ValueError("there is exactly one evaluation for each offer")
        _check_changes(self.changes, self.reductions)
        _check_facts(self.reductions, self.classifications, self.zero_rate_facts, self.unresolved_programs,
                     self.free_assessments)
        _check_facts_at_now(self.evaluations, self.qualifications, self.free_discoveries, self.deal_candidates)
        offers = _offers_by_id(self.reductions)
        for item in self.qualifications:
            if item.evaluated_at != self.evaluated_at:
                raise ValueError("a savings qualification must be evaluated at the report's time")
            for ref in (item.candidate, item.reference):
                _require_place(offers, ref.offer_id, ref.occurrence_index, ref.group_index)
        assessed = {(item.offer_id, item.occurrence_index, item.group_index) for item in self.free_assessments}
        for item in self.free_discoveries:
            if (item.offer_id, item.occurrence_index, item.group_index) not in assessed:
                raise ValueError("a FREE discovery needs the FREE assessment of its offer, occurrence and group")
        for item in self.deal_candidates:
            if item.occurrence_index != len(offers[item.offer_id].occurrences) - 1:
                raise ValueError("a deal candidate is about its offer's latest occurrence")

    @property
    def offers(self) -> tuple[Offer, ...]:
        """Every offer of every reduction, in offer_id order."""
        return tuple(sorted((offer for reduction in self.reductions for offer in reduction.offers),
                            key=lambda offer: offer.offer_id))


def production_policies() -> dict:
    """The policies that have code, as a new dict on every call (T1)."""
    return {ci_v1.POLICY: ci_v1.interpret_row, ci_v2.POLICY: ci_v2.interpret_row,
            openrouter.POLICY: openrouter.interpret_row}


def production_projections() -> dict:
    """The change projections that have code, by the policy they serve, as a new dict on every call.
    Cheaper Inference v1 changes come only from the legacy projection (AM-12 §1)."""
    return {ci_v1.POLICY: changes_ci_v1.project, openrouter.POLICY: project_observed}


@dataclass(frozen=True)
class PolicyRules:
    """One policy's comparison rules and FREE declarations (AM-3 §1–§3; AM-10 §1)."""

    comparison: ComparisonRules
    free: FreeRules

    def __post_init__(self) -> None:
        from .compare import ComparisonRules                                 # T15

        _require_type("comparison", self.comparison, ComparisonRules)
        _require_type("free", self.free, FreeRules)


def production_rules() -> dict:
    """The rules of every policy that interprets, built from the declarations of its policy version,
    as a new dict on every call (AM-3 §1–§2; AM-6 §1, §4; AM-10 §1)."""
    from .compare import uniform_rules                                       # T15

    def rules(policy, label: str) -> PolicyRules:
        dimensions = tuple(Dimension(kind, None) for kind in policy.PRIMARY_SCOPE)
        scope = BillingScope(label, policy.BILLING_SCOPE_ROOT, policy.BILLING_SCOPE_COMPLETE)
        return PolicyRules(uniform_rules(policy.PRIMARY_SCOPE, policy.APPLICABILITY_REQUIREMENTS,
                                         policy.SUPPORTED_SCENARIOS),
                           FreeRules(dimensions, scope, (), (), ()))

    return {ci_v1.POLICY: rules(ci_v1, ci_v1.PARTIAL_RATE_SCOPE_CODE),
            openrouter.POLICY: rules(openrouter, openrouter.BILLING_SCOPE_LABEL)}


def _check_projections(manifest: Manifest, projections: object) -> dict:
    """C39: a dict from PolicyRefs the manifest declares to callables; ``None`` means none."""
    if projections is None:
        return {}
    _require_type("projections", projections, dict)
    for ref, projection in projections.items():
        _require_type("projection policy", ref, PolicyRef)
        declaration_for(manifest, ref)
        if not callable(projection):
            raise TypeError(f"the projection for {ref!r} must be callable")
    return projections


def _check_rule_code(manifest: Manifest) -> None:
    """V9: every classification rule of the manifest has code, at its version."""
    for rule in manifest.classification_rules:
        if rule != RULE_FREE and rule not in classify.RULES:
            raise RegistryError(f"classification rule {rule.rule_id!r} version {rule.version} has no code")


def _check_rules(manifest: Manifest, rules: object) -> dict:
    """V9: a dict from PolicyRefs the manifest declares to PolicyRules; ``None`` means none. Every entry
    is checked, used or not, and the dict is not changed."""
    if rules is None:
        return {}
    _require_type("rules", rules, dict)
    for ref, held in rules.items():
        _require_type("rules policy", ref, PolicyRef)
        declaration_for(manifest, ref)
        _require_type(f"the rules for {ref!r}", held, PolicyRules)
    return rules


def _occurrence_facts(manifest: Manifest, rules: dict, offers: list) -> tuple:
    """V13–V16: the facts about every occurrence of every offer, which do not depend on ``now``. ``offers``
    holds (offer, reduction) pairs in offer order; an occurrence takes the rules of the policy of its last
    snapshot. Also returns, by offer id, the rules, classifications and FREE assessments of the latest
    occurrence."""
    enabled = tuple(rule for rule in manifest.classification_rules if rule != RULE_FREE)
    free_enabled = RULE_FREE in manifest.classification_rules
    classifications, zero, programs, assessments, latest = [], [], [], [], {}
    for offer, reduction in offers:
        policies = {item.snapshot_id: item.policy for item in reduction.snapshots}
        for index, occurrence in enumerate(offer.occurrences):
            held = rules.get(policies[occurrence.last_snapshot_id])
            free = assess_free(offer, index, held.free) if free_enabled and held is not None else ()
            found = list(classify.classify_occurrence(offer, index, enabled))
            found.extend(free_classification(item) for item in free)
            found.sort(key=_classification_key)
            classifications.extend(found)
            assessments.extend(free)
            if held is not None:
                zero.extend(classify.zero_rate_facts(offer, index, held.comparison.required_dimensions))
            programs.extend(classify.unresolved_program_facts(offer, index))
            latest[offer.offer_id] = (held, tuple(found), free)
    return tuple(classifications), tuple(zero), tuple(programs), tuple(assessments), latest


_GROUP_CHECKS = ((ClassificationKind.BATCH, SavingsQualifier.BATCH_SAVINGS),
                 (ClassificationKind.SERVICE_TIER, SavingsQualifier.SERVICE_TIER_SAVINGS),
                 (ClassificationKind.TIME_WINDOW, SavingsQualifier.TIME_WINDOW_SAVINGS))


def _savings_checks(classifications: tuple, group_count: int) -> list:
    """V18: the (qualifier, candidate group, reference group) checks an occurrence's classifications call
    for, in qualifier order, then by candidate, then by reference."""
    def groups(kind: ClassificationKind) -> list:
        return sorted({item.group_index for item in classifications if item.kind is kind})

    checks = []
    promoted = any(item.kind is ClassificationKind.PROMOTION for item in classifications)
    for group in groups(ClassificationKind.DISCOUNT):
        checks.append((SavingsQualifier.DISCOUNT_SAVINGS, group, group))
        if promoted:
            checks.append((SavingsQualifier.PROMOTION_SAVINGS, group, group))
    for kind, qualifier in _GROUP_CHECKS:
        marked = groups(kind)
        checks.extend((qualifier, group, other) for group in marked for other in range(group_count)
                      if other not in marked)
    return sorted(checks, key=lambda check: (_QUALIFIER_ORDER[check[0]], check[1], check[2]))


def _facts_at_now(offers: list, evaluations: tuple, latest: dict, changes: tuple, now: datetime) -> tuple:
    """V18–V21: each offer's savings qualifications, FREE discoveries and deal candidate, about its latest
    occurrence, with the evaluation the report holds for it."""
    from .compare import GroupSubject, qualify_savings                       # T15

    by_offer: dict[str, list] = {}
    for change in changes:
        by_offer.setdefault(change.offer_id, []).append(change)
    qualifications, discoveries, deals = [], [], []
    for (offer, _), evaluation in zip(offers, evaluations):
        held, classifications, assessments = latest[offer.offer_id]
        index = len(offer.occurrences) - 1
        mine = []
        if offer.presence is Presence.PRESENT and held is not None:
            count = len(offer.occurrences[index].state.price_groups)
            for qualifier, candidate, reference in _savings_checks(classifications, count):
                mine.append(qualify_savings(qualifier, GroupSubject(offer, index, candidate, held.comparison),
                                            GroupSubject(offer, index, reference, held.comparison), now=now))
        qualifications.extend(mine)
        discoveries.extend(free_discovery(offer, item, evaluation) for item in assessments)
        deal = deal_candidate(offer, evaluation, assessments=assessments, qualifications=tuple(mine),
                              changes=tuple(by_offer.get(offer.offer_id, ())))
        if deal is not None:
            deals.append(deal)
    return tuple(qualifications), tuple(discoveries), tuple(deals)


def interpret_with(manifest: Manifest, policies: dict, frames_by_provider: dict, *,
                   now: datetime, projections: dict | None = None, rules: dict | None = None) -> InterpretationReport:
    """The pure core: interpret every provider's history under ``manifest``, ``policies`` and ``rules``,
    derive the facts about every occurrence, and evaluate every offer at ``now`` (T10, T12). Reads no
    storage and no clock."""
    from .reduce import PolicyContractError, reduce_history                  # T15

    _require_type("manifest", manifest, Manifest)
    require_now(now)
    projections = _check_projections(manifest, projections)
    _check_rule_code(manifest)
    rules = _check_rules(manifest, rules)
    input_fingerprint = input_digest(frames_by_provider)            # validates every frame and all evidence
    completions = [frame.snapshot.completed_at for frames in frames_by_provider.values() for frame in frames]
    if completions:
        require_now(now, not_before=max(completions))
    reductions = tuple(reduce_history(manifest, policies, name, frames_by_provider[name])
                       for name in sorted(frames_by_provider))
    owners: dict[str, str] = {}
    for reduction in reductions:
        for offer in reduction.offers:
            if offer.offer_id in owners:
                raise PolicyContractError(f"offer {offer.offer_id} is yielded by providers "
                                          f"{owners[offer.offer_id]!r} and {reduction.provider!r}")
            owners[offer.offer_id] = reduction.provider
    changes = []
    for reduction in reductions:
        bound = {item.policy for item in reduction.snapshots}
        for ref in sorted(projections, key=lambda ref: (ref.policy_id, ref.version)):
            if ref not in bound:
                continue
            made = projections[ref](canonical_frames(reduction.provider, frames_by_provider[reduction.provider]),
                                    reduction)
            if type(made) is not tuple or any(type(item) is not ObservedPriceChange for item in made):
                raise PolicyContractError(f"the projection for {ref!r} must return a tuple of ObservedPriceChange")
            changes.extend(made)
    changes = tuple(sorted(changes, key=_change_key))
    offers = sorted(((offer, reduction) for reduction in reductions for offer in reduction.offers),
                    key=lambda pair: pair[0].offer_id)
    classifications, zero, programs, assessments, latest = _occurrence_facts(manifest, rules, offers)
    evaluations = tuple(evaluate_offer(offer, now) for offer, _ in offers)
    qualifications, discoveries, deals = _facts_at_now(offers, evaluations, latest, changes, now)
    manifest_fingerprint = manifest_digest(manifest)
    semantic_fingerprint = semantic_digest(manifest_fingerprint, input_fingerprint, reductions, changes,
                                           classifications=classifications, zero_rate_facts=zero,
                                           unresolved_programs=programs, free_assessments=assessments)
    evaluation_fingerprint = evaluation_digest(semantic_fingerprint, now, evaluations, qualifications=qualifications,
                                               free_discoveries=discoveries, deal_candidates=deals)
    return InterpretationReport(IDENTITY_SCHEME, manifest, manifest_fingerprint, input_fingerprint,
                                semantic_fingerprint, evaluation_fingerprint, now, reductions, evaluations, changes,
                                classifications, zero, programs, assessments, qualifications, discoveries, deals)


def interpret_frames(frames_by_provider: dict, *, now: datetime) -> InterpretationReport:
    """The production entry point over frames already read: the pinned manifest, the policies that have
    code, their change projections and their rules (§D.2, §D.6). Superseded policy versions are not
    selectable."""
    return interpret_with(POLICY_MANIFEST, production_policies(), frames_by_provider, now=now,
                          projections=production_projections(), rules=production_rules())


# ---------------------------------------------------------------------------
# Reading storage (§D.2; T14).

def read_offers(connection: sqlite3.Connection, *, providers: tuple[str, ...],
                now: datetime, after_read: Callable[[], None] | None = None) -> InterpretationReport:
    """Read every named provider's successful history in one read transaction, then interpret it.

    Providers are deduplicated, keeping first occurrences. This function ends only transactions
    it begins. The caller may supply ``after_read`` to release its own read snapshot once all
    frames have been loaded successfully, before interpretation. Storage errors propagate unchanged.

    The callback runs once after a successful read and before evaluation,
    after any transaction started here has ended, even if interpretation later rejects
    a timestamp earlier than the stored data. A failed read skips the callback.
    """
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("connection must be a sqlite3.Connection")
    _require_type("providers", providers, tuple)
    for name in providers:
        _require_type("provider", name, str)
    require_now(now)
    if after_read is not None and not callable(after_read):
        raise TypeError("after_read must be callable or None")
    owned = False
    if not connection.in_transaction:
        connection.execute("BEGIN")
        owned = True
    try:
        frames = {name: tuple(SnapshotFrame(snapshot, rows)
                              for snapshot, rows in get_successful_history(connection, name))
                  for name in dict.fromkeys(providers)}
        if owned:
            connection.execute("COMMIT")
    except BaseException as error:
        if owned:
            try:
                if connection.in_transaction:
                    connection.rollback()
            except BaseException:
                raise error
        raise
    if after_read is not None:
        after_read()
    return interpret_frames(frames, now=now)
