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
from model_price_watcher.offers.interpret import (
    evaluate_offer, evaluation_digest, evaluation_tree, semantic_digest, semantic_tree,
)
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, ApplicabilityState, BillingUnit, CommercialRole, CurrentStatus, Dimension,
    DimensionKind, EmittedOffer, FreshnessBasisKind, FreshnessCategory, FreshnessState, NormalizedObservation,
    NotCurrentReason, ObservationOutcome, OfferEvaluation, OfferKey, Presence, PriceComponent, PriceGroup,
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


# ---------------------------------------------------------------------------
# An offer at ``now`` (F.3, F.4; AM-15 §5–§6)

def only_offer(*frames):
    (offer,) = reduce(*frames).offers
    return offer


class EvaluationTests(unittest.TestCase):
    def test_present_and_fresh_is_current(self):
        offer = only_offer(snap(1, {"m": "0.10"}), snap(2, {"m": "0.10"}))
        now = T0 + 2 * DAY + HOUR
        result = evaluate_offer(offer, now)
        self.assertEqual(result.freshness, assess_freshness(FreshnessCategory.LIVE_FEED, FreshnessBasisKind.OBSERVED,
                                                           known(T0 + 2 * DAY), now))      # the latest observation
        self.assertEqual((result.offer_id, result.presence, result.group_states, result.status),
                         (offer.offer_id, P.PRESENT, (A.NO_DECLARED_RESTRICTION,), CurrentStatus(True, None, ())))

    def test_tp3_tp6_freshness_runs_from_the_latest_successful_observation(self):
        one = only_offer(snap(1, {"m": "0.10"}))
        two = only_offer(snap(1, {"m": "0.10"}), snap(2, {"m": "0.10"}))
        deadline = T0 + 2 * DAY
        self.assertIs(evaluate_offer(one, deadline - US).freshness.state, FreshnessState.FRESH)
        stale = evaluate_offer(one, deadline)
        self.assertEqual((stale.freshness.state, stale.freshness.deadline), (FreshnessState.STALE, deadline))
        self.assertEqual(stale.status, CurrentStatus(False, R.STALE, (R.STALE,)))          # TP-4
        self.assertEqual(stale.group_states, (A.NO_DECLARED_RESTRICTION,))
        self.assertEqual(evaluate_offer(one, deadline + 30 * DAY).freshness.deadline, deadline)   # TP-6
        self.assertEqual(evaluate_offer(two, deadline).freshness.deadline, deadline + DAY)
        self.assertTrue(evaluate_offer(two, deadline).status.current)

    def test_group_applicability_is_per_group(self):                             # TP-9, TP-10
        offer = only_offer(snap(1, {"m": {"ends": [end(2), None, end(1)]}}))
        groups = offer.last_known_occurrence.state.price_groups
        ends = [g.applicability.time_restriction.end for g in groups]
        at = T0 + DAY + HOUR
        result = evaluate_offer(offer, at)
        expected = tuple(A.NO_DECLARED_RESTRICTION if e is None else
                         (A.EXPIRED if at >= e.value else A.APPLICABLE) for e in ends)
        self.assertEqual(result.group_states, expected)
        self.assertEqual(sorted(s.name for s in result.group_states),
                         ["APPLICABLE", "EXPIRED", "NO_DECLARED_RESTRICTION"])
        self.assertTrue(result.status.current)
        expired = only_offer(snap(1, {"m": {"ends": [end(1), end(2)]}}))
        late = evaluate_offer(expired, T0 + 3 * DAY)
        self.assertEqual(late.group_states, (A.EXPIRED, A.EXPIRED))
        self.assertEqual(late.status, CurrentStatus(False, R.STALE, (R.STALE, R.EXPIRED)))   # both facts kept

    def test_an_offer_that_is_not_present_has_only_its_presence(self):
        cases = [(snap(2), P.ABSENT_FROM_LATEST), (snap(2, extra={"note": "x"}), P.LATEST_SNAPSHOT_UNSUPPORTED),
                 (snap(2, count=4), P.LATEST_SNAPSHOT_INCONSISTENT),
                 (snap(2, {"m": {"defect": True}}), P.LATEST_ROW_INCONSISTENT),
                 (snap(2, {"m": "0.10"}, contract="fictional-v2"), P.LATEST_EVIDENCE_ONLY)]
        for latest, presence in cases:
            offer = only_offer(snap(1, {"m": "0.10"}), latest)
            result = evaluate_offer(offer, T0 + 2 * DAY)
            reason = NotCurrentReason[presence.name]
            self.assertEqual((result.presence, result.freshness, result.group_states, result.status),
                             (presence, None, (), CurrentStatus(False, reason, (reason,))))   # HI-3, HI-4: no fallback

    def test_caller_errors(self):
        offer = only_offer(snap(1, {"m": "0.10"}))
        absent = only_offer(snap(1, {"m": "0.10"}), snap(2))
        for item in (offer, absent):
            with self.assertRaises(ValueError): evaluate_offer(item, datetime(2026, 11, 3))
        with self.assertRaises(TypeError): evaluate_offer(offer.offer_id, T0 + DAY)

    def test_offer_evaluation_rules(self):
        present = evaluate_offer(only_offer(snap(1, {"m": "0.10"})), T0 + DAY)
        absent = evaluate_offer(only_offer(snap(1, {"m": "0.10"}), snap(2)), T0 + 2 * DAY)
        stale = CurrentStatus(False, R.STALE, (R.STALE,))
        for good, changes in [(present, dict(freshness=None)), (present, dict(group_states=())),
                              (present, dict(status=stale)), (present, dict(presence=P.ABSENT_FROM_LATEST)),
                              (absent, dict(freshness=present.freshness)),
                              (absent, dict(group_states=(A.APPLICABLE,))),
                              (absent, dict(status=CurrentStatus(True, None, ()))),
                              (absent, dict(presence=P.LATEST_ROW_INCONSISTENT))]:
            with self.subTest(changes=repr(changes)[:70]), self.assertRaises(ValueError):
                dataclasses.replace(good, **changes)
        for changes in [dict(offer_id=5), dict(presence="PRESENT"), dict(freshness=FreshnessState.FRESH),
                        dict(group_states=[A.NO_DECLARED_RESTRICTION]), dict(status=True)]:
            with self.subTest(changes=repr(changes)[:70]), self.assertRaises(TypeError):
                dataclasses.replace(present, **changes)


# ---------------------------------------------------------------------------
# semantic_digest and evaluation_digest (AM-8 §4–§5)

M_FP, I_FP = "m" * 64, "i" * 64


def rich():
    """Two providers: a changing offer, a defective row, an evidence-only snapshot and an unsupported one."""
    first = reduce(snap(1, {"a": "0.10", "b": {"price": "0.20", "name": "B"}}),
                   snap(2, {"a": "0.30", "b": {"defect": True}}),
                   snap(3, {"a": "0.30"}, contract="fictional-v2"), snap(4, extra={"note": "x"}))
    second = reduce(snap(7, {"z": {"ends": [end(9)]}}, provider="other"), provider="other")
    return (first, second)


TINY_TEXT = (
    '["a",[["s","mpw-offer-identity-v1"],["s","' + M_FP + '"],["s","' + I_FP + '"],'
    '["a",[["a",[["s","fictional"],["a",[["a",[["d","1e0"],["a",[["s","mpw-offers-fictional"],["d","1e0"]]],'
    '["e","PARTIALLY_INTERPRETED"],["n"],["a",[["a",[["a",[["e","FEED_OBSERVATION"],["d","1e0"],["s","a"],'
    '["s","fictional"],["s","https://fictional.example/models"],["s","fictional-v1"],["s","$"],'
    '["t","2026-11-02T12:00:00.000000Z"]]],["s","fictional_column_mismatch"]]]]]]]]],["a",[]]]]]]]]')
TINY_DIGEST = "62315aaddf268144db2639f7c000650b690571ccf1f4616457051cbcc119ac09"
RICH_DIGEST = "555708253e969a0c750336aa3b75010bde572f240f3c2a8b04e9d5c41aa8c744"
RICH_EVALUATION_DIGEST = "6a80a9d212a094ab9564f95d61696dae21468c26f2c50f39ae4518f282309eae"
EMPTY_EVALUATION_TEXT = '["a",[["s","' + "s" * 64 + '"],["t","2026-11-01T12:00:00.000000Z"],["a",[]]]]'


class SemanticDigestTests(unittest.TestCase):
    def test_golden_text_of_one_snapshot_without_offers(self):
        tiny = (reduce(snap(1, {"a": {"defect": True}})),)
        self.assertEqual(encode_tagged(semantic_tree(M_FP, I_FP, tiny)), TINY_TEXT)
        self.assertEqual(semantic_digest(M_FP, I_FP, tiny), TINY_DIGEST)

    def test_golden_digest(self):
        self.assertEqual(semantic_digest(M_FP, I_FP, rich()), RICH_DIGEST)

    def test_no_providers_and_empty_history(self):
        head = '["a",[["s","mpw-offer-identity-v1"],["s","' + M_FP + '"],["s","' + I_FP + '"],'
        self.assertEqual(encode_tagged(semantic_tree(M_FP, I_FP, ())), head + '["a",[]]]]')
        self.assertEqual(encode_tagged(semantic_tree(M_FP, I_FP, (reduce(),))),
                         head + '["a",[["a",[["s","fictional"],["a",[]],["a",[]]]]]]]]')
        self.assertNotEqual(semantic_digest(M_FP, I_FP, ()), semantic_digest(M_FP, I_FP, (reduce(),)))

    def test_streamed_digest_equals_the_tree_definition(self):
        for reductions in (rich(), (), (reduce(),), (reduce(), reduce(provider="other")), rich()[:1], rich()[1:]):
            self.assertEqual(semantic_digest(M_FP, I_FP, reductions),
                             digest("mpw-semantic-v1", semantic_tree(M_FP, I_FP, reductions)))

    def test_digest_does_not_build_the_whole_tree(self):
        with mock.patch.object(interpret, "semantic_tree", side_effect=AssertionError("whole tree built")):
            self.assertEqual(interpret.semantic_digest(M_FP, I_FP, rich()), RICH_DIGEST)

    def test_every_time_independent_fact_is_covered(self):
        base = [snap(1, {"a": "0.10", "b": "0.20"}), snap(2, {"a": "0.30", "b": {"price": "0.20", "name": "B"}})]
        variants = {
            "base": base,
            "price": [base[0], snap(2, {"a": "0.31", "b": "0.20"})],
            "display name": [base[0], snap(2, {"a": "0.30", "b": {"price": "0.20", "name": "C"}})],
            "unchanged, so one occurrence": [base[0], snap(2, {"a": "0.10", "b": "0.20"})],
            "observed later": [base[0], snap(2, {"a": "0.30", "b": "0.20"}, at=T0 + 2 * DAY + HOUR)],
            "defective row": [base[0], snap(2, {"a": "0.30", "b": {"defect": True, "name": "B"}})],
            "row absent": [base[0], snap(2, {"a": "0.30"})],
            "unsupported": [base[0], snap(2, {"a": "0.30", "b": "0.20"}, extra={"note": "x"})],
            "inconsistent": [base[0], snap(2, {"a": "0.30", "b": "0.20"}, count=5)],
            "evidence only": [base[0], snap(2, {"a": "0.30", "b": "0.20"}, contract="fictional-v2")],
            "empty snapshot appended": base + [snap(3)],
            "time restriction": [base[0], snap(2, {"a": {"price": "0.30", "ends": [end(9)]}, "b": "0.20"})],
        }
        digests = {name: semantic_digest(M_FP, I_FP, (reduce(*frames),)) for name, frames in variants.items()}
        self.assertEqual(len(set(digests.values())), len(variants), digests)
        one = (reduce(*base),)
        others = {semantic_digest("x" * 64, I_FP, one), semantic_digest(M_FP, "x" * 64, one),
                  semantic_digest(M_FP, I_FP, one + (reduce(provider="other"),)),
                  semantic_digest(M_FP, I_FP, (reduce(*[dataclasses.replace(f, snapshot=dataclasses.replace(
                      f.snapshot, provider="other")) for f in base], provider="other"),))}
        self.assertEqual(len(others | {digests["base"]}), 5)

    def test_reason_of_a_snapshot_and_of_a_row_are_covered(self):
        mismatch = (reduce(snap(1, {"a": "0.10"}, count=5)),)
        invalid = (reduce(snap(1, {"a": "0.10"}, count=True)),)
        self.assertNotEqual(semantic_digest(M_FP, I_FP, mismatch), semantic_digest(M_FP, I_FP, invalid))

        def renamed(snapshot, row):
            result = fictional(snapshot, row)
            return dataclasses.replace(result, reason="another_reason") if result.reason else result
        frames = (snap(1, {"a": {"defect": True}}),)
        other = (reduce_history(MANIFEST, {REF: renamed, EVIDENCE_REF: evidence_only}, "fictional", frames),)
        self.assertNotEqual(semantic_digest(M_FP, I_FP, (reduce(*frames),)), semantic_digest(M_FP, I_FP, other))

    def test_caller_errors(self):
        first, second = rich()
        for function in (semantic_digest, semantic_tree):
            with self.assertRaises(ValueError): function(M_FP, I_FP, (second, first))       # provider order
            with self.assertRaises(ValueError): function(M_FP, I_FP, (first, first))
            with self.assertRaises(TypeError): function(M_FP, I_FP, [first])
            with self.assertRaises(TypeError): function(M_FP, I_FP, (first.offers,))
            with self.assertRaises(TypeError): function(None, I_FP, (first,))
            with self.assertRaises(TypeError): function(M_FP, 5, (first,))


class EvaluationDigestTests(unittest.TestCase):
    def evaluations(self, now):
        offers = sorted((o for r in rich() for o in r.offers), key=lambda o: o.offer_id)
        return tuple(evaluate_offer(offer, now) for offer in offers)

    def test_golden(self):
        self.assertEqual(encode_tagged(evaluation_tree("s" * 64, T0, ())), EMPTY_EVALUATION_TEXT)
        self.assertEqual(evaluation_digest("s" * 64, T0 + 8 * DAY, self.evaluations(T0 + 8 * DAY)),
                         RICH_EVALUATION_DIGEST)
        self.assertEqual(evaluation_digest("s" * 64, T0, ()),
                         digest("mpw-evaluation-v1", evaluation_tree("s" * 64, T0, ())))

    def test_every_now_dependent_fact_is_covered(self):
        times = [T0 + 7 * DAY, T0 + 8 * DAY - US, T0 + 8 * DAY, T0 + 9 * DAY - US, T0 + 9 * DAY]
        self.assertEqual(len({evaluation_digest("s" * 64, T0, self.evaluations(now)) for now in times}), 3)
        self.assertEqual(len({evaluation_digest("s" * 64, now, self.evaluations(times[0])) for now in times}), 5)
        self.assertNotEqual(evaluation_digest("s" * 64, T0, ()), evaluation_digest("t" * 64, T0, ()))
        self.assertEqual(evaluation_digest("s" * 64, T0, ()),
                         evaluation_digest("s" * 64, T0.astimezone(timezone(timedelta(hours=-8))), ()))

    def test_caller_errors(self):
        items = self.evaluations(T0 + 8 * DAY)
        self.assertGreater(len(items), 1)
        for function in (evaluation_digest, evaluation_tree):
            with self.assertRaises(ValueError): function("s" * 64, T0, tuple(reversed(items)))
            with self.assertRaises(ValueError): function("s" * 64, T0, (items[0], items[0]))
            with self.assertRaises(ValueError): function("s" * 64, datetime(2026, 11, 1), items)
            with self.assertRaises(TypeError): function("s" * 64, T0, list(items))
            with self.assertRaises(TypeError): function(None, T0, items)
