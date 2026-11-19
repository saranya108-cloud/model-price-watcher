"""Frame-by-frame reduction for Gate 1b (Revision 2 §C.7, §C.14, §D.1, §D.4, §D.5, §D.9; AM-14 §3–§4).

Pure functions over frames the caller has already read. Policy code is handed
in as plain functions keyed by ``PolicyRef`` (R4); nothing here reads storage,
the clock or a registry of code, and no function takes ``now``.
"""

from __future__ import annotations

import dataclasses
from typing import Callable

from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

from .interpret import canonical_frames
from .model import NormalizedObservation, ObservationOutcome, SnapshotInterpretation, SnapshotOutcome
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
        for record in _provenance_records(emitted.state):
            if record.policy != policy:
                raise PolicyContractError(f"provenance in a state built by {policy!r} names {record.policy!r}")
            if not record.evidence:
                raise PolicyContractError(f"provenance in a state built by {policy!r} holds no evidence")
            for item in record.evidence:
                if dataclasses.replace(item, source_contract=None, field_path="$") != ref:
                    raise PolicyContractError(f"provenance in a state built by {policy!r} cites another row")
    return result


def interpret_snapshot(manifest: Manifest, policies: dict[PolicyRef, RowPolicy],
                       frame: SnapshotFrame) -> SnapshotInterpretation:
    """Recognize one snapshot, check it, and run its policy's code on each row (§D.1, AM-14 §3)."""
    _check_manifest_and_policies(manifest, policies)
    frame = _check_frame(frame)
    snapshot, rows = frame.snapshot, frame.observations
    recognition = recognize_source(manifest, provider=snapshot.provider, location=snapshot.source.location,
                                   metadata=snapshot.source.metadata, row_count=len(rows))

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

    policy = recognition.binding.policy
    if policy not in policies:
        raise MissingPolicyError(f"no policy code for {policy!r}")
    code, declaration = policies[policy], declaration_for(manifest, policy)
    observations = tuple(_check_result(code(snapshot, row), declaration, policy, _row_ref(snapshot, row))
                         for row in rows)

    if declaration.posture is PolicyPosture.EVIDENCE_ONLY:
        outcome = SnapshotOutcome.EVIDENCE_ONLY
    elif any(o.outcome is ObservationOutcome.ROW_INCONSISTENT for o in observations):
        outcome = SnapshotOutcome.PARTIALLY_INTERPRETED
    else:
        outcome = SnapshotOutcome.INTERPRETED
    return SnapshotInterpretation(snapshot.id, policy, outcome, None, None, observations)
