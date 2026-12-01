"""Gate 1b U6e: derived facts in the report, the production manifest's classification rules and the
two result digests (Revision 2 §C.15, §D.3, §E.1, §E.3, §E.7; AM-1 §2, §5; AM-8 §4–§5; AM-10; AM-16)."""

import dataclasses
import json
import random
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers import changes_ci_v1, classify, interpret
from model_price_watcher.offers.canonical import digest, encode_tagged, tag
from model_price_watcher.offers.changes import deal_candidate, observed_changes, project_observed
from model_price_watcher.offers.classify import classify_occurrence, unresolved_program_facts, zero_rate_facts
from model_price_watcher.offers.compare import GroupSubject, compare_offer_component, qualify_savings, uniform_rules
from model_price_watcher.offers.free import RULE_FREE, FreeRules, assess_free, free_classification, free_discovery
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.interpret import (
    InterpretationReport, PolicyRules, evaluate_offer, evaluation_digest, evaluation_tree, interpret_frames,
    interpret_with, production_policies, production_projections, production_rules, semantic_digest, semantic_tree,
)
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingScope, BillingUnit, ChangeAggregate, ClassificationKind, CommercialRole,
    ComparisonCondition, ComparisonReason, DealCandidate, DealFree, DealSaving, Dimension, DimensionKind,
    EmittedOffer, FreeAssurance, FreeDealReason, FreeDiscovery, FreshnessState, GroupRef, NormalizedObservation,
    ObservationOutcome, OfferKey, Presence, PriceComponent, PriceGroup, ProgramReference, ProgramReferenceKind,
    SavingsOutcome, SavingsQualifier, TimeRestriction, UsageLimit, ZeroRateFact,
)
from model_price_watcher.offers.policies import ci_v1, openrouter
from model_price_watcher.offers.registry import (
    POLICY_MANIFEST, ClassificationRule, Manifest, PolicyDeclaration, PolicyPosture, RegistryError, SourceBinding,
    VariableField, VariableRule, manifest_digest,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, missing,
    not_represented,
)
from model_price_watcher.providers import openrouter as openrouter_parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR, DAY, US = timedelta(hours=1), timedelta(days=1), timedelta(microseconds=1)
URL = "https://fictional.example/models"
K, Q, O = ClassificationKind, SavingsQualifier, SavingsOutcome
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
DIMENSIONS = {"in": IN, "out": OUT, "request": Dimension(DimensionKind.REQUEST, None)}
ROLES = {"list": CommercialRole.LIST, "effective": CommercialRole.EFFECTIVE}
REF_A = PolicyRef("mpw-offers-fictional", 1)
REF_B = PolicyRef("mpw-offers-fictional-b", 1)
REF_E = PolicyRef("mpw-offers-fictional-evidence", 1)
COUNT = (VariableField("total_count", VariableRule.ROW_COUNT),)
EVERY_RULE = classify.RULES + (RULE_FREE,)
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_catalog.json"


def manifest(rules=EVERY_RULE):
    contract = lambda name: (("contract", name),)
    return Manifest(
        (SourceBinding("fictional.api.v1", "fictional", URL, contract("fictional-v1"), COUNT, REF_A),
         SourceBinding("fictional.api.v2", "fictional", URL, contract("fictional-v2"), COUNT, REF_E),
         SourceBinding("fictional.api.v3", "fictional", URL, contract("fictional-v3"), COUNT, REF_B),
         SourceBinding("other.api.v1", "other", URL, contract("fictional-v1"), COUNT, REF_A)),
        (PolicyDeclaration(REF_A, PolicyPosture.INTERPRETING, (), ()),
         PolicyDeclaration(REF_B, PolicyPosture.INTERPRETING, (), ()),
         PolicyDeclaration(REF_E, PolicyPosture.EVIDENCE_ONLY, (), ())), rules)


MANIFEST = manifest()
SCOPE = BillingScope("fictional_pricing_record", "$.pricing", True)
SAVINGS = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS), (),
                        (ComparisonCondition.ROLE_DIFFERS,))
RULES_A = PolicyRules(SAVINGS, FreeRules((IN, OUT), SCOPE, (), (), ()))
RULES_B = PolicyRules(uniform_rules((DimensionKind.REQUEST,), (), ()),
                      FreeRules((DIMENSIONS["request"],), BillingScope("fictional_b", None, False), (), (), ()))
RULES = {REF_A: RULES_A, REF_B: RULES_B}


def g(inp="2", out="6", *, mode=None, tier=None, start=None, end=None, sale=None, request=None):
    """One price group as raw-row data: list rates for input and output (None leaves one out), ``sale``
    as (input, output) effective rates, ``request`` as a per-request list rate, ``start`` and ``end``
    as hours after T0."""
    rates = [["in", "list", inp], ["out", "list", out], ["request", "list", request]]
    if sale is not None:
        rates += [["in", "effective", sale[0]], ["out", "effective", sale[1]]]
    return {"rates": [rate for rate in rates if rate[2] is not None], "mode": mode, "tier": tier,
            "start": start, "end": end}


def row(*groups, programs=(), fields=(), limit=None, defect=False, name=None):
    """A raw row. ``programs`` holds (reference, established) pairs; ``fields`` names uninterpreted
    pricing fields; ``limit`` is a known request allowance."""
    return {"groups": list(groups) or [g()], "programs": [list(item) for item in programs],
            "fields": list(fields), "limit": limit, "defect": defect, "name": name}


def fictional(ref, contract):
    """The row code of a fictional interpreting policy that reads the raw rows made by ``row``."""
    def interpret_row(snapshot, record):
        raw = record.source_record
        evidence = EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, record.offering_id, snapshot.provider,
                               snapshot.source.location, contract, "$", record.observed_at)
        if raw["defect"]:
            return NormalizedObservation(evidence, ref, ObservationOutcome.ROW_INCONSISTENT, "fictional_defect", ())
        provenance = ProvenanceRecord((dataclasses.replace(evidence, field_path="$.pricing"),),
                                      Origin(OriginKind.SOURCE_DECLARED, None), ref, None, "fictional.rate", ())
        groups = []
        for item in raw["groups"]:
            components = tuple(PriceComponent(DIMENSIONS[name], ROLES[role], known(Decimal(amount)), known("USD"),
                                              known(BillingUnit("token", 1000000)), provenance)
                               for name, role, amount in item["rates"])
            start, end = (missing() if hours is None else known(T0 + hours * HOUR)
                          for hours in (item["start"], item["end"]))
            restriction = (TimeRestriction.none() if item["start"] is None and item["end"] is None
                           else TimeRestriction.bounded(start, end, missing()))
            applicability = dataclasses.replace(
                Applicability.unrepresented(), time_restriction=restriction,
                execution_mode=not_represented() if item["mode"] is None else known(item["mode"]),
                service_tier=not_represented() if item["tier"] is None else known(item["tier"]))
            groups.append(PriceGroup(applicability, components))
        programs = tuple(ProgramReference(reference, ProgramReferenceKind.PROMOTION, established, provenance)
                         for reference, established in raw["programs"])
        limits = () if raw["limit"] is None else (
            UsageLimit("requests", known(Decimal(raw["limit"])), known("day"), provenance),)
        fields = tuple(uninterpreted_field("$.pricing." + name, "0", FieldClass.TERMS_POSSIBLE)
                       for name in raw["fields"])
        key = OfferKey(IDENTITY_SCHEME, snapshot.provider, "fictional.api", record.offering_id, None)
        state = build_offer_state(offer_id(key), price_groups=tuple(groups), program_references=programs,
                                  usage_limits=limits, uninterpreted=fields)
        name = missing() if raw["name"] is None else known(raw["name"])
        return NormalizedObservation(evidence, ref, ObservationOutcome.INTERPRETED, None,
                                     (EmittedOffer(key, state, name),))
    return interpret_row


def evidence_only(snapshot, record):
    evidence = EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot.id, record.offering_id, snapshot.provider,
                           snapshot.source.location, "fictional-v2", "$", record.observed_at)
    return NormalizedObservation(evidence, REF_E, ObservationOutcome.EVIDENCE_ONLY, "fictional_unestablished", ())


POLICIES = {REF_A: fictional(REF_A, "fictional-v1"), REF_B: fictional(REF_B, "fictional-v3"),
            REF_E: evidence_only}


def snap(n, rows=None, *, provider="fictional", contract="fictional-v1", observed=None):
    """Snapshot ``n``, completed ``n`` hours after T0, with the raw rows of ``rows`` by offering id."""
    at = T0 + n * HOUR
    seen = at if observed is None else observed
    made = tuple(ObservationRecord(n, name, seen, None, None, {}, dict(raw, id=name), None)
                 for name, raw in (rows or {}).items())
    source = SourceMetadata(URL, {"contract": contract, "total_count": Decimal(len(made))})
    return SnapshotFrame(SnapshotRecord(n, provider, at - timedelta(seconds=5), at, source), made)


def report(*frames, now=None, rules=RULES, manifest=MANIFEST, projections=None, **more):
    """The report of one history of the provider "fictional" (and of ``more`` providers), at its latest
    completion unless ``now`` is given, with the observed changes as the change projection."""
    history = dict({"fictional": tuple(frames)}, **more)
    if now is None:
        now = max(frame.snapshot.completed_at for held in history.values() for frame in held)
    if projections is None:
        projections = {REF_A: project_observed}
    return interpret_with(manifest, POLICIES, history, now=now, projections=projections, rules=rules)


def named(made, name="a"):
    (found,) = [offer for offer in made.offers if offer.offer_key.exact_provider_catalog_id == name]
    return found


def about(items, offer, occurrence=None):
    """The facts of ``items`` about ``offer`` (and one occurrence of it)."""
    return [item for item in items if item.offer_id == offer.offer_id
            and (occurrence is None or item.occurrence_index == occurrence)]


def group_where(offer, mode=None, tier=None, *, occurrence=-1):
    """The stored index of the price group of an occurrence with this execution mode and service tier;
    None is an attribute that is not represented. Price groups are stored in canonical order."""
    found = [(group.applicability.execution_mode.value, group.applicability.service_tier.value)
             for group in offer.occurrences[occurrence].state.price_groups]
    return found.index((mode, tier))


def kinds(made, offer, occurrence):
    return [(item.kind, item.group_index) for item in about(made.classifications, offer, occurrence)]


# ---------------------------------------------------------------------------
# The production manifest and projections (§D.3; AM-1 §5; AM-12 §1)

class DeclarationTests(unittest.TestCase):
    def test_the_production_manifest_holds_every_rule_that_has_code(self):
        self.assertEqual(POLICY_MANIFEST.classification_rules, classify.RULES + (RULE_FREE,))
        self.assertEqual([(rule.rule_id, rule.version) for rule in POLICY_MANIFEST.classification_rules], [
            ("cls.normal_list", 1), ("cls.discount.list_effective", 1), ("cls.promotion.established", 1),
            ("cls.time_limited", 1), ("cls.batch", 1), ("cls.service_tier", 1), ("cls.time_window", 1),
            ("cls.free.discovery", 1)])
        self.assertEqual(interpret_frames({}, now=T0).classifications, ())           # no rule is refused

    def test_production_projections(self):
        made = production_projections()
        self.assertEqual(made, {ci_v1.POLICY: changes_ci_v1.project, openrouter.POLICY: project_observed})
        self.assertIsNot(production_projections(), made)                             # a fresh dict each time
        self.assertEqual(set(made), set(production_rules()))                         # the policies that interpret


# ---------------------------------------------------------------------------
# Facts about every occurrence (§E.1; AM-1 §2, AM-4, AM-7 §5; ruling on every state)

class OccurrenceFactTests(unittest.TestCase):
    def test_every_occurrence_of_an_offer_is_classified(self):
        made = report(snap(1, {"a": row(g("0", "0"))}), snap(2, {"a": row(g("2", "6", mode="batch"))}), snap(3),
                      snap(4, {"a": row(g("2", "6", end=9))}))
        offer = named(made)
        self.assertEqual([item.presence_episode for item in offer.occurrences], [0, 0, 1])
        self.assertEqual(kinds(made, offer, 0), [(K.NORMAL_LIST, 0), (K.FREE, 0)])
        self.assertEqual(kinds(made, offer, 1), [(K.NORMAL_LIST, 0), (K.BATCH, 0)])
        self.assertEqual(kinds(made, offer, 2), [(K.NORMAL_LIST, 0), (K.TIME_LIMITED, 0), (K.TIME_WINDOW, 0)])
        for index in range(3):
            expected = list(classify_occurrence(offer, index, classify.RULES))
            found = [item for item in about(made.classifications, offer, index) if item.kind is not K.FREE]
            self.assertEqual(found, expected)
        self.assertEqual([item.occurrence_index for item in made.free_assessments], [0])
        self.assertEqual([item.occurrence_index for item in made.zero_rate_facts], [0])

    def test_an_offer_that_is_gone_keeps_the_facts_of_its_history(self):
        made = report(snap(1, {"a": row(g("0", "0"))}), snap(2))
        offer = named(made)
        self.assertIs(offer.presence, Presence.ABSENT_FROM_LATEST)
        self.assertEqual(kinds(made, offer, 0), [(K.NORMAL_LIST, 0), (K.FREE, 0)])
        self.assertEqual(len(made.free_assessments), 1)

    def test_free_is_one_classification_beside_each_assessment(self):
        made = report(snap(1, {"a": row(g("0", "0", mode="batch"), g("0", "0", mode="realtime"), g("2", "0")),
                               "b": row(g("0", "0"), fields=("image",))}))
        first, second = named(made, "a"), named(made, "b")
        expected = assess_free(first, 0, RULES_A.free) + assess_free(second, 0, RULES_A.free)
        self.assertEqual(sorted(made.free_assessments, key=lambda item: item.offer_id),
                         sorted(expected, key=lambda item: item.offer_id))
        self.assertEqual(len(about(made.free_assessments, first)), 2)
        self.assertEqual([item.assurance for item in about(made.free_assessments, second)], [FreeAssurance.POSSIBLE])
        free = [item for item in made.classifications if item.kind is K.FREE]
        self.assertEqual(free, [free_classification(item) for item in made.free_assessments])
        self.assertEqual({item.rule_id for item in free}, {"cls.free.discovery"})
        self.assertEqual({item.asserted_scope for item in made.free_assessments}, {SCOPE})

    def test_pf1_every_derived_fact_rests_on_a_row_that_was_read(self):
        made = report(snap(1, {"a": row(g("0", "0", mode="batch"))}), snap(2, {"a": row(g("0", "0", mode="batch"))}),
                      snap(3, {"a": row(g("2", "6"))}))
        offer = named(made)
        self.assertEqual([len(item.evidence) for item in offer.occurrences], [2, 1])
        for item in made.classifications + made.free_assessments:
            with self.subTest(item=type(item).__name__, occurrence=item.occurrence_index):
                self.assertEqual(item.justification, (offer.occurrences[item.occurrence_index].evidence[-1],))
        self.assertEqual(len(made.classifications) + len(made.free_assessments), 5)

    def test_classifications_are_in_report_order(self):
        made = report(snap(1, {"b": row(g("0", "0", mode="batch", end=9), g("2", "6", sale=("1", "6")),
                                        programs=(("spring", True),)),
                               "a": row(g())}),
                      snap(2, {"b": row(g("2", "6", tier="priority")), "a": row(g("3"))}))
        keys = [(item.offer_id, item.occurrence_index, list(K).index(item.kind),
                 -1 if item.group_index is None else item.group_index) for item in made.classifications]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))
        offer = named(made, "b")
        batch = group_where(offer, "batch", occurrence=0)
        self.assertEqual(kinds(made, offer, 0), sorted(
            [(K.NORMAL_LIST, 0), (K.NORMAL_LIST, 1), (K.DISCOUNT, 1 - batch), (K.PROMOTION, None),
             (K.TIME_LIMITED, batch), (K.FREE, batch), (K.BATCH, batch), (K.TIME_WINDOW, batch)],
            key=lambda pair: (list(K).index(pair[0]), -1 if pair[1] is None else pair[1])))
        self.assertEqual(kinds(made, offer, 1), [(K.NORMAL_LIST, 0), (K.SERVICE_TIER, 0)])

    def test_the_manifest_decides_which_rules_run(self):
        frames = (snap(1, {"a": row(g("0", "0", mode="batch"))}),)
        every = report(*frames)
        self.assertEqual(kinds(every, named(every), 0), [(K.NORMAL_LIST, 0), (K.FREE, 0), (K.BATCH, 0)])
        for rules, expected in [((classify.RULE_BATCH,), [(K.BATCH, 0)]),
                                ((RULE_FREE,), [(K.FREE, 0)]),
                                ((classify.RULE_BATCH, RULE_FREE), [(K.FREE, 0), (K.BATCH, 0)]),
                                ((RULE_FREE, classify.RULE_NORMAL_LIST), [(K.NORMAL_LIST, 0), (K.FREE, 0)]),
                                ((), [])]:
            with self.subTest(rules=[rule.rule_id for rule in rules]):
                made = report(*frames, manifest=manifest(rules))
                self.assertEqual(kinds(made, named(made), 0), expected)
                self.assertEqual(len(made.free_assessments), int(RULE_FREE in rules))
                self.assertEqual(len(made.free_discoveries), int(RULE_FREE in rules))
                self.assertEqual(len(made.zero_rate_facts), 1)                       # a fact needs no rule
                self.assertEqual(made.manifest_digest, manifest_digest(manifest(rules)))

    def test_a_manifest_rule_without_code_is_refused(self):
        for rule in (ClassificationRule("cls.unheard_of", 1), ClassificationRule("cls.batch", 2),
                     ClassificationRule("cls.free.discovery", 2)):
            with self.subTest(rule=rule), self.assertRaises(RegistryError):
                report(snap(1), manifest=manifest((classify.RULE_BATCH, rule)))
            with self.subTest(rule=rule, frames="none"), self.assertRaises(RegistryError):
                interpret_with(manifest((rule,)), POLICIES, {}, now=T0)

    def test_zero_rate_facts_use_the_policys_required_dimensions(self):
        made = report(snap(1, {"a": row(g("0", None), g("0", "6", mode="batch"), g("2", "6", mode="realtime"))}),
                      snap(2, {"a": row(g("2", "0", request="0"))}))
        offer = named(made)
        expected = (zero_rate_facts(offer, 0, (IN, OUT)) + zero_rate_facts(offer, 1, (IN, OUT)))
        self.assertEqual(made.zero_rate_facts, expected)
        self.assertEqual(len(expected), 3)
        plain = group_where(offer, occurrence=0)
        self.assertIn(ZeroRateFact(offer.offer_id, 0, plain, (IN,), (), (OUT,)), expected)
        self.assertEqual(expected[-1], ZeroRateFact(offer.offer_id, 1, 0, (OUT, DIMENSIONS["request"]), (IN,), ()))
        self.assertEqual(made.free_assessments, ())
        narrow = PolicyRules(uniform_rules((DimensionKind.INPUT_TOKENS,), (), ()), RULES_A.free)
        one = report(snap(1, {"a": row(g("0", None))}), rules={REF_A: narrow})        # not the FREE primary scope
        self.assertEqual(one.zero_rate_facts, (ZeroRateFact(named(one).offer_id, 0, 0, (IN,), (), ()),))
        self.assertEqual(narrow.free.primary_scope, (IN, OUT))

    def test_unresolved_programs_are_reported_for_every_occurrence(self):
        made = report(snap(1, {"a": row(programs=(("spring", True), ("vip", False), ("beta", False)))}),
                      snap(2, {"a": row(programs=(("vip", False),))}), snap(3, {"a": row(), "b": row()}))
        offer = named(made)
        expected = tuple(fact for index in range(3) for fact in unresolved_program_facts(offer, index))
        self.assertEqual(made.unresolved_programs, expected)
        self.assertEqual([(item.occurrence_index, item.reference) for item in expected],
                         [(0, "beta"), (0, "vip"), (1, "vip")])
        self.assertEqual(kinds(made, offer, 0), [(K.NORMAL_LIST, 0), (K.PROMOTION, None)])
        self.assertEqual(kinds(made, offer, 1), [(K.NORMAL_LIST, 0)])

    def test_an_occurrence_whose_policy_has_no_rules(self):
        frames = (snap(1, {"a": row(g("0", "0", mode="batch", sale=("0", "0")), g("2", "6", mode="realtime"),
                                    programs=(("vip", False),))}),)
        full = report(*frames)
        for rules in (None, {}, {REF_B: RULES_B}):
            with self.subTest(rules=rules):
                bare = report(*frames, rules=rules)
                self.assertEqual(bare.classifications,
                                 tuple(item for item in full.classifications if item.kind is not K.FREE))
                self.assertEqual(bare.unresolved_programs, full.unresolved_programs)
                self.assertEqual(len(bare.unresolved_programs), 1)
                self.assertEqual((bare.zero_rate_facts, bare.free_assessments, bare.qualifications,
                                  bare.free_discoveries, bare.deal_candidates), ((),) * 5)
        self.assertEqual((len(full.zero_rate_facts), len(full.free_assessments), len(full.qualifications),
                          len(full.free_discoveries), len(full.deal_candidates)), (1, 1, 1, 1, 1))

    def test_rules_argument(self):
        frames = {"fictional": (snap(1, {"a": row()}),)}

        def run(rules):
            return interpret_with(MANIFEST, POLICIES, frames, now=T0 + HOUR, rules=rules)
        self.assertEqual(run(None), run({}))
        self.assertEqual(run(None), interpret_with(MANIFEST, POLICIES, frames, now=T0 + HOUR))
        self.assertEqual(run({REF_E: RULES_A}), run(None))                           # rules of a policy with no offer
        for bad in ([], (), "rules", [(REF_A, RULES_A)]):
            with self.subTest(bad=bad), self.assertRaises(TypeError): run(bad)
        with self.assertRaises(TypeError): run({"mpw-offers-fictional": RULES_A})
        with self.assertRaises(TypeError): run({REF_A: SAVINGS})
        with self.assertRaises(TypeError): run({REF_A: None})
        with self.assertRaises(TypeError): run({REF_E: "rules"})                     # checked even when never used
        with self.assertRaises(RegistryError): run({PolicyRef("mpw-offers-fictional", 2): RULES_A})
        held = {REF_A: RULES_A}
        run(held)
        self.assertEqual(held, {REF_A: RULES_A})

    def test_an_occurrence_takes_the_rules_of_its_last_snapshots_policy(self):
        zero = {"a": row(g("0", "0", request="0"))}
        both = report(snap(1, zero), snap(2, zero, contract="fictional-v3"))
        offer = named(both)
        self.assertEqual(len(offer.occurrences), 1)                                  # one run under two policies
        self.assertEqual([item.policy for item in both.reductions[0].snapshots], [REF_A, REF_B])
        self.assertEqual(both.free_assessments, assess_free(offer, 0, RULES_B.free))
        self.assertEqual([item.asserted_scope.label_code for item in both.free_assessments], ["fictional_b"])
        self.assertEqual(both.zero_rate_facts, zero_rate_facts(offer, 0, (DIMENSIONS["request"],)))
        first = report(snap(1, zero, contract="fictional-v3"), snap(2, zero))
        self.assertEqual([item.asserted_scope for item in first.free_assessments], [SCOPE])
        sale = {"a": row(g("2", "6", sale=("1", "6")), g("0", "0", mode="batch"))}
        only_a = {REF_A: RULES_A}
        ends_b = report(snap(1, sale), snap(2, sale, contract="fictional-v3"), rules=only_a)
        ends_a = report(snap(1, sale, contract="fictional-v3"), snap(2, sale), rules=only_a)
        self.assertEqual((len(named(ends_b).occurrences), len(named(ends_a).occurrences)), (1, 1))
        self.assertEqual((ends_b.qualifications, ends_b.free_discoveries, ends_b.deal_candidates), ((), (), ()))
        self.assertEqual((len(ends_a.qualifications), len(ends_a.free_discoveries), len(ends_a.deal_candidates)),
                         (2, 1, 1))
        barrier = report(snap(1, zero), snap(2, zero, contract="fictional-v2"))      # an evidence-only snapshot
        self.assertEqual([item.asserted_scope for item in barrier.free_assessments], [SCOPE])
        self.assertIs(named(barrier).presence, Presence.LATEST_EVIDENCE_ONLY)

    def test_these_facts_do_not_depend_on_now(self):
        frames = (snap(1, {"a": row(g("0", "0", end=3), programs=(("vip", False),)), "b": row(g("2"))}),
                  snap(2, {"a": row(g("0", "0", end=4), programs=(("vip", False),)), "b": row(g("1"))}))
        early, late = report(*frames, now=T0 + 2 * HOUR), report(*frames, now=T0 + 40 * DAY)
        for name in ("classifications", "zero_rate_facts", "unresolved_programs", "free_assessments", "changes"):
            self.assertEqual(getattr(early, name), getattr(late, name), name)
            self.assertTrue(getattr(early, name), name)
        self.assertEqual(early.semantic_digest, late.semantic_digest)
        self.assertNotEqual(early.free_discoveries, late.free_discoveries)
        self.assertNotEqual(early.evaluation_digest, late.evaluation_digest)


# ---------------------------------------------------------------------------
# Savings checks (§E.3; AM-10; ruling on which checks run)

def checks(made, offer=None):
    return [(item.qualifier, item.candidate.group_index, item.reference.group_index)
            for item in made.qualifications if offer is None or item.candidate.offer_id == offer.offer_id]


class SavingsCheckTests(unittest.TestCase):
    def test_a_plain_list_price_gets_no_check(self):
        made = report(snap(1, {"a": row(g()), "b": row(g(mode="realtime"), g("1", "5", tier="standard", request="1"))}))
        self.assertEqual(made.qualifications, ())
        self.assertEqual({item.kind for item in made.classifications}, {K.NORMAL_LIST})

    def test_a_discount_is_checked_against_its_own_list_price(self):
        made = report(snap(1, {"a": row(g("2", "6", sale=("1", "6")))}))
        offer = named(made)
        subject = GroupSubject(offer, 0, 0, SAVINGS)
        expected = qualify_savings(Q.DISCOUNT_SAVINGS, subject, subject, now=T0 + HOUR)
        self.assertEqual(made.qualifications, (expected,))
        self.assertIs(expected.outcome, O.QUALIFIED)
        self.assertEqual(expected.evaluated_at, made.evaluated_at)
        equal = report(snap(1, {"a": row(g("2", "6", sale=("2", "6")))}))            # no DISCOUNT classification
        self.assertEqual((equal.qualifications, kinds(equal, named(equal), 0)), ((), [(K.NORMAL_LIST, 0)]))

    def test_a_promotion_adds_its_check_to_each_discount(self):
        made = report(snap(1, {"a": row(g("2", "6", sale=("1", "6")), programs=(("spring", True),)),
                               "b": row(g("2", "6", sale=("1", "6")), programs=(("vip", False),)),
                               "c": row(g("2", "6"), programs=(("spring", True),))}))
        self.assertEqual(checks(made, named(made, "a")), [(Q.DISCOUNT_SAVINGS, 0, 0), (Q.PROMOTION_SAVINGS, 0, 0)])
        self.assertEqual(checks(made, named(made, "b")), [(Q.DISCOUNT_SAVINGS, 0, 0)])
        self.assertEqual(checks(made, named(made, "c")), [])
        self.assertEqual({item.outcome for item in made.qualifications}, {O.QUALIFIED})

    def test_each_discounted_group_is_checked_and_the_checks_are_in_qualifier_order(self):
        made = report(snap(1, {"a": row(g("2", "6", mode="batch", sale=("1", "6")),
                                        g("3", "7", mode="realtime", sale=("2", "7")), programs=(("spring", True),))}))
        self.assertEqual(checks(made), [(Q.DISCOUNT_SAVINGS, 0, 0), (Q.DISCOUNT_SAVINGS, 1, 1),
                                        (Q.PROMOTION_SAVINGS, 0, 0), (Q.PROMOTION_SAVINGS, 1, 1),
                                        (Q.BATCH_SAVINGS, group_where(named(made), "batch"),
                                         group_where(named(made), "realtime"))])

    def test_a_classified_group_is_checked_against_each_group_without_that_classification(self):
        made = report(snap(1, {"a": row(g("1", "6", mode="batch", tier="standard"),
                                        g("2", "6", mode="realtime", tier="standard"),
                                        g("1", "5", mode="batch", tier="priority"))}))
        offer = named(made)
        cheap = group_where(offer, "batch", "standard")
        usual = group_where(offer, "realtime", "standard")
        fast = group_where(offer, "batch", "priority")
        self.assertEqual(sorted([cheap, usual, fast]), [0, 1, 2])
        self.assertEqual(checks(made), sorted(
            [(Q.BATCH_SAVINGS, cheap, usual), (Q.BATCH_SAVINGS, fast, usual),
             (Q.SERVICE_TIER_SAVINGS, fast, cheap), (Q.SERVICE_TIER_SAVINGS, fast, usual)],
            key=lambda check: (list(Q).index(check[0]), check[1], check[2])))
        for item in made.qualifications:
            self.assertEqual(item, qualify_savings(
                item.qualifier, GroupSubject(offer, 0, item.candidate.group_index, SAVINGS),
                GroupSubject(offer, 0, item.reference.group_index, SAVINGS), now=T0 + HOUR))
        self.assertEqual({item.candidate.occurrence_index for item in made.qualifications}, {0})

    def test_a_time_window_is_checked_against_each_group_without_one(self):
        made = report(snap(1, {"a": row(g("1", "6", end=9), g("2", "6", mode="realtime"), g("1", "5", start=0))}))
        offer = named(made)
        windows = [index for index in range(3) if (K.TIME_WINDOW, index) in kinds(made, offer, 0)]
        (plain,) = set(range(3)) - set(windows)
        self.assertEqual(len(windows), 2)
        self.assertEqual(checks(made), [(Q.TIME_WINDOW_SAVINGS, index, plain) for index in windows])

    def test_several_kinds_of_check_are_in_qualifier_order(self):
        made = report(snap(1, {"a": row(g("2", "6", mode="batch", sale=("1", "6")), g("3", "7", mode="realtime")),
                               "b": row(g("2", "6", sale=("1", "6")))}))
        keys = [(item.candidate.offer_id, list(Q).index(item.qualifier), item.candidate.group_index,
                 item.reference.group_index) for item in made.qualifications]
        self.assertEqual(keys, sorted(keys))
        offer = named(made, "a")
        batch = group_where(offer, "batch")
        self.assertEqual(checks(made, offer), [(Q.DISCOUNT_SAVINGS, batch, batch), (Q.BATCH_SAVINGS, batch, 1 - batch)])
        self.assertEqual(len(checks(made)), 3)

    def test_only_the_latest_occurrence_of_a_present_offer_is_checked(self):
        sale = row(g("2", "6", sale=("1", "6")))
        earlier = report(snap(1, {"a": sale}), snap(2, {"a": row(g("2", "6"))}))
        self.assertEqual(kinds(earlier, named(earlier), 0), [(K.NORMAL_LIST, 0), (K.DISCOUNT, 0)])
        self.assertEqual(earlier.qualifications, ())
        gone = report(snap(1, {"a": sale}), snap(2))
        self.assertEqual((named(gone).presence, gone.qualifications), (Presence.ABSENT_FROM_LATEST, ()))
        unread = report(snap(1, {"a": sale}), snap(2, {"a": row(defect=True)}))
        self.assertEqual((named(unread).presence, unread.qualifications), (Presence.LATEST_ROW_INCONSISTENT, ()))
        back = report(snap(1, {"a": sale}), snap(2), snap(3, {"a": sale}))
        self.assertEqual([item.candidate.occurrence_index for item in back.qualifications], [1])

    def test_a_stale_offer_is_still_checked_and_does_not_qualify(self):
        made = report(snap(1, {"a": row(g("2", "6", sale=("1", "6")))}), now=T0 + 40 * DAY)
        (found,) = made.qualifications
        self.assertIs(found.outcome, O.INSUFFICIENT_EVIDENCE)
        self.assertEqual(found.evaluated_at, T0 + 40 * DAY)
        self.assertEqual(made.deal_candidates, ())

    def test_the_checks_use_the_rules_of_the_offers_policy(self):
        strict = PolicyRules(uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS),
                                           ("execution_mode", "service_tier"), ()), RULES_A.free)
        frames = (snap(1, {"a": row(g("2", "6", sale=("1", "6")))}),)
        loose, tight = report(*frames), report(*frames, rules={REF_A: strict})
        self.assertEqual([item.outcome for item in loose.qualifications + tight.qualifications],
                         [O.QUALIFIED, O.INSUFFICIENT_EVIDENCE])                    # AM-10 §1


# ---------------------------------------------------------------------------
# FREE discoveries and deal candidates (§E.7; AM-5 §8, AM-16)

class DiscoveryAndDealTests(unittest.TestCase):
    def test_a_discovery_for_each_assessment_of_the_latest_occurrence(self):
        made = report(snap(1, {"a": row(g("0", "0")), "b": row(g("0", "0"))}),
                      snap(2, {"a": row(g("0", "0", mode="batch"), g("0", "0", mode="realtime", end=1)),
                               "b": row(g("2", "6"))}))
        first, second = named(made, "a"), named(made, "b")
        self.assertEqual(len(about(made.free_assessments, first)), 3)
        self.assertEqual(len(about(made.free_assessments, second)), 1)
        self.assertEqual(about(made.free_discoveries, second), [])                   # its free state is history
        evaluation = evaluate_offer(first, T0 + 2 * HOUR)
        expected = [free_discovery(first, item, evaluation) for item in about(made.free_assessments, first, 1)]
        self.assertEqual(list(made.free_discoveries), expected)
        ended = group_where(first, "realtime")
        self.assertEqual([(item.group_index, item.current_discoverable) for item in expected],
                         sorted([(ended, False), (1 - ended, True)]))

    def test_an_offer_that_is_gone_is_not_discoverable(self):
        made = report(snap(1, {"a": row(g("0", "0"))}), snap(2))
        offer = named(made)
        self.assertEqual(made.free_discoveries, (FreeDiscovery(offer.offer_id, 0, 0, None, None, False),))
        self.assertEqual(made.deal_candidates, ())

    def test_a_verified_free_group_is_a_deal_candidate(self):
        made = report(snap(1, {"a": row(g("0", "0")), "b": row(g("0", "0"), fields=("image",)),
                               "c": row(g("0", "0"), limit="1000")}))
        by_name = {name: about(made.deal_candidates, named(made, name)) for name in "abc"}
        offer = named(made, "a")
        self.assertEqual(by_name["a"], [DealCandidate(offer.offer_id, 0, (), (
            DealFree(0, FreeDealReason.FREE_VERIFIED),), ())])
        self.assertEqual(by_name["b"], [])                                           # POSSIBLE: /free only
        self.assertEqual([item.free for item in by_name["c"]], [(DealFree(0, FreeDealReason.FREE_QUALIFIED),)])
        self.assertEqual([item.current_discoverable for item in made.free_discoveries], [True] * 3)
        stale = report(snap(1, {"a": row(g("0", "0"))}), now=T0 + 40 * DAY)
        self.assertEqual(([item.current_discoverable for item in stale.free_discoveries], stale.deal_candidates),
                         ([False], ()))

    def test_a_qualified_saving_is_a_deal_candidate(self):
        made = report(snap(1, {"a": row(g("2", "6", sale=("1", "6"))), "b": row(g("2", "6", sale=("1", "7")))}))
        first, second = named(made, "a"), named(made, "b")
        ref = GroupRef(first.offer_id, 0, 0)
        self.assertEqual(about(made.deal_candidates, first), [DealCandidate(first.offer_id, 0, (
            DealSaving(Q.DISCOUNT_SAVINGS, ref, ref, O.QUALIFIED),), (), ())])
        self.assertEqual([item.outcome for item in made.qualifications if item.candidate.offer_id == second.offer_id],
                         [O.NOT_QUALIFIED])
        self.assertEqual(about(made.deal_candidates, second), [])

    def test_an_observed_decrease_is_a_deal_candidate(self):
        made = report(snap(1, {"a": row(g("2")), "b": row(g("2")), "c": row(g("2"))}),
                      snap(2, {"a": row(g("1")), "b": row(g("3")), "c": row(g("1"), fields=("image",))}))
        self.assertEqual([(item.aggregate, item.context_changed) for item in made.changes
                          if item.offer_id == named(made, "c").offer_id], [(ChangeAggregate.DECREASE, True)])
        self.assertEqual(len(made.changes), 3)
        offer = named(made, "a")
        self.assertEqual(made.deal_candidates, (DealCandidate(offer.offer_id, 1, (), (), (0,)),))
        unprojected = report(snap(1, {"a": row(g("2"))}), snap(2, {"a": row(g("1"))}), projections={})
        self.assertEqual((unprojected.changes, unprojected.deal_candidates), ((), ()))

    def test_one_candidate_holds_a_saving_a_free_group_and_a_decrease(self):
        made = report(snap(1, {"a": row(g("2", "6", mode="batch", sale=("1.5", "6")), g("0", "0", mode="realtime"))}),
                      snap(2, {"a": row(g("2", "6", mode="batch", sale=("1", "6")), g("0", "0", mode="realtime"))}))
        offer = named(made)
        batch = group_where(offer, "batch")
        (found,) = made.deal_candidates
        self.assertEqual(found.occurrence_index, 1)
        self.assertEqual(found.free, (DealFree(1 - batch, FreeDealReason.FREE_VERIFIED),))
        self.assertEqual(found.observed_decreases, (batch,))
        ref = GroupRef(offer.offer_id, 1, batch)
        self.assertEqual(found.savings, (DealSaving(Q.DISCOUNT_SAVINGS, ref, ref, O.QUALIFIED),))
        evaluation = evaluate_offer(offer, T0 + 2 * HOUR)
        self.assertEqual(found, deal_candidate(
            offer, evaluation, assessments=tuple(about(made.free_assessments, offer, 1)),
            qualifications=made.qualifications, changes=made.changes))
        self.assertEqual([item.candidate.occurrence_index for item in made.qualifications], [1, 1])

    def test_candidates_are_in_offer_order_one_per_offer(self):
        names = "abcdef"
        made = report(snap(1, {name: row(g("0", "0")) for name in names}))
        ids = [item.offer_id for item in made.deal_candidates]
        self.assertEqual((len(ids), ids), (6, sorted(ids)))
        self.assertEqual(ids, [offer.offer_id for offer in made.offers])

    def test_facts_at_now_follow_the_evaluation(self):
        frames = (snap(1, {"a": row(g("0", "0", end=3))}),)
        before, after = report(*frames, now=T0 + 3 * HOUR - US), report(*frames, now=T0 + 3 * HOUR)
        self.assertEqual(before.free_assessments, after.free_assessments)
        self.assertEqual(([item.current_discoverable for item in before.free_discoveries], len(before.deal_candidates)),
                         ([True], 1))
        self.assertEqual(([item.current_discoverable for item in after.free_discoveries], after.deal_candidates),
                         ([False], ()))
        self.assertEqual(before.semantic_digest, after.semantic_digest)

    def test_the_report_does_not_depend_on_arrangement(self):
        frames = {"fictional": (snap(1, {"a": row(g("0", "0")), "b": row(g("2", "6", sale=("1", "6"))),
                                         "c": row(g("2"), programs=(("vip", False),))}),
                                snap(2, {"a": row(g("0", "0")), "b": row(g("2", "6", sale=("1", "5"))),
                                         "c": row(g("1"), programs=(("vip", False),))})),
                  "other": (snap(3, {"z": row(g("0", "0", mode="batch"), g("1", "1", mode="realtime"))},
                                 provider="other"),)}

        def run(history):
            return interpret_with(MANIFEST, POLICIES, history, now=T0 + 3 * HOUR, rules=RULES,
                                  projections={REF_A: project_observed})
        expected = run(frames)
        self.assertEqual([len(getattr(expected, name)) > 1 for name in (
            "classifications", "zero_rate_facts", "unresolved_programs", "free_assessments", "qualifications",
            "free_discoveries", "deal_candidates", "changes")], [True] * 8)
        shuffler = random.Random(5)
        for _ in range(4):
            mixed = {name: tuple(SnapshotFrame(frame.snapshot, tuple(shuffler.sample(
                frame.observations, len(frame.observations)))) for frame in shuffler.sample(frames[name],
                                                                                           len(frames[name])))
                     for name in shuffler.sample(sorted(frames), len(frames))}
            self.assertEqual(run(mixed), expected)


# ---------------------------------------------------------------------------
# The two digests (AM-8 §4–§5)

M_FP, I_FP, S_FP = "m" * 64, "i" * 64, "s" * 64
NAMES = ("classifications", "zero_rate_facts", "unresolved_programs", "free_assessments")
AT_NAMES = ("qualifications", "free_discoveries", "deal_candidates")


def rich():
    """One report with at least two records of every derived kind."""
    return report(
        snap(1, {"a": row(g("0", "0"), programs=(("vip", False),)), "b": row(g("2", "6", sale=("1.5", "6"))),
                 "c": row(g("0", "0", mode="batch"), g("2", "6", mode="realtime", sale=("1", "6")),
                          programs=(("beta", False),))}),
        snap(2, {"a": row(g("0", "0"), programs=(("vip", False),)), "b": row(g("2", "6", sale=("1", "6"))),
                 "c": row(g("0", "0", mode="batch"), g("2", "6", mode="realtime", sale=("0.5", "6")),
                          programs=(("beta", False),))}))


def facts_of(made):
    return {name: getattr(made, name) for name in NAMES}


def at_of(made):
    return {name: getattr(made, name) for name in AT_NAMES}


class SemanticDigestTests(unittest.TestCase):
    def test_golden_text_with_no_reductions(self):
        head = '["a",[["s","mpw-offer-identity-v1"],["s","' + M_FP + '"],["s","' + I_FP + '"],'
        self.assertEqual(encode_tagged(semantic_tree(M_FP, I_FP, ())), head + '["a",[]]' + ',["a",[]]' * 5 + "]]")
        self.assertEqual(semantic_digest(M_FP, I_FP, ()),
                         "c4aba0ff92941c856c39ddcfde8502f813bc2e2774f6f141079533e3c8a368c3")

    def test_the_tree_holds_the_five_arrays_of_records_in_order(self):
        made = rich()
        tree = semantic_tree(made.manifest_digest, made.input_digest, made.reductions, made.changes, **facts_of(made))
        self.assertEqual(len(tree[1]), 9)
        arrays = tree[1][4:]
        for items, array in zip((made.changes,) + tuple(facts_of(made).values()), arrays):
            self.assertGreater(len(items), 1)
            self.assertEqual(array, ("a", tuple(tag(item) for item in items)))
        plain = semantic_tree(made.manifest_digest, made.input_digest, made.reductions)
        self.assertEqual((plain[1][:4], plain[1][4:]), (tree[1][:4], (("a", ()),) * 5))

    def test_the_report_digest_is_the_digest_of_its_facts(self):
        made = rich()
        expected = semantic_digest(made.manifest_digest, made.input_digest, made.reductions, made.changes,
                                   **facts_of(made))
        self.assertEqual(made.semantic_digest, expected)
        self.assertEqual(expected, digest("mpw-semantic-v1", semantic_tree(
            made.manifest_digest, made.input_digest, made.reductions, made.changes, **facts_of(made))))
        with mock.patch.object(interpret, "semantic_tree", side_effect=AssertionError("whole tree built")):
            self.assertEqual(interpret.semantic_digest(made.manifest_digest, made.input_digest, made.reductions,
                                                       made.changes, **facts_of(made)), expected)

    def test_every_derived_fact_is_covered(self):
        made = rich()
        base = dict(facts_of(made), changes=made.changes)

        def of(**replaced):
            given = dict(base, **replaced)
            changes = given.pop("changes")
            return semantic_digest(M_FP, I_FP, made.reductions, changes, **given)
        digests = {"base": of()}
        for name in ("changes", "zero_rate_facts", "unresolved_programs"):
            digests["without the last of " + name] = of(**{name: base[name][:-1]})
            digests["without the first of " + name] = of(**{name: base[name][1:]})
        free = [item for item in made.classifications if item.kind is K.FREE]
        digests["without a FREE assessment"] = of(
            free_assessments=base["free_assessments"][:-1],
            classifications=tuple(item for item in made.classifications if item != free[-1]))
        other = [item for item in made.classifications if item.kind is not K.FREE]
        digests["without a classification"] = of(
            classifications=tuple(item for item in made.classifications if item != other[0]))
        first = made.free_assessments[0]
        digests["another assurance"] = of(free_assessments=(dataclasses.replace(
            first, asserted_scope=BillingScope("another", "$.pricing", True)),) + made.free_assessments[1:])
        fact = made.zero_rate_facts[0]
        digests["another zero-rate fact"] = of(zero_rate_facts=(dataclasses.replace(
            fact, zero_dimensions=fact.zero_dimensions[:1], nonzero_known_dimensions=fact.zero_dimensions[1:]),)
            + made.zero_rate_facts[1:])
        rule = dataclasses.replace(other[0], rule_version=2)
        digests["another rule version"] = of(classifications=tuple(
            rule if item == other[0] else item for item in made.classifications))
        program = made.unresolved_programs[0]
        digests["another program"] = of(unresolved_programs=(dataclasses.replace(program, reference="other"),)
                                        + made.unresolved_programs[1:])
        self.assertEqual(len(set(digests.values())), len(digests), sorted(digests))
        self.assertEqual(len(digests), 13)

    def test_caller_errors(self):
        made = rich()
        base = facts_of(made)
        offers = {offer.offer_id: offer for offer in made.offers}
        stranger = "mpwo1:" + "0" * 64
        bad_values = []
        for name in NAMES:
            items = base[name]
            self.assertGreater(len(items), 1, name)
            bad_values += [({name: tuple(reversed(items))}, ValueError), ({name: items + items[-1:]}, ValueError),
                           ({name: list(items)}, TypeError), ({name: items + ("x",)}, TypeError),
                           ({name: None}, TypeError),
                           ({name: (dataclasses.replace(items[0], offer_id=stranger),) + items[1:]}, ValueError)]
            last = items[-1]                                 # the first occurrence its offer does not have
            beyond = len(offers[last.offer_id].occurrences)
            bad_values.append(({name: items[:-1] + (dataclasses.replace(last, occurrence_index=beyond),)}, ValueError))
        for name in ("classifications", "zero_rate_facts", "free_assessments"):
            items = base[name]
            last = [item for item in items if item.group_index is not None][-1]
            beyond = len(offers[last.offer_id].occurrences[last.occurrence_index].state.price_groups)
            bad_values.append(({name: tuple(dataclasses.replace(item, group_index=beyond) if item is last else item
                                            for item in items)}, ValueError))
        free = [item for item in made.classifications if item.kind is K.FREE]
        bad_values += [
            ({"classifications": tuple(item for item in made.classifications if item != free[0])}, ValueError),
            ({"free_assessments": made.free_assessments[1:]}, ValueError),
            ({"free_assessments": ()}, ValueError),
            ({"classifications": made.zero_rate_facts}, TypeError),
            ({"zero_rate_facts": made.free_assessments}, TypeError),
            ({"unresolved_programs": made.zero_rate_facts}, TypeError),
            ({"free_assessments": made.free_discoveries}, TypeError)]
        for function in (semantic_tree, semantic_digest):
            for replaced, error in bad_values:
                with self.subTest(function=function.__name__, replaced=sorted(replaced), error=error.__name__):
                    with self.assertRaises(error):
                        function(M_FP, I_FP, made.reductions, made.changes, **dict(base, **replaced))
            with self.assertRaises(TypeError):
                function(M_FP, I_FP, made.reductions, made.changes, made.classifications)   # keyword-only
            function(M_FP, I_FP, made.reductions, made.changes, **base)

    def test_free_assessments_name_the_groups_of_the_free_classifications(self):
        made = rich()
        moved = [item for item in made.free_assessments
                 if len(named(made, "c").occurrences[1].state.price_groups) == 2
                 and item.offer_id == named(made, "c").offer_id and item.occurrence_index == 1]
        (only,) = moved
        elsewhere = dataclasses.replace(only, group_index=1 - only.group_index)
        with self.assertRaises(ValueError):                                          # as many, about another group
            semantic_digest(M_FP, I_FP, made.reductions, made.changes, **dict(facts_of(made), free_assessments=tuple(
                elsewhere if item is only else item for item in made.free_assessments)))

    def test_unresolved_programs_are_in_offer_and_occurrence_order(self):
        made = rich()
        programs = made.unresolved_programs
        (later,) = [item for item in programs if item.occurrence_index == 1]
        (earlier,) = [item for item in programs if item.offer_id == later.offer_id and item.occurrence_index == 0]
        (single,) = [item for item in programs if item.offer_id != later.offer_id]
        self.assertEqual(programs, tuple(sorted(programs, key=lambda item: (item.offer_id, item.occurrence_index))))
        occurrences_swapped = tuple(later if item is earlier else earlier if item is later else item
                                    for item in programs)
        offers_swapped = (earlier, single) if single.offer_id < earlier.offer_id else (single, earlier)
        for bad in (occurrences_swapped, offers_swapped):
            with self.subTest(bad=[item.occurrence_index for item in bad]), self.assertRaises(ValueError):
                semantic_digest(M_FP, I_FP, made.reductions, unresolved_programs=bad)
        semantic_digest(M_FP, I_FP, made.reductions, unresolved_programs=tuple(reversed(offers_swapped)))
        self.assertEqual({item.code for item in programs}, {"program_applicability_unresolved"})   # OI-8

    def test_unresolved_programs_may_share_an_occurrence_but_never_repeat(self):
        made = report(snap(1, {"a": row(programs=(("vip", False), ("beta", False)))}))
        first, second = made.unresolved_programs
        self.assertEqual((first.occurrence_index, second.occurrence_index), (0, 0))
        for programs in ((first, second), (second, first)):                          # stored order, whichever it is
            semantic_digest(M_FP, I_FP, made.reductions, unresolved_programs=programs)
        with self.assertRaises(ValueError):
            semantic_digest(M_FP, I_FP, made.reductions, unresolved_programs=(first, first))


class EvaluationDigestTests(unittest.TestCase):
    def test_golden_text_with_no_offers(self):
        self.assertEqual(encode_tagged(evaluation_tree(S_FP, T0, ())),
                         '["a",[["s","' + S_FP + '"],["t","2026-11-01T12:00:00.000000Z"],["a",[]]' + ',["a",[]]' * 3
                         + "]]")
        self.assertEqual(evaluation_digest(S_FP, T0, ()),
                         "23d826f973346fb5a0a3f5f27b5ad8a7bf8dcfe19dc132a446f05e9a4493e24f")

    def test_the_tree_holds_the_three_arrays_of_records_in_order(self):
        made = rich()
        tree = evaluation_tree(S_FP, made.evaluated_at, made.evaluations, **at_of(made))
        self.assertEqual(len(tree[1]), 6)
        for items, array in zip(at_of(made).values(), tree[1][3:]):
            self.assertGreater(len(items), 1)
            self.assertEqual(array, ("a", tuple(tag(item) for item in items)))
        plain = evaluation_tree(S_FP, made.evaluated_at, made.evaluations)
        self.assertEqual((plain[1][:3], plain[1][3:]), (tree[1][:3], (("a", ()),) * 3))

    def test_the_report_digest_is_the_digest_of_its_facts(self):
        made = rich()
        expected = evaluation_digest(made.semantic_digest, made.evaluated_at, made.evaluations, **at_of(made))
        self.assertEqual(made.evaluation_digest, expected)
        self.assertEqual(expected, digest("mpw-evaluation-v1", evaluation_tree(
            made.semantic_digest, made.evaluated_at, made.evaluations, **at_of(made))))

    def test_every_fact_at_now_is_covered(self):
        made = rich()
        base = at_of(made)

        def of(**replaced):
            return evaluation_digest(S_FP, made.evaluated_at, made.evaluations, **dict(base, **replaced))
        digests = {"base": of()}
        for name in AT_NAMES:
            digests["without the last of " + name] = of(**{name: base[name][:-1]})
            digests["without the first of " + name] = of(**{name: base[name][1:]})
        deal = [item for item in made.deal_candidates if item.observed_decreases][0]
        digests["without a decrease"] = of(deal_candidates=tuple(
            dataclasses.replace(item, observed_decreases=()) if item == deal else item
            for item in made.deal_candidates))
        self.assertTrue(deal.savings or deal.free)
        discovery = made.free_discoveries[0]
        self.assertIs(discovery.current_discoverable, True)
        digests["another applicability"] = of(free_discoveries=(dataclasses.replace(
            discovery, applicability_at_now=interpret.evaluate_restriction(
                TimeRestriction.bounded(missing(), known(T0 + 9 * HOUR), missing()), T0)),)
            + made.free_discoveries[1:])
        self.assertEqual(len(set(digests.values())), len(digests), sorted(digests))
        self.assertEqual(len(digests), 9)

    def test_caller_errors(self):
        made = rich()
        base = at_of(made)
        stranger = "mpwo1:" + "0" * 64
        bad_values = []
        for name in AT_NAMES:
            items = base[name]
            self.assertGreater(len(items), 1, name)
            bad_values += [({name: tuple(reversed(items))}, ValueError), ({name: items + items[-1:]}, ValueError),
                           ({name: list(items)}, TypeError), ({name: items + ("x",)}, TypeError),
                           ({name: None}, TypeError)]
        bad_values += [
            ({"free_discoveries": (dataclasses.replace(made.free_discoveries[0], offer_id=stranger),)}, ValueError),
            ({"deal_candidates": made.free_discoveries}, TypeError),
            ({"qualifications": made.deal_candidates}, TypeError),
            ({"free_discoveries": made.qualifications}, TypeError)]
        for function in (evaluation_tree, evaluation_digest):
            for replaced, error in bad_values:
                with self.subTest(function=function.__name__, replaced=sorted(replaced), error=error.__name__):
                    with self.assertRaises(error):
                        function(S_FP, made.evaluated_at, made.evaluations, **dict(base, **replaced))
            with self.assertRaises(TypeError):
                function(S_FP, made.evaluated_at, made.evaluations, made.qualifications)   # keyword-only
            for name in AT_NAMES:                                                    # an offer with no evaluation
                with self.subTest(function=function.__name__, name=name), self.assertRaises(ValueError):
                    function(S_FP, made.evaluated_at, (), **{name: base[name][:1]})
            function(S_FP, made.evaluated_at, made.evaluations, **base)


# ---------------------------------------------------------------------------
# The report record (§C.15)

class ReportRecordTests(unittest.TestCase):
    def test_the_report_carries_every_derived_fact(self):
        names = [field.name for field in dataclasses.fields(InterpretationReport)]
        self.assertEqual(names, ["identity_scheme", "manifest", "manifest_digest", "input_digest", "semantic_digest",
                                 "evaluation_digest", "evaluated_at", "reductions", "evaluations", "changes",
                                 "classifications", "zero_rate_facts", "unresolved_programs", "free_assessments",
                                 "qualifications", "free_discoveries", "deal_candidates"])
        self.assertNotIn("diagnostics", names)
        made = rich()
        for name in NAMES + AT_NAMES:
            self.assertIs(type(getattr(made, name)), tuple, name)

    def test_record_rules_shared_with_the_digests(self):
        made = rich()
        for name in NAMES + AT_NAMES:
            items = getattr(made, name)
            for bad, error in ((tuple(reversed(items)), ValueError), (list(items), TypeError),
                               (items + ("x",), TypeError), (items + items[-1:], ValueError)):
                with self.subTest(name=name, error=error.__name__), self.assertRaises(error):
                    dataclasses.replace(made, **{name: bad})
        with self.assertRaises(ValueError):
            dataclasses.replace(made, free_assessments=made.free_assessments[:-1])
        with self.assertRaises(ValueError):
            dataclasses.replace(made, evaluations=(), reductions=())
        dataclasses.replace(made, qualifications=(), free_discoveries=(), deal_candidates=())

    def test_a_qualification_is_evaluated_at_the_reports_time_about_its_groups(self):
        made = rich()
        first = made.qualifications[0]
        later = dataclasses.replace(first, evaluated_at=made.evaluated_at + US, component_results=tuple(
            dataclasses.replace(item, evaluated_at=made.evaluated_at + US) for item in first.component_results))
        with self.assertRaises(ValueError):
            dataclasses.replace(made, qualifications=(later,) + made.qualifications[1:])
        for moved in (dict(candidate=dataclasses.replace(first.candidate, group_index=9)),
                      dict(reference=dataclasses.replace(first.reference, occurrence_index=9)),
                      dict(reference=GroupRef("mpwo1:" + "0" * 64, 0, 0))):
            with self.subTest(moved=sorted(moved)), self.assertRaises(ValueError):
                dataclasses.replace(made, qualifications=(_requalified(first, **moved),) + made.qualifications[1:])

    def test_a_discovery_needs_its_assessment(self):
        made = rich()
        stray = dataclasses.replace(made.free_discoveries[-1], group_index=5)
        with self.assertRaises(ValueError):
            dataclasses.replace(made, free_discoveries=made.free_discoveries[:-1] + (stray,))
        older = report(snap(1, {"a": row(g("0", "0"))}), snap(2, {"a": row(g("0", "0"), limit="5")}))
        self.assertEqual([item.occurrence_index for item in older.free_assessments], [0, 1])
        history = FreeDiscovery(older.free_discoveries[0].offer_id, 0, 0, None, None, False)
        dataclasses.replace(older, free_discoveries=(history,) + older.free_discoveries)     # an assessment exists

    def test_a_deal_candidate_is_about_the_latest_occurrence(self):
        made = rich()
        deal = made.deal_candidates[0]
        self.assertEqual(deal.occurrence_index, 1)
        earlier = DealCandidate(deal.offer_id, 0, (), (), (0,))
        with self.assertRaises(ValueError):
            dataclasses.replace(made, deal_candidates=(earlier,) + made.deal_candidates[1:])
        with self.assertRaises(ValueError):
            dataclasses.replace(made, deal_candidates=(dataclasses.replace(earlier, occurrence_index=2),)
                                + made.deal_candidates[1:])

    def test_changes_name_price_groups_their_occurrences_have(self):
        made = report(snap(1, {"a": row(g("2", mode="batch"), g("2", mode="realtime")), "b": row(g("2"))}),
                      snap(2, {"a": row(g("1", mode="batch"), g("3", mode="realtime"), g("5", tier="priority")),
                               "b": row(g("1"))}))
        offer = named(made, "a")
        mine = about(made.changes, offer)
        self.assertEqual([(item.from_group, item.to_group) for item in mine],
                         [(group_where(offer, "batch", occurrence=0), group_where(offer, "batch")),
                          (group_where(offer, "realtime", occurrence=0), group_where(offer, "realtime")),
                          (None, group_where(offer, None, "priority"))])
        self.assertEqual([item.from_group for item in mine], [0, 1, None])
        keys = [(item.offer_id, item.to_occurrence, item.from_group is None,
                 item.to_group if item.from_group is None else item.from_group) for item in made.changes]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(made.changes), 4)
        rest = tuple(item for item in made.changes if item not in mine)
        for bad in ((mine[1], mine[0], mine[2]), (mine[2], mine[0], mine[1]), (mine[0], mine[0], mine[1], mine[2]),
                    (mine[0], dataclasses.replace(mine[1], from_group=2), mine[2]),
                    (mine[0], dataclasses.replace(mine[1], to_group=3), mine[2]),
                    (mine[0], mine[1], dataclasses.replace(mine[2], to_group=3))):
            with self.subTest(bad=[(item.from_group, item.to_group) for item in bad]), self.assertRaises(ValueError):
                ordered = tuple(sorted(rest + tuple(bad), key=lambda item: item.offer_id))
                dataclasses.replace(made, changes=ordered)
        shuffled = report(snap(1, {"a": row(g("2", mode="batch"), g("2", mode="realtime")), "b": row(g("2"))}),
                          snap(2, {"a": row(g("1", mode="batch"), g("3", mode="realtime"), g("5", tier="priority")),
                                   "b": row(g("1"))}),
                          projections={REF_A: lambda frames, reduction: tuple(reversed(
                              project_observed(frames, reduction)))})
        self.assertEqual(shuffled.changes, made.changes)                             # the report sorts them


def _requalified(item, **moved):
    """``item`` about other groups: its component results name the same groups as the qualification."""
    candidate, reference = moved.get("candidate", item.candidate), moved.get("reference", item.reference)
    results = tuple(dataclasses.replace(
        result, left=dataclasses.replace(result.left, group=candidate),
        right=dataclasses.replace(result.right, group=reference)) for result in item.component_results)
    return dataclasses.replace(item, candidate=candidate, reference=reference, component_results=results)


# ---------------------------------------------------------------------------
# Production histories end to end (§G.1, §G.2; AM-3, AM-6, AM-10 §1, AM-12)

def openrouter_frame(n, records, at):
    source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                            {"acquisition_contract": "openrouter-models-v1", "total_count": len(records)})
    parsed = openrouter_parser.parse_catalog(json.dumps({"data": records}), observed_at=at, source=source)
    rows = tuple(ObservationRecord(n, item.offering_id, at, item.input_usd_per_million, item.output_usd_per_million,
                                   item.unsupported_pricing, item.raw_offering, None) for item in parsed.observations)
    return SnapshotFrame(SnapshotRecord(n, "openrouter", at, at, source), rows)


def ci_frame(n, models, at):
    source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
    raw = [dict(id=name, model_type="text", input_per_million=rates[0], output_per_million=rates[1],
                discount_percent="0") for name, rates in models.items()]
    parsed = legacy.parse_catalog(json.dumps({"models": raw}), observed_at=at, source=source)
    rows = tuple(ObservationRecord(n, item.offering_id, item.observed_at, None, None, item.unsupported_pricing,
                                   item.raw_offering, item.advertised_quote) for item in parsed.observations)
    return SnapshotFrame(SnapshotRecord(n, legacy.STREAM_ID, at, at, source), rows)


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.records = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"]

    def test_the_entry_point_passes_the_production_rules_and_projections(self):
        frames = {"openrouter": (openrouter_frame(1, self.records, T0),)}
        made = interpret_frames(frames, now=T0 + HOUR)
        self.assertEqual(made, interpret_with(POLICY_MANIFEST, production_policies(), frames, now=T0 + HOUR,
                                              projections=production_projections(), rules=production_rules()))
        bare = interpret_with(POLICY_MANIFEST, production_policies(), frames, now=T0 + HOUR)
        self.assertEqual((bare.free_assessments, bare.zero_rate_facts), ((), ()))
        self.assertTrue(made.free_assessments and made.zero_rate_facts and bare.classifications)

    def test_openrouter_fixture(self):
        made = interpret_frames({"openrouter": (openrouter_frame(1, self.records, T0),)}, now=T0 + HOUR)
        names = {offer.offer_id: offer.offer_key.exact_provider_catalog_id for offer in made.offers}
        self.assertEqual(sorted((names[item.offer_id], item.kind.name) for item in made.classifications),
                         [("Example/Model", "NORMAL_LIST"), ("example/model", "NORMAL_LIST"),
                          ("example/model:free", "FREE"), ("example/model:free", "NORMAL_LIST")])
        (assessment,) = made.free_assessments
        self.assertEqual((names[assessment.offer_id], assessment.assurance, assessment.asserted_scope),
                         ("example/model:free", FreeAssurance.VERIFIED,
                          BillingScope("openrouter_catalog_pricing_record", "$.pricing", True)))
        self.assertEqual(made.zero_rate_facts, (ZeroRateFact(assessment.offer_id, 0, 0, (IN, OUT), (), ()),))
        self.assertEqual(made.free_discoveries[0].current_discoverable, True)
        self.assertEqual(made.deal_candidates, (DealCandidate(assessment.offer_id, 0, (), (
            DealFree(0, FreeDealReason.FREE_VERIFIED),), ()),))
        self.assertEqual((made.qualifications, made.unresolved_programs, made.changes), ((), (), ()))   # AM-10 §1

    def test_openrouter_observed_changes_come_from_the_generic_projection(self):
        def priced(prompt):
            return [dict(item, pricing=dict(item["pricing"], prompt=prompt)) if item["id"] == "Example/Model"
                    else item for item in self.records]
        made = interpret_frames({"openrouter": (openrouter_frame(1, self.records, T0),
                                                openrouter_frame(2, priced("0.0000005"), T0 + HOUR),
                                                openrouter_frame(3, priced("0.0000007"), T0 + 2 * HOUR))},
                                now=T0 + 2 * HOUR)
        (offer,) = [item for item in made.offers if item.offer_key.exact_provider_catalog_id == "Example/Model"]
        self.assertEqual(made.changes, observed_changes(offer))
        self.assertEqual([(item.aggregate, item.legacy, item.from_group, item.to_group, item.context_changed)
                          for item in made.changes],
                         [(ChangeAggregate.DECREASE, None, 0, 0, False), (ChangeAggregate.INCREASE, None, 0, 0, False)])
        self.assertEqual(about(made.deal_candidates, offer), [])                     # the decrease is history
        earlier = interpret_frames({"openrouter": (openrouter_frame(1, self.records, T0),
                                                   openrouter_frame(2, priced("0.0000005"), T0 + HOUR))},
                                   now=T0 + HOUR)
        self.assertEqual(about(earlier.deal_candidates, offer), [DealCandidate(offer.offer_id, 1, (), (), (0,))])
        refuse = mock.Mock(side_effect=AssertionError("the legacy analysis ran"))
        with mock.patch.object(changes_ci_v1, "analyze_advertised_history", refuse):
            interpret_frames({"openrouter": (openrouter_frame(1, self.records, T0),)}, now=T0)

    def test_cheaper_inference_v1(self):
        frames = (ci_frame(1, {"A": ("2", "6"), "B": ("0", "0"), "C": ("0", "2")}, T0),
                  ci_frame(2, {"A": ("1", "3"), "B": ("0", "0"), "C": ("0", "2")}, T0 + HOUR))
        made = interpret_frames({legacy.STREAM_ID: frames}, now=T0 + HOUR)
        by_name = {offer.offer_key.exact_provider_catalog_id: offer for offer in made.offers}
        (assessment,) = made.free_assessments
        self.assertEqual((assessment.offer_id, assessment.assurance, assessment.asserted_scope),
                         (by_name["B"].offer_id, FreeAssurance.POSSIBLE,
                          BillingScope("ci_v1_advertised_base_token_rates", None, False)))
        self.assertEqual([item.current_discoverable for item in made.free_discoveries], [True])
        self.assertEqual(sorted((item.offer_id, item.zero_dimensions) for item in made.zero_rate_facts),
                         sorted([(by_name["B"].offer_id, (IN, OUT)), (by_name["C"].offer_id, (IN,))]))
        (change,) = made.changes
        self.assertEqual((change.offer_id, change.legacy.cleared_by, change.from_group, change.to_group),
                         (by_name["A"].offer_id, None, 0, 0))
        self.assertEqual(made.changes, changes_ci_v1.project(frames, made.reductions[0]))
        self.assertEqual(made.deal_candidates, (DealCandidate(by_name["A"].offer_id, 1, (), (), (0,)),))
        self.assertEqual(made.qualifications, ())
        self.assertEqual({item.kind for item in made.classifications}, {K.NORMAL_LIST, K.FREE})
        with mock.patch.object(interpret, "project_observed", side_effect=AssertionError("generic changes ran")):
            again = interpret_frames({legacy.STREAM_ID: frames}, now=T0 + HOUR)       # AM-12 §1
        self.assertEqual(again, made)
        raised = frames + (ci_frame(3, {"A": ("2", "6"), "B": ("0", "0"), "C": ("0", "2")}, T0 + 2 * HOUR),)
        cleared = interpret_frames({legacy.STREAM_ID: raised}, now=T0 + 2 * HOUR)
        self.assertEqual((len(cleared.changes), cleared.deal_candidates), (1, ()))
        self.assertIsNotNone(cleared.changes[0].legacy.cleared_by)


# ---------------------------------------------------------------------------
# Carried from the U6a review: the reason of evidence whose freshness cannot be computed

class UnverifiableFreshnessTests(unittest.TestCase):
    def test_evidence_observed_at_the_end_of_time_is_unverifiable(self):
        made = report(snap(1, {"a": row(g("2", "6", sale=("1", "6")))},
                           observed=datetime(9999, 12, 31, 12, 0, tzinfo=timezone.utc)), now=T0 + HOUR)
        offer = named(made)
        self.assertIs(made.evaluations[0].freshness.state, FreshnessState.UNVERIFIABLE)
        subject = GroupSubject(offer, 0, 0, SAVINGS)
        result = compare_offer_component(subject, subject, left_dimension=IN, left_role=CommercialRole.EFFECTIVE,
                                         right_dimension=IN, right_role=CommercialRole.LIST, now=T0 + HOUR)
        self.assertIn(ComparisonReason.UNVERIFIABLE, result.reasons)
        self.assertNotIn(ComparisonReason.STALE, result.reasons)
        (found,) = made.qualifications
        self.assertIs(found.outcome, O.INSUFFICIENT_EVIDENCE)
        self.assertEqual(made.deal_candidates, ())


if __name__ == "__main__":
    unittest.main()
