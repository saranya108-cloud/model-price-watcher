"""Gate 1b U7: end-to-end acceptance against the reconciled test matrix (Revision 2 §I and §K;
Normative Amendment 1 §3 and §4). Tests only: this unit adds no behavior.

Three things live here. MATRIX names, for every ID of the reconciled matrix, the tests that prove
it, and TraceabilityTests keeps that table honest. The other classes prove through the report what
the earlier units proved only where each rule lives (PF-1, PF-8, OI-3 to OI-6, OI-8 to OI-10, OI-12,
GB-2, CS-2, CS-3, CS-6, CS-7, CS-12, CS-13, FD-10, FD-11, FD-17, FD-20, PR-9, TP-4), pin the readings of
CS-13, CS-16, FD-1 and OI-8, widen the boundary scan of GB-1, and record the rows that ask for no new
assertion (GB-4, PF-6).

Readings ruled by the Human Chair on December 2, 2026. CS-13: Gate 1b emits no wording, so "wording
limited to dominance" is a Phase B requirement; here the savings record is pinned to hold no free
text. CS-16: one state cannot hold two conditions with one name; two offers whose conditions differ
never qualify with conditions under the production policies, which support no scenario, and the
report compares no two offers; a later policy that declares CONDITIONS_DIFFER as supported must
revisit the row. FD-1: "nothing unresolved" means nothing unresolved in the price itself; a usage
limit that is not stated is always reported as unknown (FD-3). PR-14: the stale half is proven; the
expired half cannot be reached, because the Cheaper Inference v1 policy emits no end that can pass.

Reading ruled by the Human Chair on December 4, 2026. OI-8 is a rule of identity and of stored
content: a program whose meaning is not established never splits the offer, the prices are stored as
the source states them and none is combined with another, the report names the program as
unresolved on the occurrence every claim about that offer rests on, and no claim is made that rests
on the program itself (no PROMOTION classification, no PROMOTION_SAVINGS). A saving that the stated
prices show by themselves is still reported; showing the unresolved program beside it is Phase B's.

PF-8 through interpretation. A value that a policy keeps as it was read carries the pair 0 and "0"
to different input and content digests. Three paths are proven, each by its own test: a pricing
field of the fictional policy; an extra pricing field of OpenRouter; and, under Cheaper Inference v1,
a key inside ``above_threshold`` that the parser does not list, which reaches the content through
the conditions key. A price that a policy reads as an amount is the same price however it is
written: OpenRouter's ``prompt`` and ``completion`` take a number or its text, so there the pair
changes the input digest and leaves the content digest equal (reading ruled by the Human Chair on
December 5, 2026). The paths were found on December 5, 2026 by trying the pair, through the parser,
storage and ``read_offers``, on every field the two production parsers list, on a field neither
lists, and inside the containers they read: OpenRouter's ``pricing``, and for Cheaper Inference
``above_threshold``, ``media_prices``, ``reference_media_prices``, ``aliases`` and, under v2, which
yields no offer, ``default_pricing_scope`` and ``pricing_scopes``. Everywhere else one of the pair
is refused, or no offer is made, or only the input digest differs. This paragraph claims no path
beyond those tried.

PF-6 (transport whitespace): storage keeps each row as parsed values, never as the text that was
received, so whitespace in transport cannot reach any digest. There is nothing to compare; the test
pins the stored record layouts that make it so."""

import ast
import dataclasses
import hashlib
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from model_price_watcher import acquisition, storage
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers import classify
from model_price_watcher.offers.changes import project_observed
from model_price_watcher.offers.compare import GroupSubject, compare_offer_component, qualify_savings, uniform_rules
from model_price_watcher.offers.free import RULE_FREE, FreeRules
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.interpret import PolicyRules, interpret_with, read_offers
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, ApplicabilityState, BillingScope, BillingUnit, ClassificationKind, CloseReason,
    CommercialRole, ComparisonCondition, ComparisonDirection, ComparisonReason, ComparisonStatus, Condition,
    CurrentStatus, DealCandidate, DealFree, DealSaving, Dimension, DimensionKind, DiscriminatorKind, Eligibility,
    EmittedOffer, FreeAssurance, FreeDealReason, FreeWarningCode, FreshnessState, NormalizedObservation,
    NotCurrentReason, ObservationOutcome, OfferKey, Presence, PriceComponent, PriceGroup, ProductDiscriminator,
    ProgramReference, ProgramReferenceKind, SavingsOutcome, SavingsQualification, SavingsQualifier, SavingsReason,
    TimeRestriction, UsageLimit,
)
from model_price_watcher.offers.policies import ci_v1, openrouter
from model_price_watcher.offers.registry import (
    POLICY_MANIFEST, DiscriminatorEmission, Manifest, PolicyDeclaration, PolicyPosture, SourceBinding, VariableField,
    VariableRule,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, missing,
    not_represented, unknown,
)
from model_price_watcher.providers import openrouter as openrouter_parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

TESTS = Path(__file__).parent
DOCS = TESTS.parent / "docs"
OFFERS = TESTS.parent / "src" / "model_price_watcher" / "offers"
T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR, US = timedelta(hours=1), timedelta(microseconds=1)
URL = "https://fictional.example/models"
K, Q, O, SR = ClassificationKind, SavingsQualifier, SavingsOutcome, SavingsReason
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
DIMENSIONS = {"in": IN, "out": OUT}
ROLES = {"list": CommercialRole.LIST, "effective": CommercialRole.EFFECTIVE}
REF = PolicyRef("mpw-offers-fictional", 1)
COUNT = (VariableField("total_count", VariableRule.ROW_COUNT),)
CONTRACT = (("contract", "fictional-v1"),)
PRODUCT = DiscriminatorEmission(DiscriminatorKind.EXECUTION_MODE_PRODUCT, "$.products", "fictional-docs#products",
                                (("batch", "batch"),))
SAVINGS = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS), (),
                        (ComparisonCondition.ROLE_DIFFERS,))
STRICT = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS),
                       ("execution_mode", "service_tier"), ())            # what both production policies declare
FREE = FreeRules((IN, OUT), BillingScope("fictional_pricing_record", "$.pricing", True), (), (), ())
# The fictional policy's one reviewed CHARGE_POSSIBLE rule (AM-9 §2): it names the field path of the
# request fee. Every other uninterpreted pricing field is TERMS_POSSIBLE, whatever its shape.
CHARGE_POSSIBLE_FIELD_PATHS = ("$.pricing.request",)


def manifest(ref=REF):
    return Manifest(
        (SourceBinding("fictional.api.v1", "fictional", URL, CONTRACT, COUNT, ref),
         SourceBinding("other.api.v1", "other", URL, CONTRACT, COUNT, ref)),
        (PolicyDeclaration(ref, PolicyPosture.INTERPRETING, (DiscriminatorKind.EXECUTION_MODE_PRODUCT,),
                           (PRODUCT,)),), classify.RULES + (RULE_FREE,))


def g(inp="2", out="6", *, mode=None, tier=None, band=None, end=None, sale=None):
    """One price group as raw-row data: list rates for input and output ("?" is a rate the source does
    not publish), ``sale`` as (input, output) effective rates, ``end`` as hours after T0."""
    rates = [["in", "list", inp], ["out", "list", out]]
    if sale is not None:
        rates += [["in", "effective", sale[0]], ["out", "effective", sale[1]]]
    return {"rates": rates, "mode": mode, "tier": tier, "band": band, "end": end}


def row(*groups, programs=(), audience=None, limit=None, fields=None, conditions=None, products=None):
    """A raw row. ``programs`` holds (reference, established) pairs; ``audience`` is who may buy;
    ``limit`` is a known request allowance; ``fields`` maps the name of an uninterpreted pricing field
    to its raw value, which the policy keeps as it is and classes by its reviewed rule; ``conditions``
    maps a condition name to its stated value; ``products`` maps a product name to the row of the
    product offer sold under the same catalog id."""
    return {"groups": list(groups) or [g()], "programs": [list(item) for item in programs], "audience": audience,
            "limit": limit, "fields": dict(fields or {}), "conditions": dict(conditions or {}),
            "products": dict(products or {})}


def policy(rule_id="fictional.rate", ref=REF):
    """The row code of a fictional interpreting policy that reads the raw rows made by ``row``."""
    def interpret_row(snapshot, record):
        evidence = EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, record.offering_id, snapshot.provider,
                               snapshot.source.location, "fictional-v1", "$", record.observed_at)
        provenance = ProvenanceRecord((dataclasses.replace(evidence, field_path="$.pricing"),),
                                      Origin(OriginKind.SOURCE_DECLARED, None), ref, None, rule_id, ())
        offers = [(None, record.source_record)] + [
            (ProductDiscriminator(DiscriminatorKind.EXECUTION_MODE_PRODUCT, name), raw)
            for name, raw in sorted(record.source_record["products"].items())]
        return NormalizedObservation(evidence, ref, ObservationOutcome.INTERPRETED, None, tuple(
            emitted(snapshot, record, provenance, product, raw) for product, raw in offers))

    def emitted(snapshot, record, provenance, product, raw):
        groups = []
        for item in raw["groups"]:
            components = tuple(
                PriceComponent(DIMENSIONS[name], ROLES[role],
                               unknown("unpublished") if amount == "?" else known(Decimal(amount)), known("USD"),
                               known(BillingUnit("token", 1000000)), provenance)
                for name, role, amount in item["rates"])
            restriction = (TimeRestriction.none() if item["end"] is None
                           else TimeRestriction.bounded(missing(), known(T0 + item["end"] * HOUR), missing()))
            attribute = lambda value: not_represented() if value is None else known(value)
            groups.append(PriceGroup(dataclasses.replace(
                Applicability.unrepresented(), time_restriction=restriction, execution_mode=attribute(item["mode"]),
                service_tier=attribute(item["tier"]), context_band=attribute(item["band"])), components))
        programs = tuple(ProgramReference(reference, ProgramReferenceKind.PROMOTION, established, provenance)
                         for reference, established in raw["programs"])
        eligibility = () if raw["audience"] is None else (Eligibility(known(raw["audience"]), ()),)
        limits = () if raw["limit"] is None else (
            UsageLimit("requests", known(Decimal(raw["limit"])), known("day"), provenance),)
        fields = tuple(
            uninterpreted_field(path, value, FieldClass.CHARGE_POSSIBLE if path in CHARGE_POSSIBLE_FIELD_PATHS
                                else FieldClass.TERMS_POSSIBLE)
            for path, value in sorted(("$.pricing." + name, value) for name, value in raw["fields"].items()))
        conditions = tuple(Condition(name, known(value)) for name, value in raw["conditions"].items())
        key = OfferKey(IDENTITY_SCHEME, snapshot.provider, snapshot.provider + ".api", record.offering_id, product)
        state = build_offer_state(offer_id(key), price_groups=tuple(groups), program_references=programs,
                                  eligibility=eligibility, usage_limits=limits, uninterpreted=fields,
                                  conditions=conditions)
        return EmittedOffer(key, state, missing())
    return interpret_row


def snap(n, rows=None, *, provider="fictional", hours=None):
    """Snapshot ``n`` of a provider, completed ``hours`` (by default ``n``) hours after T0, with the raw
    rows of ``rows`` by offering id."""
    at = T0 + (n if hours is None else hours) * HOUR
    made = tuple(ObservationRecord(n, name, at, None, None, {}, dict(raw, id=name), None)
                 for name, raw in (rows or {}).items())
    source = SourceMetadata(URL, {"contract": "fictional-v1", "total_count": Decimal(len(made))})
    return SnapshotFrame(SnapshotRecord(n, provider, at - timedelta(seconds=5), at, source), made)


def report(history, *, rule_id="fictional.rate", now=None, ref=REF, savings=SAVINGS):
    """The report of ``history`` (frames by provider), at its latest completion unless ``now`` is given."""
    if now is None:
        now = max(frame.snapshot.completed_at for frames in history.values() for frame in frames)
    return interpret_with(manifest(ref), {ref: policy(rule_id, ref)}, history, now=now,
                          projections={ref: project_observed}, rules={ref: PolicyRules(savings, FREE)})


def named(made, name, seller="fictional", product=None):
    """The offer of a catalog id at a seller: the plain offer, or the product offer of that name."""
    (found,) = [offer for offer in made.offers if offer.offer_key.exact_provider_catalog_id == name
                and offer.offer_key.seller_id == seller
                and (offer.offer_key.product_discriminator is None) == (product is None)
                and (product is None or offer.offer_key.product_discriminator.value == product)]
    return found


def group_where(offer, mode):
    """The stored index of the latest occurrence's price group with this execution mode."""
    return [group.applicability.execution_mode.value
            for group in offer.occurrences[-1].state.price_groups].index(mode)


def walk(value):
    """Every record reachable from ``value`` through tuples and dataclass fields, itself included."""
    yield value
    if isinstance(value, tuple):
        for item in value:
            yield from walk(item)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            yield from walk(getattr(value, field.name))


def rows_read(history):
    return {(frame.snapshot.provider, frame.snapshot.id, row.offering_id)
            for frames in history.values() for frame in frames for row in frame.observations}


# ---------------------------------------------------------------------------
# PF-1: every derived value rests on rows that were read

class ProvenanceThroughTheReportTests(unittest.TestCase):
    DERIVED = ("classifications", "zero_rate_facts", "unresolved_programs", "free_assessments", "qualifications",
               "changes", "free_discoveries", "deal_candidates")

    def assert_resolves(self, made, history, policies):
        """Every evidence ref names a row that was read, every provenance record holds evidence of its own
        and names a declared policy, every classification and assessment is justified, and every derived
        record names an offer, an occurrence and a price group that the report holds."""
        rows = rows_read(history)
        refs = [item for item in walk((made.reductions, made.classifications, made.free_assessments))
                if type(item) is EvidenceRef]
        self.assertTrue(refs)
        for ref in refs:
            self.assertIn((ref.snapshot_provider, ref.snapshot_id, ref.offering_id), rows)
        records = [item for item in walk(made.reductions) if type(item) is ProvenanceRecord]
        self.assertTrue(records)
        for item in records:                                                       # none rests on nothing
            self.assertTrue(item.evidence)
            self.assertEqual({type(ref) for ref in item.evidence}, {EvidenceRef})
        self.assertEqual({item.policy for item in records}, policies)
        self.assertEqual({item.source_policy for item in records}, {None})        # the field is always there
        offers = {offer.offer_id: offer for offer in made.offers}
        snapshots = {(provider, snapshot) for provider, snapshot, _ in rows}

        def held(owner, occurrence, group=None):
            state = offers[owner].occurrences[occurrence].state
            self.assertGreaterEqual(occurrence, 0)
            if group is not None:
                self.assertIn(group, range(len(state.price_groups)))
            return state

        for item in made.classifications + made.zero_rate_facts + made.free_assessments + made.free_discoveries:
            held(item.offer_id, item.occurrence_index, item.group_index)
        for item in made.classifications + made.free_assessments:
            occurrence = offers[item.offer_id].occurrences[item.occurrence_index]
            self.assertTrue(occurrence.evidence)
            self.assertEqual(item.justification, (occurrence.evidence[-1],))
        for item in made.unresolved_programs:
            state = held(item.offer_id, item.occurrence_index)
            self.assertIn(item.reference, [program.reference for program in state.program_references])
        for item in made.qualifications:
            for ref in (item.candidate, item.reference) + tuple(
                    side.group for result in item.component_results for side in (result.left, result.right)):
                held(ref.offer_id, ref.occurrence_index, ref.group_index)
        for item in made.changes:
            held(item.offer_id, item.from_occurrence, item.from_group)
            held(item.offer_id, item.to_occurrence, item.to_group)
            provider = offers[item.offer_id].offer_key.seller_id
            self.assertLessEqual({(provider, item.from_snapshot_id), (provider, item.to_snapshot_id)}, snapshots)
        for item in made.deal_candidates:
            for group in tuple(free.group_index for free in item.free) + item.observed_decreases:
                held(item.offer_id, item.occurrence_index, group)
            for ref in tuple(side for saving in item.savings for side in (saving.candidate, saving.reference)):
                held(ref.offer_id, ref.occurrence_index, ref.group_index)
        self.assertEqual({item.offer_id for item in made.evaluations}, set(offers))

    def test_pf1_every_derived_fact_resolves_to_rows_that_were_read(self):
        history = {"fictional": (
            snap(1, {"a": row(g("2", "6", mode="batch", sale=("1.5", "6")), g("0", "0", mode="realtime"),
                              programs=(("vip", False),)), "b": row()}),
            snap(2, {"a": row(g("2", "6", mode="batch", sale=("1", "6")), g("0", "0", mode="realtime"),
                              programs=(("vip", False),)), "b": row()}))}
        made = report(history)
        for name in self.DERIVED:                                                  # the history reaches every kind
            self.assertTrue(getattr(made, name), name)
        self.assert_resolves(made, history, {REF})
        self.assertEqual(len(made.offers), 2)

    def test_pf1_production_fixture(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        connection = storage.open_database(os.path.join(directory.name, "a.sqlite"))
        self.addCleanup(connection.close)
        text = (TESTS / "fixtures" / "openrouter_catalog.json").read_text(encoding="utf-8")
        source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                                {"acquisition_contract": "openrouter-models-v1", "total_count": 5})
        for at in (T0, T0 + HOUR):
            parsed = openrouter_parser.parse_catalog(text, observed_at=at, source=source)
            storage.write_snapshot(connection, provider="openrouter", started_at=at, completed_at=at, source=source,
                                   observations=parsed.observations)
        made = read_offers(connection, providers=("openrouter",), now=T0 + HOUR)
        history = {"openrouter": tuple(SnapshotFrame(snapshot, rows) for snapshot, rows
                                       in storage.get_successful_history(connection, "openrouter"))}
        self.assertEqual([len(frame.observations) for frame in history["openrouter"]], [5, 5])
        self.assertEqual(made.manifest, POLICY_MANIFEST)
        self.assertTrue(made.classifications and made.zero_rate_facts and made.free_assessments
                        and made.free_discoveries and made.deal_candidates)
        self.assert_resolves(made, history, {declaration.ref for declaration in POLICY_MANIFEST.policies
                                             if declaration.ref.policy_id == "mpw-offers-openrouter"})


# ---------------------------------------------------------------------------
# OI-3 to OI-6, OI-10, OI-12 and PF-14 through the reducer (§C.4; AM-7)

class IdentityThroughTheReducerTests(unittest.TestCase):
    def test_oi3_to_oi6_changed_terms_are_a_new_occurrence_of_one_offer(self):
        cases = {
            "OI-3 promotion reference": (row(programs=(("spring", True),)), row(programs=(("summer", True),))),
            "OI-4 campaign dates": (row(g(end=9)), row(g(end=10))),
            "OI-5 context band": (row(g(band="0-200k")), row(g(band="200k+"))),
            "OI-6 account class": (row(audience="students"), row(audience="enterprise")),
        }
        for name, (before, after) in cases.items():
            with self.subTest(case=name):
                made = report({"fictional": (snap(1, {"a": before}), snap(2, {"a": after}), snap(3, {"a": after}))})
                (offer,) = made.offers
                first, second = offer.occurrences
                self.assertEqual({first.offer_id, second.offer_id}, {offer.offer_id})
                self.assertNotEqual(first.content_digest, second.content_digest)
                self.assertEqual([(item.occurrence_index, item.presence_episode, item.close_reason,
                                   item.first_snapshot_id, item.last_snapshot_id) for item in offer.occurrences],
                                 [(0, 0, CloseReason.CONTENT_CHANGED, 1, 1), (1, 0, CloseReason.OPEN, 2, 3)])
                self.assertIs(offer.presence, Presence.PRESENT)
                self.assertEqual(made.changes, ())                                 # no rate moved (§E.8)

    def test_oi10_oi12_pf14_identity_ignores_snapshots_times_and_rules(self):
        rows = {"a": row(g("2", "6", mode="batch")), "b": row(g("0", "0"), limit="1000")}
        base = report({"fictional": (snap(1, rows), snap(2, rows))})
        moved = report({"fictional": (snap(7, rows, hours=30), snap(9, rows, hours=55))})          # OI-10
        other_rule = report({"fictional": (snap(1, rows), snap(2, rows))}, rule_id="another.rule")  # OI-12
        expected = sorted(offer_id(OfferKey(IDENTITY_SCHEME, "fictional", "fictional.api", name, None))
                          for name in rows)
        for made in (base, moved, other_rule):
            self.assertEqual([offer.offer_id for offer in made.offers], expected)
            self.assertEqual([[item.content_digest for item in offer.occurrences] for offer in made.offers],
                             [[item.content_digest for item in offer.occurrences] for offer in base.offers])
        self.assertEqual([item.first_snapshot_id for offer in moved.offers for item in offer.occurrences], [7, 7])
        self.assertNotEqual(moved.input_digest, base.input_digest)
        self.assertEqual(other_rule.input_digest, base.input_digest)
        rules = lambda made: {item.rule_id for item in walk(made.reductions) if type(item) is ProvenanceRecord}
        self.assertEqual((rules(base), rules(other_rule)), ({"fictional.rate"}, {"another.rule"}))

    def test_pf8_a_number_and_its_text_are_different_content(self):
        """PF-8 through interpretation: 0 and "0" in ``source_record`` give different input digests and,
        once the policy has kept the value, different content digests, so the reducer sees a change."""
        number, written = ({"a": row(fields={"surcharge": value})} for value in (0, "0"))
        self.assertNotEqual(number["a"]["fields"], written["a"]["fields"])
        first, second = (report({"fictional": (snap(1, rows),)}) for rows in (number, written))
        self.assertNotEqual(first.input_digest, second.input_digest)
        (left,), (right,) = (made.offers[0].occurrences for made in (first, second))
        self.assertEqual(left.offer_id, right.offer_id)
        self.assertNotEqual(left.content_digest, right.content_digest)
        self.assertEqual([[field.field_path for field in item.state.uninterpreted] for item in (left, right)],
                         [["$.pricing.surcharge"]] * 2)
        self.assertNotEqual(left.state.uninterpreted, right.state.uninterpreted)
        (offer,) = report({"fictional": (snap(1, number), snap(2, written), snap(3, written))}).offers
        self.assertEqual([(item.content_digest, item.close_reason, item.first_snapshot_id, item.last_snapshot_id)
                          for item in offer.occurrences],
                         [(left.content_digest, CloseReason.CONTENT_CHANGED, 1, 1),
                          (right.content_digest, CloseReason.OPEN, 2, 3)])
        (same,) = report({"fictional": (snap(1, written), snap(2, written))}).offers
        self.assertEqual([item.content_digest for item in same.occurrences], [right.content_digest])

    def stored(self, provider, parse, source, *catalogs):
        """The report that production code makes from ``catalogs``, each parsed by the provider's
        accepted parser and written as one snapshot, an hour apart from T0."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        connection = storage.open_database(os.path.join(directory.name, "a.sqlite"))
        self.addCleanup(connection.close)
        at = T0
        for index, catalog in enumerate(catalogs):
            at = T0 + index * HOUR
            parsed = parse(json.dumps(catalog), observed_at=at, source=source)
            self.assertTrue(parsed.accepted, parsed.diagnostics)
            storage.write_snapshot(connection, provider=provider, started_at=at, completed_at=at, source=source,
                                   observations=parsed.observations)
        made = read_offers(connection, providers=(provider,), now=at)
        self.assertEqual(made.manifest, POLICY_MANIFEST)
        return made

    def assert_kept_as_read(self, number, written, both, repeated, name):
        """``number`` and ``written`` are reports of one snapshot each, alike but for 0 and "0" in a value
        the policy keeps; ``both`` holds the two as successive snapshots and ``repeated`` the second
        one twice. Returns the two states of the offer with catalog id ``name``."""
        self.assertNotEqual(number.input_digest, written.input_digest)
        (left,), (right,) = (named(made, name, made.offers[0].offer_key.seller_id).occurrences
                             for made in (number, written))
        self.assertEqual(left.offer_id, right.offer_id)
        self.assertNotEqual(left.content_digest, right.content_digest)
        changed = named(both, name, both.offers[0].offer_key.seller_id)
        self.assertEqual([(item.content_digest, item.close_reason, item.first_snapshot_id, item.last_snapshot_id)
                          for item in changed.occurrences],
                         [(left.content_digest, CloseReason.CONTENT_CHANGED, 1, 1),
                          (right.content_digest, CloseReason.OPEN, 2, 2)])
        same = named(repeated, name, repeated.offers[0].offer_key.seller_id)
        self.assertEqual([(item.content_digest, item.first_snapshot_id, item.last_snapshot_id)
                          for item in same.occurrences], [(right.content_digest, 1, 2)])
        return left.state, right.state

    def test_pf8_openrouter_keeps_an_extra_pricing_field_as_read(self):
        """PF-8 on a production path, through the OpenRouter parser, storage and ``read_offers``: 0 and
        "0" in a pricing field the policy does not interpret give different input and content digests,
        and the reducer sees a change. In a price the policy reads as an amount the pair changes the
        input digest only: it is the same price (reading of December 5, 2026)."""
        def catalog(surcharge="0", prompt="0"):
            return {"data": [{"id": "kept", "pricing": {"prompt": "0.000001", "completion": "0.000002",
                                                        "surcharge": surcharge}},
                             {"id": "read", "pricing": {"prompt": prompt, "completion": "0"}}]}
        source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                                {"acquisition_contract": "openrouter-models-v1", "total_count": 2})
        made = lambda *catalogs: self.stored("openrouter", openrouter_parser.parse_catalog, source, *catalogs)
        self.assertNotEqual(catalog(surcharge=0), catalog())
        left, right = self.assert_kept_as_read(
            made(catalog(surcharge=0)), made(catalog()), made(catalog(surcharge=0), catalog()),
            made(catalog(), catalog()), "kept")
        self.assertEqual([[(field.field_path, field.field_class) for field in state.uninterpreted]
                          for state in (left, right)], [[('$.pricing["surcharge"]', FieldClass.TERMS_POSSIBLE)]] * 2)
        self.assertNotEqual(left.uninterpreted, right.uninterpreted)
        self.assertEqual(left.price_groups, right.price_groups)                    # nothing else differs

        self.assertNotEqual(catalog(prompt=0), catalog())                          # a price read as an amount
        number, written, both = made(catalog(prompt=0)), made(catalog()), made(catalog(prompt=0), catalog())
        self.assertNotEqual(number.input_digest, written.input_digest)
        (one,), (other,) = (named(item, "read", "openrouter").occurrences for item in (number, written))
        self.assertEqual(one.content_digest, other.content_digest)
        self.assertEqual([component.amount for component in one.state.price_groups[0].components],
                         [known(Decimal(0))] * 2)
        self.assertEqual([(item.content_digest, item.close_reason, item.first_snapshot_id, item.last_snapshot_id)
                          for item in named(both, "read", "openrouter").occurrences],
                         [(one.content_digest, CloseReason.OPEN, 1, 2)])

    def test_pf8_cheaper_inference_v1_keeps_an_unlisted_threshold_key_as_read(self):
        """PF-8 on the other production path, through the Cheaper Inference v1 parser, storage and
        ``read_offers``: 0 and "0" under a key of ``above_threshold`` that the parser does not list
        reach the offer's conditions key, so the input and content digests differ and the reducer sees
        a change."""
        def catalog(value):
            return {"models": [dict(id="kept", model_type="text", input_per_million="1", output_per_million="2",
                                    discount_percent="0", input_token_price_threshold=1000,
                                    above_threshold={"unlisted": value})]}
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
        made = lambda *catalogs: self.stored(legacy.STREAM_ID, legacy.parse_catalog, source, *catalogs)
        self.assertNotIn("unlisted", legacy._ABOVE_STRINGS)
        left, right = self.assert_kept_as_read(
            made(catalog(0)), made(catalog("0")), made(catalog(0), catalog("0")),
            made(catalog("0"), catalog("0")), "kept")
        keys = [{item.name: item.value for item in state.conditions}["conditions_key"] for state in (left, right)]
        self.assertTrue(all(key.is_known for key in keys))
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual((left.price_groups, left.uninterpreted), (right.price_groups, right.uninterpreted))
        others = [[item for item in state.conditions if item.name != "conditions_key"] for state in (left, right)]
        self.assertEqual(others[0], others[1])

    def test_oi8_an_unestablished_program_merges_no_price(self):
        """OI-8 as the module docstring reads it. Two programs of unsettled meaning beside a list price
        and a sale price: one offer, the four stated rates stored as stated, both programs reported on
        the occurrence, and no claim that rests on a program."""
        groups = (g("2", "6", sale=("1", "6")),)
        rates = lambda offer: [sorted((item.dimension.kind.name, item.commercial_role.name, item.amount.value)
                                      for item in group.components)
                               for group in offer.occurrences[0].state.price_groups]
        stated = [[("INPUT_TOKENS", "EFFECTIVE", Decimal("1")), ("INPUT_TOKENS", "LIST", Decimal("2")),
                   ("OUTPUT_TOKENS", "EFFECTIVE", Decimal("6")), ("OUTPUT_TOKENS", "LIST", Decimal("6"))]]
        plain = report({"fictional": (snap(1, {"a": row(*groups)}),)})
        for programs in ((("vip", False),), (("vip", False), ("gold", False))):
            with self.subTest(programs=programs):
                made = report({"fictional": (snap(1, {"a": row(*groups, programs=programs)}),)})
                (offer,) = made.offers                                             # not split
                self.assertEqual(offer.offer_id, plain.offers[0].offer_id)         # the program is not identity
                self.assertEqual(rates(offer), stated)                             # and nothing merged
                self.assertEqual(rates(offer), rates(plain.offers[0]))
                self.assertEqual(sorted((item.offer_id, item.occurrence_index, item.reference, item.kind, item.code)
                                        for item in made.unresolved_programs),
                                 sorted((offer.offer_id, 0, name, ProgramReferenceKind.PROMOTION,
                                         "program_applicability_unresolved") for name, _ in programs))
                self.assertEqual([item.kind for item in made.classifications], [K.NORMAL_LIST, K.DISCOUNT])
                self.assertEqual([item.qualifier for item in made.qualifications], [Q.DISCOUNT_SAVINGS])
                (candidate,) = made.deal_candidates                # the stated saving, on the occurrence
                self.assertEqual((candidate.offer_id, candidate.occurrence_index,           # the report marks
                                  [item.qualifier for item in candidate.savings]),
                                 (offer.offer_id, 0, [Q.DISCOUNT_SAVINGS]))
                self.assertEqual({(item.offer_id, item.occurrence_index) for item in made.unresolved_programs},
                                 {(candidate.offer_id, candidate.occurrence_index)})
        self.assertEqual(plain.unresolved_programs, ())
        settled = report({"fictional": (snap(1, {"a": row(*groups, programs=(("vip", False), ("gold", True)))}),)})
        self.assertEqual([item.reference for item in settled.unresolved_programs], ["vip"])
        self.assertEqual([item.kind for item in settled.classifications], [K.NORMAL_LIST, K.DISCOUNT, K.PROMOTION])
        self.assertEqual([item.qualifier for item in settled.qualifications],        # only the settled program
                         [Q.DISCOUNT_SAVINGS, Q.PROMOTION_SAVINGS])
        (promotion,) = [item for item in settled.classifications if item.kind is K.PROMOTION]
        (gold,) = [index for index, item in enumerate(settled.offers[0].occurrences[0].state.program_references)
                   if item.reference == "gold"]
        self.assertEqual(promotion.depends_on, (f"$.program_references[{gold}]",))
        self.assertEqual(settled.offers[0].offer_id, plain.offers[0].offer_id)

    def test_oi9_oi12_identity_ignores_policy_version_and_product_rule(self):
        rows = {"a": row(g("2", "6", mode="realtime"), products={"batch": row(g("1", "6", mode="batch"))})}
        history = {"fictional": (snap(1, rows),)}
        base = report(history)
        bumped = report(history, ref=PolicyRef("mpw-offers-fictional", 2))                          # OI-9
        other_rule = report(history, rule_id="another.rule")                                        # OI-12
        product = ProductDiscriminator(DiscriminatorKind.EXECUTION_MODE_PRODUCT, "batch")
        expected = sorted(offer_id(OfferKey(IDENTITY_SCHEME, "fictional", "fictional.api", "a", item))
                          for item in (None, product))
        self.assertEqual(len(set(expected)), 2)
        for made in (base, bumped, other_rule):
            self.assertEqual([offer.offer_id for offer in made.offers], expected)
            self.assertEqual(named(made, "a", product="batch").offer_key.product_discriminator, product)
        facts = lambda made: {(item.policy.version, item.rule_id) for item in walk(made.reductions)
                              if type(item) is ProvenanceRecord}
        self.assertEqual((facts(base), facts(bumped), facts(other_rule)),
                         ({(1, "fictional.rate")}, {(2, "fictional.rate")}, {(1, "another.rule")}))
        self.assertNotEqual(bumped.manifest_digest, base.manifest_digest)
        self.assertEqual(other_rule.manifest_digest, base.manifest_digest)


# ---------------------------------------------------------------------------
# GB-2: no claim across sellers or catalog ids (§E.5)

class ModelScopeThroughTheReportTests(unittest.TestCase):
    def assert_unrelated(self, made, left, right):
        """No fact of the report joins the two offers, and a comparison asked for directly is refused."""
        pair = {left.offer_id, right.offer_id}
        self.assertEqual(len(pair), 2)
        for item in made.qualifications:
            self.assertEqual(item.candidate.offer_id, item.reference.offer_id)
        for item in made.deal_candidates:
            for saving in item.savings:
                self.assertEqual({saving.candidate.offer_id, saving.reference.offer_id}, {item.offer_id})
        for first, second in ((left, right), (right, left)):
            result = compare_offer_component(
                GroupSubject(first, 0, 0, SAVINGS), GroupSubject(second, 0, 0, SAVINGS), left_dimension=IN,
                left_role=CommercialRole.LIST, right_dimension=IN, right_role=CommercialRole.LIST,
                now=made.evaluated_at)
            self.assertIs(result.status, ComparisonStatus.INSUFFICIENT_EVIDENCE)
            self.assertEqual(result.reasons, (ComparisonReason.MODEL_EQUIVALENCE_UNRESOLVED,))
            self.assertEqual((result.direction, result.delta, result.percentage), (None, None, None))
        self.assertNotIn("MODEL_UNRELATED", [reason.name for reason in ComparisonReason])

    def test_gb2_no_claim_across_sellers(self):
        made = report({"fictional": (snap(1, {"m": row(g("2", "6", sale=("1", "6")))}),),
                       "other": (snap(1, {"m": row(g("1", "3"))}, provider="other"),)})
        here, there = named(made, "m"), named(made, "m", "other")
        self.assertEqual([item.qualifier for item in made.qualifications], [Q.DISCOUNT_SAVINGS])
        self.assert_unrelated(made, here, there)
        self.assertEqual([item.offer_id for item in made.deal_candidates], [here.offer_id])

    def test_gb2_no_claim_between_a_model_and_its_free_variant(self):
        made = report({"fictional": (snap(1, {"m": row(g("2", "6")), "m:free": row(g("0", "0"))}),)})
        paid, free = named(made, "m"), named(made, "m:free")
        self.assert_unrelated(made, paid, free)
        self.assertEqual(made.qualifications, ())
        self.assertEqual(made.deal_candidates, (DealCandidate(free.offer_id, 0, (), (
            DealFree(0, FreeDealReason.FREE_VERIFIED),), ()),))                    # free, and no saving against "m"


# ---------------------------------------------------------------------------
# Savings through the report (§E.3; AM-10)

class SavingsThroughTheReportTests(unittest.TestCase):
    def batch_check(self, inp, out):
        """The batch check of a batch group with these rates against a realtime group at 2 and 6."""
        made = report({"fictional": (snap(1, {"a": row(g(inp, out, mode="batch", tier="standard"),
                                                       g("2", "6", mode="realtime", tier="standard"))}),)})
        (found,) = made.qualifications
        offer = named(made, "a")
        self.assertEqual((found.qualifier, found.candidate.group_index, found.reference.group_index),
                         (Q.BATCH_SAVINGS, group_where(offer, "batch"), group_where(offer, "realtime")))
        return made, found

    def test_cs2_cs7_cs12_cs13_unknown_values_block_positive_claims(self):
        cases = [("1", "6", O.QUALIFIED, ()), ("1", "?", O.INSUFFICIENT_EVIDENCE, ()),                    # CS-2
                 ("2", "?", O.INSUFFICIENT_EVIDENCE, ()),                                                   # CS-12
                 ("3", "?", O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,)),                                 # CS-13
                 ("1", "7", O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,))]                                 # CS-7
        for inp, out, outcome, reasons in cases:
            with self.subTest(inp=inp, out=out):
                made, found = self.batch_check(inp, out)
                self.assertEqual((found.outcome, found.reasons), (outcome, reasons))
                self.assertEqual(found.component_reasons,
                                 (ComparisonReason.VALUE_UNKNOWN,) if out == "?" else ())
                self.assertEqual(bool(made.deal_candidates), outcome is O.QUALIFIED)

    def test_cs6_a_batch_price_without_an_established_counterpart(self):
        made = report({"fictional": (snap(1, {"a": row(g("1", "6", mode="batch"), g("2", "6"))}),)})
        offer = named(made, "a")
        batch = group_where(offer, "batch")
        self.assertIn((K.BATCH, batch), [(item.kind, item.group_index) for item in made.classifications])
        (found,) = made.qualifications
        self.assertEqual((found.qualifier, found.candidate.group_index, found.reference.group_index, found.outcome),
                         (Q.BATCH_SAVINGS, batch, 1 - batch, O.INSUFFICIENT_EVIDENCE))
        self.assertIn(SR.COUNTERPART_APPLICABILITY_UNRESOLVED, found.reasons)
        self.assertEqual(made.deal_candidates, ())

    def test_cs16_a_contradictory_condition_cannot_be_stated(self):
        """CS-16, first half. One state cannot hold two conditions with one name, whether their values
        differ or agree, so no qualification can rest on a contradictory condition."""
        key = OfferKey(IDENTITY_SCHEME, "fictional", "fictional.api", "a", None)
        for second in ("priority", "standard"):
            with self.assertRaises(ValueError):
                build_offer_state(offer_id(key), conditions=(Condition("tier", known("standard")),
                                                             Condition("tier", known(second))))
        build_offer_state(offer_id(key), conditions=(Condition("tier", known("standard")),
                                                     Condition("region", known("eu"))))

    def test_cs16_differing_conditions_do_not_qualify_under_production_rules(self):
        """CS-16, first half, between two offers. Under rules that support no scenario, which is what
        both production policies declare, a difference of conditions never qualifies; and the report
        makes no qualification that joins two offers."""
        self.assertEqual((openrouter.SUPPORTED_SCENARIOS, ci_v1.SUPPORTED_SCENARIOS), ((), ()))

        def check(plan):
            raw = row(g("2", "6", mode="realtime", tier="standard"), conditions={"plan": "silver"}, products={
                "batch": row(g("1", "6", mode="batch", tier="standard"), conditions={"plan": plan})})
            made = report({"fictional": (snap(1, {"a": raw}),)}, savings=STRICT)
            self.assertEqual(made.qualifications, ())
            return qualify_savings(Q.BATCH_SAVINGS, GroupSubject(named(made, "a", product="batch"), 0, 0, STRICT),
                                   GroupSubject(named(made, "a"), 0, 0, STRICT), now=made.evaluated_at)

        same, differing = check("silver"), check("gold")
        self.assertEqual((same.outcome, same.reasons, same.conditions), (O.QUALIFIED, (), ()))
        self.assertEqual((differing.outcome, differing.reasons, differing.conditions),
                         (O.INSUFFICIENT_EVIDENCE, (SR.UNSUPPORTED_SCENARIO,),
                          (ComparisonCondition.CONDITIONS_DIFFER,)))

    def test_cs3_a_policy_rule_classes_a_request_fee_as_a_possible_charge(self):
        """CS-3 as amended (AM-9 §2): the class comes from the policy's reviewed rule, which names the
        field path of the request fee, and never from the shape of the value."""
        self.assertEqual(CHARGE_POSSIBLE_FIELD_PATHS, ("$.pricing.request",))
        groups = (g("1", "6", mode="batch", tier="standard"), g("2", "6", mode="realtime", tier="standard"))
        check = lambda fields: report({"fictional": (snap(1, {"a": row(*groups, fields=fields)}),)})
        for value in ("0.01", {"per_call": "0.01"}):                               # a scalar and a structure
            with self.subTest(value=value):
                made = check({"request": value})
                (field,) = named(made, "a").occurrences[0].state.uninterpreted
                self.assertEqual((field.field_path, field.field_class),
                                 ("$.pricing.request", FieldClass.CHARGE_POSSIBLE))
                (found,) = made.qualifications
                self.assertEqual((found.qualifier, found.outcome, found.reasons),
                                 (Q.BATCH_SAVINGS, O.INSUFFICIENT_EVIDENCE, (SR.OTHER_CHARGES_UNRESOLVED,)))
                self.assertEqual([(item.direction, item.assumptions, item.reasons)
                                  for item in found.component_results],
                                 [(ComparisonDirection.LOWER, ("other_charges_unresolved",), ()),
                                  (ComparisonDirection.EQUAL, ("other_charges_unresolved",), ())])
                self.assertEqual(made.deal_candidates, ())
        for value in ("0.01", {"per_call": "0.01"}):                               # a path the rule does not name
            with self.subTest(other=value):
                made = check({"surcharge": value})
                (field,) = named(made, "a").occurrences[0].state.uninterpreted
                self.assertEqual((field.field_path, field.field_class),
                                 ("$.pricing.surcharge", FieldClass.TERMS_POSSIBLE))
                (found,) = made.qualifications                                     # CS-3b, not CS-3
                self.assertEqual((found.outcome, found.reasons), (O.INSUFFICIENT_EVIDENCE, ()))
                self.assertEqual([(item.direction, item.assumptions, item.reasons)
                                  for item in found.component_results],
                                 [(None, (), (ComparisonReason.TERMS_UNRESOLVED,))] * 2)
        self.assertEqual([item.outcome for item in check({}).qualifications], [O.QUALIFIED])

    def test_cs13_the_savings_record_holds_no_wording(self):
        """CS-13: "wording limited to dominance" is a Phase B requirement. Gate 1b emits no wording: a
        qualification and a deal saving hold codes and references, and no free text."""
        self.assertEqual([field.name for field in dataclasses.fields(SavingsQualification)],
                         ["qualifier", "candidate", "reference", "scope", "component_results", "outcome",
                          "conditions", "reasons", "evaluated_at"])
        self.assertEqual([field.name for field in dataclasses.fields(DealSaving)],
                         ["qualifier", "candidate", "reference", "outcome"])
        made, found = self.batch_check("3", "?")
        self.assertEqual((found.outcome, found.reasons), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,)))
        self.assertEqual([item for item in walk(found) if type(item) is str and " " in item], [])


# ---------------------------------------------------------------------------
# FREE through the report (§E.6; AM-1 to AM-6, AM-16)

class FreeThroughTheReportTests(unittest.TestCase):
    def test_fd1_only_the_usage_limit_is_unresolved(self):
        """FD-1: nothing is unresolved in the price itself. A usage limit that is not stated is always
        reported as unknown (FD-3), so it is the one open item of a verified free offer."""
        made = report({"fictional": (snap(1, {"a": row(g("0", "0"))}),)})
        (found,) = made.free_assessments
        self.assertIs(found.assurance, FreeAssurance.VERIFIED)
        self.assertEqual(found.unresolved, ("$.usage_limits",))
        self.assertEqual([(item.code, item.depends_on, item.cap) for item in found.warnings],
                         [(FreeWarningCode.USAGE_LIMIT_UNKNOWN, ("$.usage_limits",), None)])
        self.assertEqual(named(made, "a").occurrences[0].state.uninterpreted, ())

    def test_fd11_no_paid_price_is_inferred_when_the_free_window_ends(self):
        history = {"fictional": (snap(1, {"a": row(g("0", "0", end=3))}),)}
        end = T0 + 3 * HOUR
        before, after = report(history, now=end - US), report(history, now=end)
        self.assertEqual(([item.current_discoverable for item in before.free_discoveries], len(before.deal_candidates)),
                         ([True], 1))
        self.assertEqual(([item.current_discoverable for item in after.free_discoveries], after.deal_candidates),
                         ([False], ()))
        self.assertIn(FreeWarningCode.TEMPORARY_FREE, [item.code for item in after.free_assessments[0].warnings])
        for made in (before, after):                                              # what the report holds, not the input
            amounts = [item.amount.value for offer in made.offers for occurrence in offer.occurrences
                       for group in occurrence.state.price_groups for item in group.components]
            self.assertEqual(amounts, [Decimal("0"), Decimal("0")])
            self.assertEqual((made.changes, made.qualifications), ((), ()))
            self.assertEqual([item.zero_dimensions for item in made.zero_rate_facts], [(IN, OUT)])
            self.assertEqual([item for item in walk((made.classifications, made.free_assessments,
                                                     made.free_discoveries, made.deal_candidates))
                              if type(item) is Decimal], [])
        self.assertEqual((before.offers, before.free_assessments, before.classifications),
                         (after.offers, after.free_assessments, after.classifications))

    def test_fd13_tp9_an_expired_free_group_beside_a_paid_group_is_no_deal(self):
        raw = row(g("0", "0", band="promo", end=3), g("2", "6", band="usual"))
        history = {"fictional": (snap(1, {"a": raw}),)}
        end = T0 + 3 * HOUR
        before, after = report(history, now=end - US), report(history, now=end)
        bands = [group.applicability.context_band.value
                 for group in named(after, "a").occurrences[0].state.price_groups]
        free, paid = bands.index("promo"), bands.index("usual")
        for made, state, discoverable in ((before, ApplicabilityState.APPLICABLE, True),
                                          (after, ApplicabilityState.EXPIRED, False)):
            (evaluation,) = made.evaluations
            self.assertEqual((evaluation.status, evaluation.group_states[free], evaluation.group_states[paid]),
                             (CurrentStatus(True, None, ()), state, ApplicabilityState.NO_DECLARED_RESTRICTION))
            self.assertEqual([(item.group_index, item.current_discoverable) for item in made.free_discoveries],
                             [(free, discoverable)])
        self.assertEqual([item.free for item in before.deal_candidates],
                         [(DealFree(free, FreeDealReason.FREE_QUALIFIED),)])       # a window caps the assurance
        self.assertEqual(after.deal_candidates, ())                        # the offer is current; the claim is not

    def test_fd17_a_qualified_free_deal_resolves_to_its_warnings(self):
        made = report({"fictional": (snap(1, {"a": row(g("0", "0"), limit="1000")}),)})
        (candidate,) = made.deal_candidates
        (free,) = candidate.free
        self.assertIs(free.reason, FreeDealReason.FREE_QUALIFIED)
        (found,) = [item for item in made.free_assessments
                    if (item.offer_id, item.occurrence_index, item.group_index)
                    == (candidate.offer_id, candidate.occurrence_index, free.group_index)]
        self.assertIs(found.assurance, FreeAssurance.QUALIFIED)
        self.assertEqual([(item.code, item.depends_on, item.cap) for item in found.warnings],
                         [(FreeWarningCode.USAGE_LIMITED, ("$.usage_limits[0]",), FreeAssurance.QUALIFIED)])
        (limit,) = named(made, "a").occurrences[candidate.occurrence_index].state.usage_limits
        self.assertEqual((limit.metric, limit.limit, limit.period),
                         ("requests", known(Decimal("1000")), known("day")))

    def test_fd10_pr9_cheaper_inference_v1_zero_rates_through_the_report(self):
        """FD-10 and PR-9 in the report that production code makes from stored Cheaper Inference v1 rows:
        zero base rates are FREE, POSSIBLE and PARTIAL_ZERO_RATE_ONLY under the accepted scope code, and
        a row with ``available_until: null`` keeps that assessment while it is not discoverable now."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        connection = storage.open_database(os.path.join(directory.name, "a.sqlite"))
        self.addCleanup(connection.close)
        models = [dict(id="paid", model_type="text", input_per_million="1", output_per_million="2",
                       discount_percent="0"),
                  dict(id="free", model_type="text", input_per_million="0", output_per_million="0",
                       discount_percent="0"),
                  dict(id="half", model_type="text", input_per_million="0", output_per_million="2",
                       discount_percent="0"),
                  dict(id="open", model_type="text", input_per_million="0", output_per_million="0",
                       discount_percent="0", available_until=None)]
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
        parsed = legacy.parse_catalog(json.dumps({"models": models}), observed_at=T0, source=source)
        self.assertEqual((parsed.accepted, len(parsed.observations)), (True, 4))
        storage.write_snapshot(connection, provider=legacy.STREAM_ID, started_at=T0, completed_at=T0, source=source,
                               observations=parsed.observations)
        made = read_offers(connection, providers=(legacy.STREAM_ID,), now=T0 + HOUR)
        self.assertEqual(made.manifest, POLICY_MANIFEST)
        ids = {offer.offer_key.exact_provider_catalog_id: offer.offer_id for offer in made.offers}
        self.assertEqual(sorted(ids), ["free", "half", "open", "paid"])
        about = lambda records, name: [item for item in records if item.offer_id == ids[name]]
        for name in ("paid", "half"):                                              # one zero rate is not FREE
            self.assertEqual(([item.kind for item in about(made.classifications, name)],
                              about(made.free_assessments, name), about(made.free_discoveries, name)),
                             ([K.NORMAL_LIST], [], []))
        scope = BillingScope("ci_v1_advertised_base_token_rates", None, False)
        self.assertEqual(scope, BillingScope(ci_v1.PARTIAL_RATE_SCOPE_CODE, ci_v1.BILLING_SCOPE_ROOT,
                                             ci_v1.BILLING_SCOPE_COMPLETE))
        for name in ("free", "open"):
            with self.subTest(row=name):
                self.assertEqual([(item.kind, item.occurrence_index, item.group_index)
                                  for item in about(made.classifications, name)],
                                 [(K.NORMAL_LIST, 0, 0), (K.FREE, 0, 0)])
                (found,) = about(made.free_assessments, name)                      # the assessment is kept
                self.assertEqual((found.occurrence_index, found.group_index, found.assurance, found.asserted_scope),
                                 (0, 0, FreeAssurance.POSSIBLE, scope))
                self.assertEqual([item.code for item in found.warnings],
                                 [FreeWarningCode.ADDITIONAL_CHARGES_UNRESOLVED, FreeWarningCode.USAGE_LIMIT_UNKNOWN,
                                  FreeWarningCode.PARTIAL_ZERO_RATE_ONLY])
                (partial,) = [item for item in found.warnings
                              if item.code is FreeWarningCode.PARTIAL_ZERO_RATE_ONLY]
                self.assertEqual((partial.scope_code, partial.dimensions, partial.cap),
                                 ("ci_v1_advertised_base_token_rates", (IN, OUT), FreeAssurance.POSSIBLE))
                (free_kind,) = [item for item in about(made.classifications, name) if item.kind is K.FREE]
                self.assertEqual(free_kind.justification, found.justification)
        (current,), (withheld,) = about(made.free_discoveries, "free"), about(made.free_discoveries, "open")
        self.assertEqual((current.applicability_at_now, current.current_discoverable),
                         (ApplicabilityState.NO_DECLARED_RESTRICTION, True))
        self.assertEqual((withheld.applicability_at_now, withheld.current_discoverable),       # PR-9
                         (ApplicabilityState.RESTRICTION_UNRESOLVED, False))
        (state,) = [offer.occurrences[0].state for offer in made.offers if offer.offer_id == ids["open"]]
        self.assertEqual(state.price_groups[0].applicability.time_restriction, TimeRestriction.unresolved(
            "$.available_until", "available_until_null_semantics_unestablished"))
        self.assertIn("$.price_groups[0].applicability.time_restriction",
                      about(made.free_assessments, "open")[0].unresolved)
        (evaluation,) = about(made.evaluations, "open")
        self.assertEqual((evaluation.status.current, evaluation.status.all_reasons, evaluation.group_states),
                         (False, (NotCurrentReason.RESTRICTION_UNRESOLVED,),
                          (ApplicabilityState.RESTRICTION_UNRESOLVED,)))
        self.assertEqual(made.deal_candidates, ())                                 # POSSIBLE is never a deal

    def test_fd20_cheaper_inference_v2_has_no_free_assessment(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        connection = storage.open_database(os.path.join(directory.name, "a.sqlite"))
        self.addCleanup(connection.close)
        text = (TESTS / "fixtures" / "cheaper_inference_public_catalog_g1b_live_01.json").read_text(encoding="utf-8")
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.SOURCE_METADATA))
        parsed = legacy.parse_catalog(text, observed_at=T0, source=source)
        self.assertEqual((parsed.accepted, len(parsed.observations)), (True, 97))
        storage.write_snapshot(connection, provider=legacy.STREAM_ID, started_at=T0, completed_at=T0, source=source,
                               observations=parsed.observations)
        made = read_offers(connection, providers=(legacy.STREAM_ID,), now=T0)
        self.assertEqual(len(made.reductions[0].snapshots[0].observations), 97)
        self.assertEqual((made.offers, made.free_assessments, made.zero_rate_facts, made.classifications,
                          made.free_discoveries, made.deal_candidates), ((),) * 6)


# ---------------------------------------------------------------------------
# Time through the report (§F; AM-15)

class TimeThroughTheReportTests(unittest.TestCase):
    def test_tp4_stale_evidence_leaves_applicability_unchanged(self):
        history = {"fictional": (snap(1, {"a": row(g("2", "6", end=100))}),)}       # a window that stays open
        seen = T0 + HOUR
        (fresh,), (stale,) = (report(history, now=at).evaluations for at in (seen, seen + 24 * HOUR))
        self.assertEqual((fresh.freshness.state, fresh.group_states, fresh.status),
                         (FreshnessState.FRESH, (ApplicabilityState.APPLICABLE,), CurrentStatus(True, None, ())))
        self.assertEqual((stale.freshness.state, stale.group_states, stale.status),
                         (FreshnessState.STALE, (ApplicabilityState.APPLICABLE,),
                          CurrentStatus(False, NotCurrentReason.STALE, (NotCurrentReason.STALE,))))


# ---------------------------------------------------------------------------
# Rows that ask for no new assertion

class RecordedRowsTests(unittest.TestCase):
    def test_gb4_the_static_boundary_tests_are_unchanged(self):
        source = (TESTS / "test_provider_contracts.py").read_text(encoding="utf-8")
        (found,) = [node for node in ast.parse(source).body
                    if isinstance(node, ast.ClassDef) and node.name == "StaticBoundaryTests"]
        self.assertEqual(hashlib.sha256(ast.get_source_segment(source, found).encode("utf-8")).hexdigest(),
                         "e131890d0e4c497e710062cdc68e30a418be722cecfb18f9f7cfe243c0ce5c66")

    def test_gb1_no_curated_loader_rules_file_or_schedule_engine(self):
        """GB-1, beyond the two type names the boundary test forbids: the offers package holds Python
        modules only, hidden files included, defines nothing named for a curated loader, an equivalence
        rule or a schedule engine, and never reads a file or runs text as code. The only names passed
        over are ``__pycache__`` folders and ``.DS_Store``, which macOS writes by itself; the boundary
        tests named beside this one allow no import that could read either."""
        files = sorted(path for path in OFFERS.rglob("*") if not path.is_dir() and "__pycache__" not in path.parts
                       and path.name != ".DS_Store")
        self.assertGreaterEqual(len(files), 18)
        self.assertEqual([path.relative_to(OFFERS).as_posix() for path in files
                          if path.suffix != ".py" or path.is_symlink() or not path.is_file()
                          or any(part.startswith(".") for part in path.relative_to(OFFERS).parts)], [])
        forbidden = re.compile(r"curat|equivalen|loader|engine|rrule|cron|recurrence|schedule", re.IGNORECASE)
        for path in files:
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                with self.subTest(module=path.name):
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
                        self.assertIsNone(forbidden.search(node.name), node.name)
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                        self.assertNotIn(node.func.id, {"open", "exec", "eval", "compile", "__import__"})
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        self.assertNotIn(node.func.attr, {"read_text", "read_bytes", "load", "loads"})

    def test_pf6_transport_text_is_not_retained(self):
        names = lambda kind: [field.name for field in dataclasses.fields(kind)]
        self.assertEqual(names(SnapshotRecord), ["id", "provider", "started_at", "completed_at", "source"])
        self.assertEqual(names(SourceMetadata), ["location", "metadata"])
        self.assertEqual(names(ObservationRecord), ["snapshot_id", "offering_id", "observed_at", "input_per_million",
                                                    "output_per_million", "conditions", "source_record",
                                                    "advertised_quote"])
        frame = snap(1, {"a": row()})
        self.assertIs(type(frame.observations[0].source_record), dict)


# ---------------------------------------------------------------------------
# The reconciled matrix (Revision 2 §I as amended by Normative Amendment 1 §3)

# For every ID of the matrix, the tests that prove it, as "module.Class.test", where the module is
# named without its "test_offer_" prefix. The matrix removed FR-1 to FR-4, which FD-1 to FD-20 replace.
MATRIX = {
    "CS-1": (
        "compare.ComponentComparisonTests.test_cs1_known_values_are_directly_comparable_and_oriented",
    ),
    "CS-2": (
        "compare.SavingsQualificationTests.test_cs2_cs12_cs13_unknown_values_block_only_positive_claims",
        "acceptance.SavingsThroughTheReportTests.test_cs2_cs7_cs12_cs13_unknown_values_block_positive_claims",
    ),
    "CS-3": (
        "compare.ComponentComparisonTests.test_cs3_a_charge_possible_field_is_an_assumption_only",
        "compare.SavingsQualificationTests.test_cs3_an_unresolved_possible_charge_blocks_savings",
        "acceptance.SavingsThroughTheReportTests.test_cs3_a_policy_rule_classes_a_request_fee_as_a_possible_charge",
    ),
    "CS-3b": (
        "compare.ComponentComparisonTests.test_cs4_cs3b_a_terms_possible_field_blocks_the_comparison",
    ),
    "CS-4": (
        "compare.ComponentComparisonTests.test_cs4_cs3b_a_terms_possible_field_blocks_the_comparison",
    ),
    "CS-5": (
        "compare.ComponentComparisonTests.test_cs5_known_stated_differences_are_conditions",
    ),
    "CS-6": (
        "classify.ClassificationTests.test_cs6_batch_and_service_tier_are_read_from_the_group",
        "compare.SavingsQualificationTests.test_cs6_the_counterpart_must_be_established",
        "acceptance.SavingsThroughTheReportTests.test_cs6_a_batch_price_without_an_established_counterpart",
    ),
    "CS-7": (
        "compare.SavingsQualificationTests.test_cs7_a_known_higher_component_disqualifies",
        "acceptance.SavingsThroughTheReportTests.test_cs2_cs7_cs12_cs13_unknown_values_block_positive_claims",
    ),
    "CS-8": (
        "compare.ComponentComparisonTests.test_cs8_a_hard_incompatibility_wins_and_every_reason_is_kept",
    ),
    "CS-9": (
        "compare.ComponentComparisonTests.test_cs9_hard_incompatibilities",
    ),
    "CS-10": (
        "compare.ComponentComparisonTests.test_cs10_percentage_statuses_are_kept",
    ),
    "CS-11": (
        "compare.ComponentComparisonTests.test_cs11_a_recurring_window_is_not_evaluated",
        "compare.SavingsQualificationTests.test_time_window_savings_and_cs11",
    ),
    "CS-12": (
        "compare.SavingsQualificationTests.test_cs2_cs12_cs13_unknown_values_block_only_positive_claims",
        "acceptance.SavingsThroughTheReportTests.test_cs2_cs7_cs12_cs13_unknown_values_block_positive_claims",
    ),
    "CS-13": (
        "compare.SavingsQualificationTests.test_cs2_cs12_cs13_unknown_values_block_only_positive_claims",
        "acceptance.SavingsThroughTheReportTests.test_cs2_cs7_cs12_cs13_unknown_values_block_positive_claims",
        "acceptance.SavingsThroughTheReportTests.test_cs13_the_savings_record_holds_no_wording",
    ),
    "CS-14": (
        "compare.SavingsQualificationTests.test_cs14_an_offer_wide_charge_is_in_scope",
    ),
    "CS-15": (
        "compare.ComponentComparisonTests.test_cs15_a_required_attribute_must_be_known_on_both_sides",
    ),
    "CS-16": (
        "compare.SavingsQualificationTests.test_cs16_a_difference_outside_the_supported_scenarios_never_qualifies",
        "acceptance.SavingsThroughTheReportTests.test_cs16_a_contradictory_condition_cannot_be_stated",
        "acceptance.SavingsThroughTheReportTests.test_cs16_differing_conditions_do_not_qualify_under_production_rules",
    ),
    "CS-17": (
        "compare.ComponentComparisonTests.test_cs17_several_problems_at_once",
        "compare.SavingsQualificationTests.test_cs17_several_problems_at_once",
    ),
    "FD-1": (
        "free.BasisTests.test_fd1_the_whole_scope_known_zero_is_verified",
        "acceptance.FreeThroughTheReportTests.test_fd1_only_the_usage_limit_is_unresolved",
    ),
    "FD-2": (
        "free.LimitTests.test_fd2_a_known_allowance_is_qualified",
    ),
    "FD-3": (
        "free.LimitTests.test_fd3_unknown_limits_do_not_cap",
    ),
    "FD-4": (
        "free.LimitTests.test_fd4_unknown_overage_charges_always_prevent_verified",
    ),
    "FD-5": (
        "free.ChargeWarningTests.test_fd5_uninterpreted_fields_in_scope_make_it_possible",
    ),
    "FD-6": (
        "free.BasisTests.test_fd6_an_unknown_primary_rate_never_supplies_a_zero",
    ),
    "FD-7": (
        "classify.ZeroRateFactTests.test_fd7_a_zero_outside_the_primary_scope_is_still_a_fact",
        "free.BasisTests.test_fd7_a_zero_outside_the_primary_scope_is_no_basis",
    ),
    "FD-8": (
        "classify.ZeroRateFactTests.test_fd8_input_zero_output_not_known",
        "free.BasisTests.test_fd8_input_zero_and_output_unknown",
    ),
    "FD-9": (
        "free.ChargeWarningTests.test_fd9_a_known_charge_is_disclosed_with_its_amount",
    ),
    "FD-10": (
        "free.ChargeWarningTests.test_fd10_an_incomplete_scope_is_partial_zero_rate_only",
        "free.ProductionPolicyTests.test_pr8_cheaper_inference_v1",
        "acceptance.FreeThroughTheReportTests.test_fd10_pr9_cheaper_inference_v1_zero_rates_through_the_report",
    ),
    "FD-11": (
        "free.DiscoveryTests.test_fd11_temporary_free_at_the_end_instant",
        "acceptance.FreeThroughTheReportTests.test_fd11_no_paid_price_is_inferred_when_the_free_window_ends",
    ),
    "FD-12": (
        "free.DiscoveryTests.test_fd12_a_future_window_is_assessed_but_not_discoverable",
    ),
    "FD-13": (
        "free.DiscoveryTests.test_fd13_an_expired_free_group_beside_an_active_paid_group",
        "acceptance.FreeThroughTheReportTests.test_fd13_tp9_an_expired_free_group_beside_a_paid_group_is_no_deal",
    ),
    "FD-14": (
        "free.DiscoveryTests.test_fd14_a_recurring_schedule_is_never_currently_discoverable",
    ),
    "FD-15": (
        "free.TimeAndEligibilityTests.test_fd15_eligibility_restricted",
        "free_records.VocabularyTests.test_fd15_no_record_says_that_a_user_qualifies",
    ),
    "FD-16": (
        "classify.IdentityTests.test_fd16_classifications_come_and_go_without_touching_identity",
        "free.ClassificationAndDealTests.test_fd16_free_never_touches_identity",
    ),
    "FD-17": (
        "free.ClassificationAndDealTests.test_fd17_what_free_contributes_to_a_deal",
        "observed_changes.DealCandidateTests.test_fd17_free_maps_by_assurance",
        "acceptance.FreeThroughTheReportTests.test_fd17_a_qualified_free_deal_resolves_to_its_warnings",
    ),
    "FD-18": (
        "free.DiscoveryTests.test_fd18_stale_evidence_keeps_the_assessment",
    ),
    "FD-19": (
        "classify.ZeroRateFactTests.test_fd19_no_zero_means_no_fact",
        "classify_records.FactRecordTests.test_fd19_a_zero_rate_fact_is_never_vacuous",
    ),
    "FD-20": (
        "free.ProductionPolicyTests.test_fd20_cheaper_inference_v2_has_nothing_to_assess",
        "interpret.CiV2PolicyTests.test_through_the_reducer",
        "interpret.ReadOffersTests.test_pr6_g1b_fixture_is_evidence_only",
        "acceptance.FreeThroughTheReportTests.test_fd20_cheaper_inference_v2_has_no_free_assessment",
    ),
    "GB-1": (
        "boundaries.OffersBoundaryTests.test_no_clock_random_float_or_forbidden_names",
        "boundaries.OffersBoundaryTests.test_only_planned_modules_exist",
        "boundaries.OffersBoundaryTests.test_imports_are_stdlib_offers_or_listed_names",
        "acceptance.RecordedRowsTests.test_gb1_no_curated_loader_rules_file_or_schedule_engine",
    ),
    "GB-2": (
        "compare.ComponentComparisonTests.test_e5_model_scope",
        "acceptance.ModelScopeThroughTheReportTests.test_gb2_no_claim_across_sellers",
        "acceptance.ModelScopeThroughTheReportTests.test_gb2_no_claim_between_a_model_and_its_free_variant",
    ),
    "GB-3": (
        "boundaries.OffersBoundaryTests.test_nothing_outside_offers_imports_offers",
    ),
    "GB-4": (
        "acceptance.RecordedRowsTests.test_gb4_the_static_boundary_tests_are_unchanged",
    ),
    "HI-1": (
        "reduce.HistoryTests.test_hi1_a_b_a",
        "reduce.UnchangedRowTests.test_only_the_previous_snapshot_is_remembered",
    ),
    "HI-2": (
        "reduce.HistoryTests.test_hi2_unchanged_scans_extend_one_occurrence",
    ),
    "HI-3": (
        "input_digest.InputDigestSensitivityTests.test_pf2_hi3_empty_snapshot_appended",
        "input_digest.StoredHistoryTests.test_hi3_empty_snapshot_appended_through_storage",
        "interpret.ReportTests.test_hi3_hi4_latest_snapshot_at_now",
        "reduce.HistoryTests.test_hi3_is10_recognized_empty_snapshot_is_absence",
    ),
    "HI-4": (
        "interpret.ReportTests.test_hi3_hi4_latest_snapshot_at_now",
        "reduce.HistoryTests.test_hi4_unsupported_snapshot_is_a_barrier_without_fallback",
    ),
    "HI-5": (
        "reduce.HistoryTests.test_hi5_return_starts_a_new_presence_episode",
    ),
    "HI-6": (
        "reduce.HistoryTests.test_hi6_time_order_reset",
    ),
    "IS-1": (
        "openrouter.RowConsistencyTests.test_is1_each_column_is_compared",
        "openrouter.HistoryTests.test_is1_one_inconsistent_row_does_not_stop_the_others",
    ),
    "IS-2": (
        "openrouter.RowConsistencyTests.test_is2_a_malformed_raw_value_stored_as_none_is_consistent",
    ),
    "IS-3": (
        "openrouter.HistoryTests.test_is3_total_count_is_checked_before_any_row",
        "registry.RecognitionTests.test_is3_total_count_invalid",
        "registry.RecognitionTests.test_is3_total_count_mismatch",
    ),
    "IS-4": (
        "openrouter.HistoryTests.test_is4_no_fallback_to_an_older_valid_occurrence",
        "interpret.ReportTests.test_report_fields",
    ),
    "IS-5": (
        "reduce.HistoryTests.test_is5_defective_row_suppresses_its_whole_family",
    ),
    "IS-6": (
        "interpret.ReadOffersTests.test_is6_storage_errors_propagate_unchanged",
    ),
    "IS-7": (
        "registry.RecognitionTests.test_recognition_order",
    ),
    "IS-8": (
        "openrouter.RowConsistencyTests.test_is8_the_one_row_text_is_never_compared_with_total_count",
    ),
    "IS-9": (
        "reduce.HistoryTests.test_is9_unsupported_empty_snapshot_is_not_absence",
        "registry.RecognitionTests.test_unsupported_source_never_reads_the_count",
    ),
    "IS-10": (
        "reduce.HistoryTests.test_hi3_is10_recognized_empty_snapshot_is_absence",
        "registry.RecognitionTests.test_empty_snapshots",
    ),
    "IS-11": (
        "reduce.HistoryTests.test_is11_inconsistent_empty_snapshot_is_not_absence",
        "reduce.SnapshotTests.test_unsupported_and_inconsistent_snapshots_suppress_every_row",
        "registry.RecognitionTests.test_empty_snapshots",
    ),
    "IS-12": (
        "openrouter.SameJsonTests.test_is12_numbers_compare_by_decimal_value",
        "openrouter.RowConsistencyTests.test_is12_a_retained_decimal_zero_equals_the_parsers_int_zero",
    ),
    "IS-13": (
        "openrouter.SameJsonTests.test_is13_categories_never_mix",
        "openrouter.RowConsistencyTests.test_unsupported_pricing_is_compared_by_category",
    ),
    "OI-1": (
        "reduce.HistoryTests.test_hi2_unchanged_scans_extend_one_occurrence",
    ),
    "OI-2": (
        "observed_changes.ObservedChangeTests.test_oi2_a_decrease_joins_two_occurrences_of_one_offer",
        "reduce.HistoryTests.test_hi1_a_b_a",
    ),
    "OI-3": (
        "classify.IdentityTests.test_oi3_a_promotion_reference_changes",
        "acceptance.IdentityThroughTheReducerTests.test_oi3_to_oi6_changed_terms_are_a_new_occurrence_of_one_offer",
    ),
    "OI-4": (
        "classify.IdentityTests.test_oi4_campaign_dates_change",
        "acceptance.IdentityThroughTheReducerTests.test_oi3_to_oi6_changed_terms_are_a_new_occurrence_of_one_offer",
    ),
    "OI-5": (
        "classify.IdentityTests.test_oi5_oi6_context_band_and_eligibility_change",
        "acceptance.IdentityThroughTheReducerTests.test_oi3_to_oi6_changed_terms_are_a_new_occurrence_of_one_offer",
    ),
    "OI-6": (
        "classify.IdentityTests.test_oi5_oi6_context_band_and_eligibility_change",
        "acceptance.IdentityThroughTheReducerTests.test_oi3_to_oi6_changed_terms_are_a_new_occurrence_of_one_offer",
    ),
    "OI-7": (
        "identity.OfferIdGoldenTests.test_discriminators_split_identity",
        "reduce.HistoryTests.test_is5_defective_row_suppresses_its_whole_family",
    ),
    "OI-8": (
        "classify.UnresolvedProgramTests.test_oi8_an_unestablished_program_is_reported_and_never_splits_the_offer",
        "classify.ClassificationTests.test_promotion_needs_an_established_promotion_reference",
        "compare.SavingsQualificationTests.test_discount_and_promotion_savings",
        "acceptance.IdentityThroughTheReducerTests.test_oi8_an_unestablished_program_merges_no_price",
    ),
    "OI-9": (
        "identity.OfferIdentityRuleTests.test_key_has_no_policy_snapshot_time_or_rule_fields",
        "identity.OfferIdGoldenTests.test_golden_ids",
        "acceptance.IdentityThroughTheReducerTests.test_oi9_oi12_identity_ignores_policy_version_and_product_rule",
    ),
    "OI-10": (
        "identity.OfferIdentityRuleTests.test_key_has_no_policy_snapshot_time_or_rule_fields",
        "acceptance.IdentityThroughTheReducerTests.test_oi10_oi12_pf14_identity_ignores_snapshots_times_and_rules",
    ),
    "OI-11": (
        "identity.OfferIdentityRuleTests.test_missing_discriminator_is_null_not_a_default",
    ),
    "OI-12": (
        "identity.OfferIdentityRuleTests.test_key_has_no_policy_snapshot_time_or_rule_fields",
        "acceptance.IdentityThroughTheReducerTests.test_oi10_oi12_pf14_identity_ignores_snapshots_times_and_rules",
        "acceptance.IdentityThroughTheReducerTests.test_oi9_oi12_identity_ignores_policy_version_and_product_rule",
    ),
    "OI-13": (
        "reduce.SnapshotTests.test_oi13_emitted_discriminators_are_checked",
        "registry.DeclarationTests.test_oi13_discriminator_output_needs_a_contract",
        "registry.EmissionTests.test_oi13_outside_the_mapping_propagates",
    ),
    "OI-14": (
        "boundaries.OffersBoundaryTests.test_oi14_no_emission_contract_is_declared_in_production_code",
        "registry.ProductionManifestTests.test_policies_and_oi14_zero_emission_contracts",
    ),
    "PF-1": (
        "report.OccurrenceFactTests.test_pf1_every_derived_fact_rests_on_a_row_that_was_read",
        "acceptance.ProvenanceThroughTheReportTests.test_pf1_every_derived_fact_resolves_to_rows_that_were_read",
        "acceptance.ProvenanceThroughTheReportTests.test_pf1_production_fixture",
        "ci_v1.PolicyRowTests.test_evidence_and_provenance",
    ),
    "PF-2": (
        "input_digest.InputDigestSensitivityTests.test_pf2_hi3_empty_snapshot_appended",
    ),
    "PF-3": (
        "input_digest.InputDigestSensitivityTests.test_pf3_normalized_column_changed_raw_unchanged",
    ),
    "PF-4": (
        "input_digest.InputDigestSensitivityTests.test_pf4_snapshot_envelope_changed",
    ),
    "PF-5": (
        "interpret.ReportTests.test_pf5_arrangement_and_decimal_context",
        "reduce.HistoryTests.test_pf5_ambient_decimal_context",
    ),
    "PF-6": (
        "acceptance.RecordedRowsTests.test_pf6_transport_text_is_not_retained",
    ),
    "PF-7": (
        "registry.ManifestDigestTests.test_pf7_any_manifest_change_changes_the_digest",
    ),
    "PF-8": (
        "input_digest.InputDigestSensitivityTests.test_pf8_to_pf11_types_are_preserved",
        "canonical.TagTests.test_distinguished_pairs",
        "identity.ContentDigestTests.test_zero_string_vs_zero_number_in_uninterpreted_value",
        "identity.ContentDigestTests.test_golden",
        "acceptance.IdentityThroughTheReducerTests.test_pf8_a_number_and_its_text_are_different_content",
        "acceptance.IdentityThroughTheReducerTests.test_pf8_openrouter_keeps_an_extra_pricing_field_as_read",
        "acceptance.IdentityThroughTheReducerTests."
        "test_pf8_cheaper_inference_v1_keeps_an_unlisted_threshold_key_as_read",
    ),
    "PF-9": (
        "input_digest.InputDigestSensitivityTests.test_pf8_to_pf11_types_are_preserved",
        "canonical.TagTests.test_distinguished_pairs",
        "identity.ContentDigestTests.test_other_distinguished_pairs",
    ),
    "PF-10": (
        "input_digest.InputDigestSensitivityTests.test_pf8_to_pf11_types_are_preserved",
        "canonical.TagTests.test_distinguished_pairs",
        "identity.ContentDigestTests.test_other_distinguished_pairs",
    ),
    "PF-11": (
        "input_digest.InputDigestSensitivityTests.test_pf8_to_pf11_types_are_preserved",
        "canonical.TagTests.test_distinguished_pairs",
        "identity.ContentDigestTests.test_other_distinguished_pairs",
    ),
    "PF-12": (
        "input_digest.InputDigestGoldenTests.test_no_providers_and_empty_history",
        "input_digest.StoredHistoryTests.test_requested_provider_with_no_history",
        "interpret.ReadOffersTests.test_equals_the_pure_entry_point_and_is_repeatable",
    ),
    "PF-13": (
        "input_digest.InputDigestOrderTests.test_pf13_provider_order",
    ),
    "PF-14": (
        "identity.ContentDigestTests.test_same_content_at_other_time_snapshot_policy_rule",
        "identity.ContentDigestTests.test_declared_validity_boundary_changes_digest",
        "acceptance.IdentityThroughTheReducerTests.test_oi10_oi12_pf14_identity_ignores_snapshots_times_and_rules",
    ),
    "PF-15": (
        "interpret.ReportTests.test_pf15_same_inputs_at_another_now",
        "interpret.ReadOffersTests.test_equals_the_pure_entry_point_and_is_repeatable",
    ),
    "PR-1": (
        "classify.ProductionPolicyTests.test_pr1_openrouter_fixture",
        "free.ProductionPolicyTests.test_pr1_openrouter_fixture",
        "openrouter.ProjectionTests.test_pr1_outcomes_and_amount_states",
        "openrouter.EntryPointTests.test_pr1_fixture_through_storage",
        "openrouter.ProjectionTests.test_every_other_pricing_key_is_uninterpreted_terms_possible",
    ),
    "PR-2": (
        "ci_v1.LegacyProjectionTests.test_pr2_changes_equal_the_deduplicated_legacy_prefix_events",
    ),
    "PR-3": (
        "ci_v1.HistoryTests.test_pr3_a_row_without_a_quote_is_a_barrier",
        "ci_v1.HistoryTests.test_pr3_pr5_a_v2_snapshot_is_a_barrier",
    ),
    "PR-4": (
        "ci_v1.HistoryTests.test_pr4_a_fresh_latest_v1_offer_can_be_current",
    ),
    "PR-5": (
        "ci_v1.HistoryTests.test_pr3_pr5_a_v2_snapshot_is_a_barrier",
    ),
    "PR-6": (
        "interpret.ReadOffersTests.test_pr6_g1b_fixture_is_evidence_only",
        "interpret.CiV2PolicyTests.test_through_the_reducer",
    ),
    "PR-7": (
        "ci_v1.PolicyRowTests.test_pr7_discount_and_reference_fields_stay_uninterpreted",
        "classify.ClassificationTests.test_pr7_uninterpreted_fields_never_classify",
        "classify.ProductionPolicyTests.test_pr7_cheaper_inference_v1",
    ),
    "PR-8": (
        "free.ProductionPolicyTests.test_pr8_cheaper_inference_v1",
    ),
    "PR-9": (
        "ci_v1.PolicyRowTests.test_pr9_pr10_available_until",
        "ci_v1.HistoryTests.test_pr9_an_unresolved_available_until_is_not_current",
        "free.ProductionPolicyTests.test_pr8_cheaper_inference_v1",
        "acceptance.FreeThroughTheReportTests.test_fd10_pr9_cheaper_inference_v1_zero_rates_through_the_report",
    ),
    "PR-10": (
        "ci_v1.PolicyRowTests.test_pr9_pr10_available_until",
    ),
    "PR-11": (
        "ci_v1.LegacyProjectionTests.test_pr11_one_change_per_decrease_and_its_life_advances",
    ),
    "PR-12": (
        "ci_v1.LegacyProjectionTests.test_pr12_what_clears_an_event",
    ),
    "PR-13": (
        "ci_v1.LegacyProjectionTests.test_pr13_every_frame_reaches_the_legacy_analysis_unfiltered",
    ),
    "PR-14": (
        "ci_v1.EntryPointTests.test_pr14_changes_do_not_depend_on_now",
    ),
    "PR-15": (
        "ci_v1.EntryPointTests.test_pr15_legacy_presence_is_not_current_status",
    ),
    "TP-1": (
        "temporal.RestrictionTests.test_tp1_no_restriction_vs_unresolved_boundaries",
    ),
    "TP-2": (
        "temporal.RestrictionTests.test_tp2_both_bounds",
    ),
    "TP-3": (
        "interpret.EvaluationTests.test_tp3_tp6_freshness_runs_from_the_latest_successful_observation",
        "temporal.FreshnessTests.test_tp3_feed_deadline",
    ),
    "TP-4": (
        "temporal.StatusTests.test_tp4_stale_but_applicable",
        "interpret.EvaluationTests.test_tp3_tp6_freshness_runs_from_the_latest_successful_observation",
        "acceptance.TimeThroughTheReportTests.test_tp4_stale_evidence_leaves_applicability_unchanged",
    ),
    "TP-5": (
        "temporal.FreshnessTests.test_tp5_feed_is_never_capped",
        "temporal.FreshnessTests.test_tp5_curated_caps",
    ),
    "TP-6": (
        "interpret.EvaluationTests.test_tp3_tp6_freshness_runs_from_the_latest_successful_observation",
        "temporal.FreshnessTests.test_tp6_deadline_does_not_move_with_now",
    ),
    "TP-7": (
        "interpret.ReportTests.test_tp7_now",
        "interpret.ReadOffersTests.test_tp7_and_caller_errors",
        "temporal.RequireNowTests.test_tp7",
    ),
    "TP-8": (
        "temporal.RestrictionTests.test_tp8_start_only",
        "classify.ClassificationTests.test_time_limited_needs_a_known_end",
    ),
    "TP-9": (
        "temporal.StatusTests.test_tp9_expired_group_plus_active_group",
        "interpret.EvaluationTests.test_group_applicability_is_per_group",
        "free.DiscoveryTests.test_fd13_an_expired_free_group_beside_an_active_paid_group",
        "observed_changes.DealCandidateTests.test_a_decrease_of_a_group_that_does_not_apply_now_gives_nothing",
        "acceptance.FreeThroughTheReportTests.test_fd13_tp9_an_expired_free_group_beside_a_paid_group_is_no_deal",
    ),
    "TP-10": (
        "temporal.StatusTests.test_tp10_stale_and_expired_both_kept",
        "interpret.EvaluationTests.test_group_applicability_is_per_group",
    ),
    "TP-11": (
        "temporal.StatusTests.test_tp11_priority_is_enum_order",
    ),
}

# For every group of the matrix, tests that prove rows of it through an entry point, from stored or
# framed history to the finished report.
THROUGH_THE_REPORT = {
    "CS": (
        "acceptance.SavingsThroughTheReportTests.test_cs2_cs7_cs12_cs13_unknown_values_block_positive_claims",
        "acceptance.SavingsThroughTheReportTests.test_cs6_a_batch_price_without_an_established_counterpart",
        "acceptance.SavingsThroughTheReportTests.test_cs3_a_policy_rule_classes_a_request_fee_as_a_possible_charge",
        "report.SavingsCheckTests.test_a_classified_group_is_checked_against_each_group_without_that_classification",
        "report.DiscoveryAndDealTests.test_a_qualified_saving_is_a_deal_candidate",
    ),
    "FD": (
        "report.ProductionTests.test_openrouter_fixture",
        "report.DiscoveryAndDealTests.test_a_verified_free_group_is_a_deal_candidate",
        "report.DiscoveryAndDealTests.test_facts_at_now_follow_the_evaluation",
        "free.ProductionPolicyTests.test_fd20_cheaper_inference_v2_has_nothing_to_assess",
        "acceptance.FreeThroughTheReportTests.test_fd11_no_paid_price_is_inferred_when_the_free_window_ends",
        "acceptance.FreeThroughTheReportTests.test_fd17_a_qualified_free_deal_resolves_to_its_warnings",
        "acceptance.FreeThroughTheReportTests.test_fd20_cheaper_inference_v2_has_no_free_assessment",
    ),
    "GB": (
        "acceptance.ModelScopeThroughTheReportTests.test_gb2_no_claim_across_sellers",
        "acceptance.ModelScopeThroughTheReportTests.test_gb2_no_claim_between_a_model_and_its_free_variant",
    ),
    "HI": (
        "interpret.ReportTests.test_hi3_hi4_latest_snapshot_at_now",
    ),
    "IS": (
        "openrouter.HistoryTests.test_is4_no_fallback_to_an_older_valid_occurrence",
        "interpret.ReadOffersTests.test_is6_storage_errors_propagate_unchanged",
    ),
    "OI": (
        "acceptance.IdentityThroughTheReducerTests.test_oi3_to_oi6_changed_terms_are_a_new_occurrence_of_one_offer",
        "acceptance.IdentityThroughTheReducerTests.test_oi10_oi12_pf14_identity_ignores_snapshots_times_and_rules",
    ),
    "PF": (
        "acceptance.ProvenanceThroughTheReportTests.test_pf1_every_derived_fact_resolves_to_rows_that_were_read",
        "acceptance.ProvenanceThroughTheReportTests.test_pf1_production_fixture",
        "interpret.ReportTests.test_pf15_same_inputs_at_another_now",
    ),
    "PR": (
        "report.ProductionTests.test_cheaper_inference_v1",
        "interpret.ReadOffersTests.test_pr6_g1b_fixture_is_evidence_only",
    ),
    "TP": (
        "interpret.ReportTests.test_tp7_now",
        "acceptance.TimeThroughTheReportTests.test_tp4_stale_evidence_leaves_applicability_unchanged",
    ),
}
MINIMUM = {"CS": 2, "FD": 2, "GB": 2}                  # the groups a user sees first; every other group, 1
ENTRY_POINT = re.compile(r"\b(report|interpret_with|interpret_frames|read_offers|batch_check)\(")
ROW = re.compile(r"^\|\s*\**((?:CS|FD|GB|HI|IS|OI|PF|PR|TP|FR)[\u2011-]\d+[a-z]?)\**\s*\|")


def section(name, start, end):
    """The lines of a specification document from the heading ``start`` up to the heading ``end``."""
    lines = (DOCS / name).read_text(encoding="utf-8").split("\n")
    return lines[lines.index(start):lines.index(end)]


def matrix_ids():
    """The IDs of the reconciled matrix, read from the two specification documents."""
    lines = (section("gate-1b-revision-2.md", "## I. Test and acceptance matrix",
                     "## J. Risks and unresolved decisions")
             + section("gate-1b-normative-amendment-1.md", "## 3. Reconciled test matrix",
                       "## 4. Implementation-sequence amendments"))
    found = {match.group(1).replace("\u2011", "-") for match in map(ROW.match, lines) if match}
    return {name for name in found if not name.startswith("FR-")}


def test_sources():
    """The source of every test of the offers layer, by "module.Class.test"; a module is named without
    its "test_offer_" prefix."""
    found = {}
    for path in sorted(TESTS.glob("test_offer_*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.parse(source).body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name.startswith("test_"):
                        found[f"{path.stem[11:]}.{node.name}.{item.name}"] = ast.get_source_segment(source, item)
    return found


class TraceabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = test_sources()

    def test_the_table_holds_exactly_the_ids_of_the_matrix(self):
        ids = matrix_ids()
        self.assertEqual(len(ids), 116)
        self.assertEqual(set(MATRIX), ids)
        self.assertEqual({name.split("-")[0] for name in ids}, set(THROUGH_THE_REPORT))

    def test_every_id_names_tests_that_exist(self):
        for name, tests in MATRIX.items():
            with self.subTest(id=name):
                self.assertTrue(tests)
                self.assertEqual(len(set(tests)), len(tests))
                self.assertEqual([test for test in tests if test not in self.sources], [])

    def test_every_group_is_proven_through_the_report(self):
        for group, tests in THROUGH_THE_REPORT.items():
            with self.subTest(group=group):
                self.assertGreaterEqual(len(set(tests)), MINIMUM.get(group, 1))
                for test in tests:
                    self.assertTrue(test in self.sources, test)
                    self.assertTrue(ENTRY_POINT.search(self.sources[test]), test)

    def test_every_test_of_this_file_is_named_in_the_table(self):
        named_here = {test for tests in MATRIX.values() for test in tests if test.startswith("acceptance.")}
        mine = {test for test in self.sources if test.startswith("acceptance.")
                and ".TraceabilityTests." not in test}
        self.assertEqual(named_here, mine)
        self.assertEqual(len(mine), 27)


if __name__ == "__main__":
    unittest.main()
