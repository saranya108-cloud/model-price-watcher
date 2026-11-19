"""Cheaper Inference v2: evidence only (Revision 2 §G.3; T17).

Every row of a v2 snapshot is retained as evidence and nothing is
interpreted: the numeric scope of its columns is not established. No price
and no other field of the row is read.
"""

from __future__ import annotations

from ..model import NormalizedObservation, ObservationOutcome
from ..values import EvidenceKind, EvidenceRef, PolicyRef

POLICY = PolicyRef("mpw-offers-ci-v2", 1)
REASON = "numeric_scope_semantics_unestablished"


def interpret_row(snapshot, row) -> NormalizedObservation:
    """The row as evidence only; its evidence ref names the snapshot's source contract."""
    ref = EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, row.offering_id, snapshot.provider,
                      snapshot.source.location, snapshot.source.metadata["source_contract"], "$", row.observed_at)
    return NormalizedObservation(ref, POLICY, ObservationOutcome.EVIDENCE_ONLY, REASON, ())
