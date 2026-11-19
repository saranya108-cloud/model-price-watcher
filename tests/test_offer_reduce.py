"""Gate 1b U3c: frame-by-frame reduction (C.7, C.14, D.4, D.5, D.9; AM-14 §3–§4)."""

import copy
import dataclasses
import random
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext

from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedQuoteBasis, AdvertisedTokenQuote, SourceMetadata
from model_price_watcher.offers.canonical import encode_tagged, tag
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, CloseReason, CommercialRole, Dimension, DimensionKind,
    DiscriminatorKind, EmittedOffer, ModelRef, NormalizedObservation, ObservationOutcome, Offer, OfferKey, Presence,
    PriceComponent, PriceGroup, ProductDiscriminator, SnapshotInconsistencyReason, SnapshotInterpretation,
    SnapshotOutcome, StateOccurrence, UnsupportedSourceReason,
)
from model_price_watcher.offers.reduce import MissingPolicyError, PolicyContractError, interpret_snapshot
from model_price_watcher.offers.registry import (
    DiscriminatorEmission, DiscriminatorEmissionError, Manifest, PolicyDeclaration, PolicyPosture, RegistryError,
    SourceBinding, VariableField, VariableRule, emit_discriminator,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, missing, null,
)
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)
URL = "https://fictional.example/models"
K, OO, SO, C, P = DiscriminatorKind, ObservationOutcome, SnapshotOutcome, CloseReason, Presence
REF = PolicyRef("mpw-offers-fictional", 1)
EVIDENCE_REF = PolicyRef("mpw-offers-fictional-evidence", 1)
TIER = DiscriminatorEmission(K.SERVICE_TIER_PRODUCT, "$.tiers", "fictional-docs#tiers",
                             (("flex", "flex"), ("priority", "priority")))
F_POLICY = PolicyDeclaration(REF, PolicyPosture.INTERPRETING, (K.SERVICE_TIER_PRODUCT,), (TIER,))
COUNT = (VariableField("total_count", VariableRule.ROW_COUNT),)
MANIFEST = Manifest(
    (SourceBinding("fictional.api.v1", "fictional", URL, (("contract", "fictional-v1"),), COUNT, REF),
     SourceBinding("fictional.api.v2", "fictional", URL, (("contract", "fictional-v2"),), COUNT, EVIDENCE_REF)),
    (F_POLICY, PolicyDeclaration(EVIDENCE_REF, PolicyPosture.EVIDENCE_ONLY, (), ())), ())


def row_ref(snapshot, row, contract="fictional-v1", path="$"):
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, row.offering_id, snapshot.provider,
                       snapshot.source.location, contract, path, row.observed_at)


class Fictional:
    """A fictional interpreting policy. The price is the stored input column; ``tiers`` in the raw
    row makes an offer family; ``defect``, ``no_quote`` and ``boom`` select the other outcomes."""

    ref = REF

    def __init__(self):
        self.calls = []

    def discriminator(self, tier):
        return emit_discriminator(F_POLICY, K.SERVICE_TIER_PRODUCT, tier)

    def provenance(self, snapshot, row):
        return ProvenanceRecord((row_ref(snapshot, row, path="input_per_million"),),
                                Origin(OriginKind.SOURCE_DECLARED, None), self.ref, None, "fictional.list", ())

    def __call__(self, snapshot, row):
        self.calls.append((snapshot.id, row.offering_id))
        record, ref = row.source_record, row_ref(snapshot, row)
        if record.get("boom"):
            raise LookupError("policy bug")
        if record.get("defect"):
            return NormalizedObservation(ref, self.ref, OO.ROW_INCONSISTENT, "fictional_column_mismatch", ())
        if record.get("no_quote"):
            return NormalizedObservation(ref, self.ref, OO.EVIDENCE_ONLY, "fictional_no_quote", ())
        price = row.input_per_million
        component = PriceComponent(Dimension(DimensionKind.INPUT_TOKENS, None), CommercialRole.LIST,
                                   null() if price is None else known(price), known("USD"),
                                   known(BillingUnit("token", 1000000)), self.provenance(snapshot, row))
        group = PriceGroup(Applicability.unrepresented(), (component,))
        fields = tuple(uninterpreted_field("$.conditions." + name, value) for name, value in row.conditions.items())
        name = known(record["name"]) if "name" in record else missing()
        emitted = []
        for tier in record.get("tiers", [None]):
            key = OfferKey(IDENTITY_SCHEME, "fictional", "fictional.api", row.offering_id,
                           None if tier is None else self.discriminator(tier))
            emitted.append(EmittedOffer(key, build_offer_state(offer_id(key), price_groups=(group,),
                                                               uninterpreted=fields), name))
        return NormalizedObservation(ref, self.ref, OO.PARTIAL if price is None else OO.INTERPRETED, None,
                                     tuple(emitted))


class Direct(Fictional):
    """Builds its discriminator without going through the emission contract."""

    kind = K.SERVICE_TIER_PRODUCT

    def discriminator(self, tier):
        return ProductDiscriminator(self.kind, tier)


def evidence_only(snapshot, row):
    return NormalizedObservation(row_ref(snapshot, row, "fictional-v2"), EVIDENCE_REF, OO.EVIDENCE_ONLY,
                                 "fictional_semantics_unestablished", ())


def snap(n, rows=(), *, at=None, started=None, contract="fictional-v1", count=None, provider="fictional",
         location=URL, extra=None):
    """Snapshot ``n``, completed ``n`` days after T0. ``rows`` maps offering_id to a price, or to a
    dict with ``price``, ``conditions``, ``observed_at``, ``quote`` and any raw-row fields."""
    at = T0 + n * DAY if at is None else at
    made = []
    for offering_id, spec in dict(rows).items():
        spec = dict(spec) if isinstance(spec, dict) else {"price": spec}
        price, quote = spec.pop("price", "0.10"), spec.pop("quote", None)
        observed, conditions = spec.pop("observed_at", at), spec.pop("conditions", {})
        made.append(ObservationRecord(n, offering_id, observed, None if price is None else Decimal(price), None,
                                      conditions, dict({"id": offering_id}, **spec), quote))
    metadata = dict({"contract": contract, "total_count": Decimal(len(made)) if count is None else count},
                    **(extra or {}))
    started = at - timedelta(seconds=5) if started is None else started
    return SnapshotFrame(SnapshotRecord(n, provider, started, at, SourceMetadata(location, metadata)), tuple(made))


def run(*frames, policy=None, policies=None):
    if policies is None:
        policies = {REF: Fictional() if policy is None else policy, EVIDENCE_REF: evidence_only}
    return reduce_history(MANIFEST, policies, "fictional", tuple(frames))


def by_catalog_id(reduction):
    """Offers by catalog id, with '#' and the discriminator value added for a family member."""
    def name(offer):
        d = offer.offer_key.product_discriminator
        return offer.offer_key.exact_provider_catalog_id + ("" if d is None else "#" + d.value)
    return {name(offer): offer for offer in reduction.offers}


def shape(offer):
    return [(o.occurrence_index, o.presence_episode, o.close_reason.name, o.first_snapshot_id, o.last_snapshot_id)
            for o in offer.occurrences]


def rows_of(snapshots):
    return [(s.snapshot_id, s.outcome.name, [(o.evidence.offering_id, o.outcome.name, o.reason, o.evidence.observed_at,
                                               [e.state.content_digest for e in o.emitted]) for o in s.observations])
            for s in snapshots]


# ---------------------------------------------------------------------------
# Records (C.7, C.14)

def emitted_for(offering_id="m", price="0.10", n=1):
    frame = snap(n, {offering_id: price})
    observation = Fictional()(frame.snapshot, frame.observations[0])
    return observation.emitted[0], observation.evidence


def occurrence(index=0, episode=0, reason=C.OPEN, snapshots=(1,), price="0.10", offering_id="m"):
    pairs = [emitted_for(offering_id, price, n) for n in snapshots]
    state, refs = pairs[0][0].state, tuple(ref for _, ref in pairs)
    return StateOccurrence(state.offer_id, index, state, state.content_digest, refs[0].snapshot_id,
                           refs[0].observed_at, refs[-1].snapshot_id, refs[-1].observed_at, episode, reason, refs)


class RecordTests(unittest.TestCase):
    def test_emitted_offer_binds_state_to_key(self):
        emitted, _ = emitted_for()
        other = OfferKey(IDENTITY_SCHEME, "fictional", "fictional.api", "other", None)
        with self.assertRaises(ValueError): EmittedOffer(other, emitted.state, missing())
        with self.assertRaises(TypeError): EmittedOffer(emitted.key, emitted.state, "name")
        with self.assertRaises(TypeError): EmittedOffer(emitted.key, emitted.state.content_digest, missing())

    def test_normalized_observation_rules(self):
        emitted, ref = emitted_for()
        elsewhere, _ = emitted_for("other")
        NormalizedObservation(ref, REF, OO.INTERPRETED, None, (emitted,))
        NormalizedObservation(ref, REF, OO.PARTIAL, None, (emitted,))
        NormalizedObservation(ref, REF, OO.EVIDENCE_ONLY, "why", ())
        NormalizedObservation(ref, REF, OO.ROW_INCONSISTENT, "why", ())
        NormalizedObservation(ref, None, OO.SUPPRESSED_BY_SNAPSHOT, "KEY_SET_MISMATCH", ())
        for args in [(ref, REF, OO.INTERPRETED, None, ()), (ref, REF, OO.PARTIAL, None, ()),
                     (ref, REF, OO.INTERPRETED, "why", (emitted,)), (ref, REF, OO.INTERPRETED, None, (emitted, emitted)),
                     (ref, REF, OO.INTERPRETED, None, (elsewhere,)),              # another row's catalog id
                     (ref, None, OO.INTERPRETED, None, (emitted,)), (ref, None, OO.EVIDENCE_ONLY, "why", ()),
                     (ref, REF, OO.EVIDENCE_ONLY, " ", ()), (ref, REF, OO.ROW_INCONSISTENT, "why", (emitted,)),
                     (dataclasses.replace(ref, field_path="$.pricing"), REF, OO.EVIDENCE_ONLY, "why", ())]:
            with self.subTest(args=repr(args)[:90]), self.assertRaises(ValueError): NormalizedObservation(*args)
        for args in [("ref", REF, OO.EVIDENCE_ONLY, "why", ()), (ref, "policy", OO.EVIDENCE_ONLY, "why", ()),
                     (ref, REF, "EVIDENCE_ONLY", "why", ()), (ref, REF, OO.INTERPRETED, None, [emitted]),
                     (ref, REF, OO.EVIDENCE_ONLY, 5, ()), (ref, REF, OO.EVIDENCE_ONLY, None, ()),
                     (ref, REF, OO.SUPPRESSED_BY_SNAPSHOT, None, ())]:
            with self.subTest(args=repr(args)[:90]), self.assertRaises(TypeError): NormalizedObservation(*args)

    def test_snapshot_interpretation_rules(self):
        U, S = UnsupportedSourceReason, SnapshotInconsistencyReason
        frame = snap(1, {"a": "1", "b": "2"})
        (a, b), policy = frame.observations, Fictional()
        good = tuple(policy(frame.snapshot, row) for row in (a, b))
        bad = NormalizedObservation(good[0].evidence, REF, OO.ROW_INCONSISTENT, "why", ())
        only = NormalizedObservation(good[0].evidence, REF, OO.EVIDENCE_ONLY, "why", ())
        gone = tuple(NormalizedObservation(o.evidence, None, OO.SUPPRESSED_BY_SNAPSHOT, "KEY_SET_MISMATCH", ())
                     for o in good)
        held = tuple(NormalizedObservation(o.evidence, REF, OO.SUPPRESSED_BY_SNAPSHOT, "TOTAL_COUNT_MISMATCH", ())
                     for o in good)
        SnapshotInterpretation(1, REF, SO.INTERPRETED, None, None, good)
        SnapshotInterpretation(1, REF, SO.INTERPRETED, None, None, ())
        SnapshotInterpretation(1, REF, SO.INTERPRETED, None, None, (only, good[1]))
        SnapshotInterpretation(1, REF, SO.EVIDENCE_ONLY, None, None, (only,))
        SnapshotInterpretation(1, None, SO.UNSUPPORTED_SOURCE, U.KEY_SET_MISMATCH, None, gone)
        SnapshotInterpretation(1, REF, SO.SNAPSHOT_INCONSISTENT, None, S.TOTAL_COUNT_MISMATCH, held)
        partial = SnapshotInterpretation(1, REF, SO.PARTIALLY_INTERPRETED, None, None, (bad, good[1]))
        self.assertEqual(partial.affected, ((bad.evidence, "why"),))
        self.assertEqual(SnapshotInterpretation(1, REF, SO.INTERPRETED, None, None, good).affected, ())
        for args in [(1, REF, SO.INTERPRETED, None, None, (bad, good[1])),       # a defective row is PARTIALLY
                     (1, REF, SO.PARTIALLY_INTERPRETED, None, None, good),
                     (1, REF, SO.EVIDENCE_ONLY, None, None, good),
                     (1, REF, SO.INTERPRETED, None, None, tuple(reversed(good))),
                     (1, REF, SO.INTERPRETED, None, None, (good[0], good[0])),
                     (2, REF, SO.INTERPRETED, None, None, good),                 # rows of another snapshot
                     (1, EVIDENCE_REF, SO.INTERPRETED, None, None, good),        # rows of another policy
                     (1, None, SO.INTERPRETED, None, None, ()),
                     (1, REF, SO.INTERPRETED, U.KEY_SET_MISMATCH, None, ()),
                     (1, REF, SO.INTERPRETED, None, None, held),
                     (1, REF, SO.UNSUPPORTED_SOURCE, U.KEY_SET_MISMATCH, None, ()),
                     (1, None, SO.UNSUPPORTED_SOURCE, None, None, ()),
                     (1, None, SO.UNSUPPORTED_SOURCE, U.LOCATION_MISMATCH, None, gone),   # reason differs
                     (1, None, SO.SNAPSHOT_INCONSISTENT, None, S.TOTAL_COUNT_MISMATCH, ()),
                     (1, REF, SO.SNAPSHOT_INCONSISTENT, None, None, ()),
                     (1, REF, SO.SNAPSHOT_INCONSISTENT, None, S.TOTAL_COUNT_MISMATCH, good)]:
            with self.subTest(args=repr(args)[:90]), self.assertRaises(ValueError): SnapshotInterpretation(*args)
        for args in [(True, REF, SO.INTERPRETED, None, None, ()), (1, REF, "INTERPRETED", None, None, ()),
                     (1, REF, SO.INTERPRETED, None, None, list(good)),
                     (1, None, SO.UNSUPPORTED_SOURCE, "KEY_SET_MISMATCH", None, ())]:
            with self.subTest(args=repr(args)[:90]), self.assertRaises(TypeError): SnapshotInterpretation(*args)

    def test_state_occurrence_rules(self):
        good = occurrence(snapshots=(1, 2, 3))
        self.assertEqual((good.first_snapshot_id, good.last_snapshot_id, len(good.evidence)), (1, 3, 3))
        self.assertEqual(good.last_observed_at, T0 + 3 * DAY)
        other, _ = emitted_for("other")
        refs = good.evidence
        for changes in [dict(offer_id=other.state.offer_id), dict(content_digest="0" * 64), dict(occurrence_index=-1),
                        dict(presence_episode=1), dict(evidence=()), dict(first_snapshot_id=2),
                        dict(last_observed_at=T0), dict(evidence=(refs[0], refs[0], refs[2])),
                        dict(evidence=(refs[0], dataclasses.replace(refs[1], observed_at=refs[0].observed_at), refs[2])),
                        dict(evidence=(refs[0], dataclasses.replace(refs[1], offering_id="other"), refs[2])),
                        dict(evidence=(refs[0], dataclasses.replace(refs[1], field_path="$.x"), refs[2]))]:
            with self.subTest(changes=repr(changes)[:80]), self.assertRaises(ValueError):
                dataclasses.replace(good, **changes)
        for changes in [dict(occurrence_index=True), dict(state=good.content_digest), dict(close_reason="OPEN"),
                        dict(evidence=list(refs)), dict(first_snapshot_id="1")]:
            with self.subTest(changes=repr(changes)[:80]), self.assertRaises(TypeError):
                dataclasses.replace(good, **changes)

    def test_offer_rules(self):
        emitted, _ = emitted_for()
        key = emitted.key
        model = ModelRef("fictional", "fictional.api", "m", missing())
        first = occurrence(0, 0, C.CONTENT_CHANGED, (1, 2))
        second = occurrence(1, 0, C.ABSENT, (3,), price="0.20")
        third = occurrence(2, 1, C.OPEN, (5, 6))
        offer = Offer(key, offer_id(key), model, (first, second, third), P.PRESENT)
        self.assertIs(offer.last_known_occurrence, third)
        Offer(key, offer_id(key), model, (first, second), P.ABSENT_FROM_LATEST)
        Offer(key, offer_id(key), model, (first, second), P.LATEST_SNAPSHOT_UNSUPPORTED)   # closed earlier, as ABSENT
        reset = occurrence(0, 0, C.TIME_ORDER_RESET, (1,))
        Offer(key, offer_id(key), model, (reset, occurrence(1, 0, C.OPEN, (2,))), P.PRESENT)
        other, _ = emitted_for("other")
        for args in [(key, offer_id(other.key), model, (third,), P.PRESENT),
                     (key, offer_id(key), ModelRef("fictional", "fictional.api", "other", missing()),
                      (occurrence(),), P.PRESENT),
                     (key, offer_id(key), model, (), P.ABSENT_FROM_LATEST),
                     (key, offer_id(key), model, (occurrence(offering_id="other"),), P.PRESENT),
                     (key, offer_id(key), model, (second,), P.ABSENT_FROM_LATEST),            # index starts at 0
                     (key, offer_id(key), model, (occurrence(0, 0, C.OPEN), occurrence(1, 0, C.OPEN, (2,))), P.PRESENT),
                     (key, offer_id(key), model, (first, second, third), P.ABSENT_FROM_LATEST),  # OPEN but not present
                     (key, offer_id(key), model, (first, second), P.PRESENT),                    # present but closed
                     (key, offer_id(key), model, (first,), P.ABSENT_FROM_LATEST),             # change needs a successor
                     (key, offer_id(key), model, (reset,), P.ABSENT_FROM_LATEST),
                     (key, offer_id(key), model, (first, occurrence(1, 1, C.OPEN, (3,), price="0.20")), P.PRESENT),
                     (key, offer_id(key), model,                                              # absence starts an episode
                      (occurrence(0, 0, C.ABSENT), occurrence(1, 0, C.OPEN, (3,))), P.PRESENT),
                     (key, offer_id(key), model, (first, occurrence(1, 0, C.OPEN, (3,))), P.PRESENT)]:  # same content
            with self.subTest(args=repr(args[3:])[:90]), self.assertRaises(ValueError): Offer(*args)
        for args in [("key", offer_id(key), model, (third,), P.PRESENT),
                     (key, offer_id(key), model, [occurrence()], P.PRESENT),
                     (key, offer_id(key), model, (occurrence(),), "PRESENT")]:
            with self.assertRaises(TypeError): Offer(*args)


# ---------------------------------------------------------------------------
# One snapshot (D.4, D.9; AM-14 §1–§3)

def one(frame, policy=None, policies=None, memo=None):
    if policies is None:
        policies = {REF: Fictional() if policy is None else policy, EVIDENCE_REF: evidence_only}
    if memo is None:
        return interpret_snapshot(MANIFEST, policies, frame)
    return interpret_snapshot(MANIFEST, policies, frame, memo)


def returning(build):
    """A Fictional policy whose result is passed through ``build(observation, snapshot, row)``."""
    class Custom(Fictional):
        def __call__(self, snapshot, row):
            return build(super().__call__(snapshot, row), snapshot, row)
    return Custom()


def with_provenance(change):
    """A Fictional policy whose provenance records are passed through ``change``."""
    class Custom(Fictional):
        def provenance(self, snapshot, row):
            return change(super().provenance(snapshot, row))
    return Custom()


def contract_breakers():
    """Policies that each break one rule of the reducer's contract (R7, R8)."""
    replace = dataclasses.replace
    other = snap(1, {"zzz": "0.10"}).observations[0]
    only = lambda evidence, ref=REF: NormalizedObservation(evidence, ref, OO.EVIDENCE_ONLY, "why", ())
    return {
        "nothing": returning(lambda o, s, r: None),
        "tuple": returning(lambda o, s, r: (o,)),
        "suppressed": returning(lambda o, s, r: NormalizedObservation(
            o.evidence, REF, OO.SUPPRESSED_BY_SNAPSHOT, "KEY_SET_MISMATCH", ())),
        "other policy ref": returning(lambda o, s, r: only(o.evidence, EVIDENCE_REF)),
        "other snapshot": returning(lambda o, s, r: only(replace(o.evidence, snapshot_id=99))),
        "other row": returning(lambda o, s, r: only(row_ref(s, other))),
        "other time": returning(lambda o, s, r: only(replace(o.evidence, observed_at=r.observed_at + DAY))),
        "other location": returning(lambda o, s, r: only(replace(o.evidence, source_location=URL + "/x"))),
        "provenance without evidence": with_provenance(lambda p: replace(p, evidence=())),
        "provenance of another row": with_provenance(lambda p: replace(p, evidence=p.evidence + (
            replace(p.evidence[0], offering_id="zzz"),))),
        "provenance of another snapshot": with_provenance(lambda p: replace(p, evidence=(
            replace(p.evidence[0], snapshot_id=99),))),
        "provenance of another policy": with_provenance(lambda p: replace(p, policy=EVIDENCE_REF)),
    }


class SnapshotTests(unittest.TestCase):
    def test_recognized_snapshot(self):
        frame = snap(1, {"b": "0.20", "a": {"price": "0.10", "name": "Model A"}})
        result = one(frame)
        self.assertEqual((result.snapshot_id, result.policy, result.outcome), (1, REF, SO.INTERPRETED))
        self.assertEqual((result.unsupported_reason, result.inconsistency_reason, result.affected), (None, None, ()))
        self.assertEqual([o.evidence.offering_id for o in result.observations], ["a", "b"])   # storage order
        a, b = result.observations
        self.assertEqual(a.evidence, row_ref(frame.snapshot, frame.observations[1]))
        self.assertEqual((a.outcome, a.policy, a.reason, len(a.emitted)), (OO.INTERPRETED, REF, None, 1))
        self.assertEqual(a.emitted[0].key, OfferKey(IDENTITY_SCHEME, "fictional", "fictional.api", "a", None))
        self.assertEqual(a.emitted[0].display_name, known("Model A"))
        self.assertEqual(b.emitted[0].display_name, missing())
        self.assertNotEqual(a.emitted[0].state.content_digest, b.emitted[0].state.content_digest)
        self.assertEqual(one(snap(2)).outcome, SO.INTERPRETED)                      # empty and recognized

    def test_unsupported_and_inconsistent_snapshots_suppress_every_row(self):    # D.4 row 3; AM-14 §1–§3
        U, S = UnsupportedSourceReason, SnapshotInconsistencyReason
        rows = {"a": "0.10", "b": {"boom": True}}
        for options, outcome, policy_ref, unsupported, inconsistent in [
                (dict(extra={"note": "x"}), SO.UNSUPPORTED_SOURCE, None, U.KEY_SET_MISMATCH, None),
                (dict(location=URL + "/v2"), SO.UNSUPPORTED_SOURCE, None, U.LOCATION_MISMATCH, None),
                (dict(contract="fictional-v9"), SO.UNSUPPORTED_SOURCE, None, U.CONTRACT_VALUE_MISMATCH, None),
                (dict(provider="unknown"), SO.UNSUPPORTED_SOURCE, None, U.UNKNOWN_PROVIDER, None),
                (dict(count=3), SO.SNAPSHOT_INCONSISTENT, REF, None, S.TOTAL_COUNT_MISMATCH),
                (dict(count=Decimal("1.5")), SO.SNAPSHOT_INCONSISTENT, REF, None, S.TOTAL_COUNT_INVALID)]:
            with self.subTest(options=options):
                policy = Fictional()
                result = one(snap(1, rows, **options), policy)
                self.assertEqual((result.outcome, result.policy, result.unsupported_reason,
                                  result.inconsistency_reason), (outcome, policy_ref, unsupported, inconsistent))
                reason = (unsupported or inconsistent).name
                self.assertEqual([(o.evidence.offering_id, o.outcome, o.reason, o.policy, o.emitted)
                                  for o in result.observations],
                                 [("a", OO.SUPPRESSED_BY_SNAPSHOT, reason, policy_ref, ()),
                                  ("b", OO.SUPPRESSED_BY_SNAPSHOT, reason, policy_ref, ())])
                self.assertIsNone(result.observations[0].evidence.source_contract)
                self.assertEqual(policy.calls, [])                               # row checks never run (AM-14 §3)
        self.assertEqual(one(snap(1, count=3)).outcome, SO.SNAPSHOT_INCONSISTENT)   # IS-11, snapshot share
        self.assertEqual(one(snap(1, extra={"note": "x"})).outcome, SO.UNSUPPORTED_SOURCE)

    def test_row_inconsistency_is_scoped_to_the_row(self):                       # D.4 row 1
        frame = snap(1, {"a": "0.10", "b": {"defect": True}, "c": "0.30"})
        result = one(frame)
        self.assertIs(result.outcome, SO.PARTIALLY_INTERPRETED)
        self.assertEqual([o.outcome for o in result.observations],
                         [OO.INTERPRETED, OO.ROW_INCONSISTENT, OO.INTERPRETED])
        self.assertEqual(result.affected,
                         ((row_ref(frame.snapshot, frame.observations[1]), "fictional_column_mismatch"),))

    def test_partial_and_evidence_only_rows(self):                               # D.9
        result = one(snap(1, {"a": None, "b": {"no_quote": True}}))
        self.assertIs(result.outcome, SO.INTERPRETED)
        a, b = result.observations
        self.assertIs(a.outcome, OO.PARTIAL)
        self.assertEqual(a.emitted[0].state.price_groups[0].components[0].amount, null())
        self.assertEqual((b.outcome, b.reason, b.emitted), (OO.EVIDENCE_ONLY, "fictional_no_quote", ()))

    def test_evidence_only_policy(self):
        result = one(snap(1, {"a": "0.10"}, contract="fictional-v2"))
        self.assertEqual((result.outcome, result.policy), (SO.EVIDENCE_ONLY, EVIDENCE_REF))
        self.assertEqual([(o.outcome, o.reason) for o in result.observations],
                         [(OO.EVIDENCE_ONLY, "fictional_semantics_unestablished")])
        self.assertIs(one(snap(2, contract="fictional-v2")).outcome, SO.EVIDENCE_ONLY)

        class Emitting(Fictional):
            ref = EVIDENCE_REF
        with self.assertRaises(PolicyContractError):
            one(snap(1, {"a": "0.10"}, contract="fictional-v2"), policies={EVIDENCE_REF: Emitting()})

    def test_missing_policy_code_fails_loudly(self):                             # R6
        for frame in (snap(1, {"a": "0.10"}), snap(1), snap(1, {"a": "0.10"}, contract="fictional-v2")):
            with self.assertRaises(MissingPolicyError): one(frame, policies={})
        with self.assertRaises(MissingPolicyError): one(snap(1, {"a": "0.10"}), policies={EVIDENCE_REF: evidence_only})
        self.assertTrue(issubclass(MissingPolicyError, RuntimeError))
        self.assertFalse(issubclass(MissingPolicyError, (LookupError, ValueError, RegistryError)))
        self.assertIs(one(snap(1, {"a": "0.10"}, extra={"note": "x"}), policies={}).outcome, SO.UNSUPPORTED_SOURCE)
        self.assertIs(one(snap(1, {"a": "0.10"}, count=2), policies={}).outcome, SO.SNAPSHOT_INCONSISTENT)

    def test_policies_argument(self):
        frame = snap(1, {"a": "0.10"})
        for policies, error in [([(REF, Fictional())], TypeError), ({"mpw-offers-fictional": Fictional()}, TypeError),
                                ({REF: "code"}, TypeError),
                                ({REF: Fictional(), PolicyRef("mpw-offers-fictional", 2): Fictional()}, RegistryError),
                                ({REF: Fictional(), PolicyRef("mpw-offers-other", 1): Fictional()}, RegistryError)]:
            with self.subTest(policies=repr(policies)[:60]), self.assertRaises(error):
                one(frame, policies=policies)
        with self.assertRaises(TypeError): interpret_snapshot(MANIFEST, {REF: Fictional()}, (frame.snapshot, ()))
        with self.assertRaises(TypeError): interpret_snapshot((MANIFEST,), {REF: Fictional()}, frame)

    def test_policy_exceptions_propagate(self):                                  # D.4 last rule
        with self.assertRaises(LookupError): one(snap(1, {"a": "0.10", "b": {"boom": True}}))

    def test_oi13_emitted_discriminators_are_checked(self):
        family = one(snap(1, {"a": {"tiers": ["flex", "priority"]}}))
        self.assertEqual([e.key.product_discriminator for e in family.observations[0].emitted],
                         [ProductDiscriminator(K.SERVICE_TIER_PRODUCT, "flex"),
                          ProductDiscriminator(K.SERVICE_TIER_PRODUCT, "priority")])
        with self.assertRaises(DiscriminatorEmissionError):                      # through the contract
            one(snap(1, {"a": {"tiers": ["batch"]}}))
        # Direct goes around the contract; the reducer still checks what it emitted.
        self.assertEqual(len(one(snap(1, {"a": {"tiers": ["flex"]}}), Direct()).observations[0].emitted), 1)
        with self.assertRaises(DiscriminatorEmissionError): one(snap(1, {"a": {"tiers": ["batch"]}}), Direct())
        with self.assertRaises(DiscriminatorEmissionError): one(snap(1, {"a": {"tiers": ["Flex"]}}), Direct())

        class Route(Direct):
            kind = K.ROUTE_PRODUCT
        with self.assertRaises(DiscriminatorEmissionError): one(snap(1, {"a": {"tiers": ["flex"]}}), Route())
        plain = Manifest(MANIFEST.bindings, (PolicyDeclaration(REF, PolicyPosture.INTERPRETING, (), ()),
                                              MANIFEST.policies[1]), ())
        with self.assertRaises(DiscriminatorEmissionError):                      # no contract at all
            interpret_snapshot(plain, {REF: Direct()}, snap(1, {"a": {"tiers": ["flex"]}}))
        self.assertFalse(issubclass(DiscriminatorEmissionError, PolicyContractError))

    def test_policy_contract(self):                                              # R7, R8
        frame = snap(1, {"a": "0.10", "b": "0.20"})
        for name, policy in contract_breakers().items():
            with self.subTest(case=name), self.assertRaises(PolicyContractError): one(frame, policy)
        relabelled = returning(lambda o, s, r: dataclasses.replace(
            o, evidence=dataclasses.replace(o.evidence, source_contract="any-text")))
        self.assertIs(one(frame, relabelled).outcome, SO.INTERPRETED)            # the contract label is the policy's
        self.assertTrue(issubclass(PolicyContractError, RuntimeError))
        self.assertFalse(issubclass(PolicyContractError, (ValueError, TypeError, RegistryError)))

    def test_inputs_are_not_mutated(self):
        frame = snap(2, {"b": {"tiers": ["flex"]}, "a": {"price": "0.10", "conditions": {"k": [Decimal("1")]}}})
        before = copy.deepcopy(frame)
        one(frame)
        self.assertEqual(frame, before)
        self.assertEqual([o.offering_id for o in frame.observations], ["b", "a"])
