"""Gate 1b U3d: CI v2 policy, facts at ``now``, result digests, the report and the entry points
(C.15, D.2, D.6, D.7, F.3, F.4, G.3; AM-8 §4–§5, AM-15 §5–§6)."""

import copy
import dataclasses
import json
import os
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, storage
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers import interpret
from model_price_watcher.offers.canonical import digest, encode_tagged
from model_price_watcher.offers.identity import build_offer_state, offer_id
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, ApplicabilityState, BillingUnit, CommercialRole, CurrentStatus, Dimension,
    DimensionKind, EmittedOffer, FreshnessBasisKind, FreshnessCategory, FreshnessState, NormalizedObservation,
    NotCurrentReason, ObservationOutcome, OfferKey, Presence, PriceComponent, PriceGroup,
    SnapshotOutcome, TimeRestriction,
)
from model_price_watcher.offers.policies import ci_v2
from model_price_watcher.offers.reduce import MissingPolicyError, PolicyContractError, Reduction, reduce_history
from model_price_watcher.offers.registry import (
    POLICY_MANIFEST, Manifest, PolicyDeclaration, PolicyPosture, SourceBinding, VariableField, VariableRule,
    declaration_for, manifest_digest,
)
from model_price_watcher.offers.temporal import assess_freshness
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, missing,
)
from model_price_watcher.providers import openrouter
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DAY, HOUR, US = timedelta(days=1), timedelta(hours=1), timedelta(microseconds=1)
URL = "https://fictional.example/models"
OO, SO, P, A, R = ObservationOutcome, SnapshotOutcome, Presence, ApplicabilityState, NotCurrentReason
REF = PolicyRef("mpw-offers-fictional", 1)
EVIDENCE_REF = PolicyRef("mpw-offers-fictional-evidence", 1)
COUNT = (VariableField("total_count", VariableRule.ROW_COUNT),)
V1, V2 = (("contract", "fictional-v1"),), (("contract", "fictional-v2"),)
MANIFEST = Manifest(
    (SourceBinding("fictional.api.v1", "fictional", URL, V1, COUNT, REF),
     SourceBinding("fictional.api.v2", "fictional", URL, V2, COUNT, EVIDENCE_REF),
     SourceBinding("other.api.v1", "other", URL, V1, COUNT, REF)),
    (PolicyDeclaration(REF, PolicyPosture.INTERPRETING, (), ()),
     PolicyDeclaration(EVIDENCE_REF, PolicyPosture.EVIDENCE_ONLY, (), ())), ())


def row_ref(snapshot, row, contract="fictional-v1", path="$"):
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, row.offering_id, snapshot.provider,
                       snapshot.source.location, contract, path, row.observed_at)


def fictional(snapshot, row):
    """A fictional interpreting policy. The seller is the provider unless the raw row names one. ``ends``
    lists one price group per entry: null for no restriction, or the end instant as ISO text."""
    record, ref = row.source_record, row_ref(snapshot, row)
    if record.get("defect"):
        return NormalizedObservation(ref, REF, OO.ROW_INCONSISTENT, "fictional_column_mismatch", ())
    provenance = ProvenanceRecord((dataclasses.replace(ref, field_path="input_per_million"),),
                                  Origin(OriginKind.SOURCE_DECLARED, None), REF, None, "fictional.list", ())
    component = PriceComponent(Dimension(DimensionKind.INPUT_TOKENS, None), CommercialRole.LIST,
                               known(row.input_per_million), known("USD"), known(BillingUnit("token", 1000000)),
                               provenance)
    groups = []
    for index, end in enumerate(record.get("ends", [None])):
        restriction = (TimeRestriction.none() if end is None else
                       TimeRestriction.bounded(missing(), known(datetime.fromisoformat(end)), missing()))
        groups.append(PriceGroup(dataclasses.replace(Applicability.unrepresented(), pricing_variant=known(str(index)),
                                                     time_restriction=restriction), (component,)))
    key = OfferKey(IDENTITY_SCHEME, record.get("seller", snapshot.provider), "fictional.api", row.offering_id, None)
    name = known(record["name"]) if "name" in record else missing()
    return NormalizedObservation(ref, REF, OO.INTERPRETED, None, (
        EmittedOffer(key, build_offer_state(offer_id(key), price_groups=tuple(groups)), name),))


def evidence_only(snapshot, row):
    return NormalizedObservation(row_ref(snapshot, row, "fictional-v2"), EVIDENCE_REF, OO.EVIDENCE_ONLY,
                                 "fictional_semantics_unestablished", ())


POLICIES = {REF: fictional, EVIDENCE_REF: evidence_only}


def snap(n, rows=(), *, provider="fictional", contract="fictional-v1", count=None, extra=None, at=None):
    """Snapshot ``n``, completed ``n`` days after T0. ``rows`` maps offering_id to a price or to a dict
    with ``price`` and raw-row fields."""
    at = T0 + n * DAY if at is None else at
    made = []
    for offering_id, spec in dict(rows).items():
        spec = dict(spec) if isinstance(spec, dict) else {"price": spec}
        made.append(ObservationRecord(n, offering_id, at, Decimal(spec.pop("price", "0.10")), None, {},
                                      dict({"id": offering_id}, **spec), None))
    metadata = dict({"contract": contract, "total_count": Decimal(len(made)) if count is None else count},
                    **(extra or {}))
    return SnapshotFrame(SnapshotRecord(n, provider, at - timedelta(seconds=5), at, SourceMetadata(URL, metadata)),
                         tuple(made))


def reduce(*frames, provider="fictional"):
    return reduce_history(MANIFEST, POLICIES, provider, tuple(frames))


def report(frames_by_provider, now=None):
    if now is None:
        now = max((f.snapshot.completed_at for fs in frames_by_provider.values() for f in fs), default=T0)
    return interpret_with(MANIFEST, POLICIES, frames_by_provider, now=now)


def end(days):
    return (T0 + days * DAY).isoformat()


# ---------------------------------------------------------------------------
# The CI v2 policy (G.3) and the price-group rule (T4)

CI_SOURCE = SourceMetadata(legacy.SOURCE_URL, dict(legacy.SOURCE_METADATA))


def ci_frame(n, *offering_ids, source=CI_SOURCE):
    at = T0 + n * DAY
    rows = tuple(ObservationRecord(n, name, at, None, None, {"reason": "x"}, {"id": name, "input_per_million": "1"},
                                   None) for name in offering_ids)
    return SnapshotFrame(SnapshotRecord(n, legacy.STREAM_ID, at, at, source), rows)


class CiV2PolicyTests(unittest.TestCase):
    def test_every_row_is_evidence_only(self):
        frame = ci_frame(1, "vendor/model")
        result = ci_v2.interpret_row(frame.snapshot, frame.observations[0])
        self.assertEqual(result, NormalizedObservation(
            EvidenceRef(EvidenceKind.FEED_OBSERVATION, 1, "vendor/model", "cheaper_inference.public.standard",
                        "https://api.cheaperinference.com/public/models", "cheaper-inference-public-models-v2",
                        "$", T0 + DAY),
            PolicyRef("mpw-offers-ci-v2", 1), OO.EVIDENCE_ONLY, "numeric_scope_semantics_unestablished", ()))

    def test_policy_ref_is_the_manifests(self):
        (binding,) = [b for b in POLICY_MANIFEST.bindings if b.binding_id == "ci.public.v2"]
        self.assertEqual(ci_v2.POLICY, binding.policy)
        self.assertIs(declaration_for(POLICY_MANIFEST, ci_v2.POLICY).posture, PolicyPosture.EVIDENCE_ONLY)
        self.assertEqual(ci_v2.REASON, "numeric_scope_semantics_unestablished")

    def test_through_the_reducer(self):                                          # PR-6 without storage; FD-20 basis
        code = {ci_v2.POLICY: ci_v2.interpret_row}
        result = reduce_history(POLICY_MANIFEST, code, legacy.STREAM_ID,
                                (ci_frame(1, "a", "b"), ci_frame(2), ci_frame(3, "b")))
        self.assertEqual([s.outcome for s in result.snapshots], [SO.EVIDENCE_ONLY] * 3)
        self.assertEqual([[(o.outcome, o.reason, o.emitted) for o in s.observations] for s in result.snapshots],
                         [[(OO.EVIDENCE_ONLY, ci_v2.REASON, ())] * 2, [], [(OO.EVIDENCE_ONLY, ci_v2.REASON, ())]])
        self.assertEqual(result.offers, ())
        v1 = ci_frame(4, "a", source=SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA)))
        with self.assertRaises(MissingPolicyError):                             # CI v1 code arrives in U5
            reduce_history(POLICY_MANIFEST, code, legacy.STREAM_ID, (v1,))


class PriceGroupRuleTests(unittest.TestCase):
    def test_emitted_state_needs_a_price_group(self):                            # T4
        self.assertEqual(len(reduce(snap(1, {"m": {"ends": [None]}})).offers), 1)
        with self.assertRaises(PolicyContractError): reduce(snap(1, {"m": {"ends": []}}))
