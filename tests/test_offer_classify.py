"""Gate 1b U6b: factual classifications, zero-rate facts and unresolved programs (C.9, E.1; AM-4, AM-7 §5,
AM-15 §2; OI-3 to OI-6, OI-8, PR-1, PR-7, FD-7, FD-8, FD-16, FD-19, and the classification half of CS-6)."""

import ast
import dataclasses
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from model_price_watcher import acquisition
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers import classify
from model_price_watcher.offers.classify import (
    RULE_BATCH, RULE_DISCOUNT, RULE_NORMAL_LIST, RULE_PROMOTION, RULE_SERVICE_TIER, RULE_TIME_LIMITED,
    RULE_TIME_WINDOW, RULES, classify_occurrence, unresolved_program_facts, zero_rate_facts,
)
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.interpret import interpret_frames
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, ClassificationKind, CloseReason, CommercialRole, Condition,
    Dimension, DimensionKind, DiscriminatorKind, Eligibility, ModelRef, Offer, OfferKey, Presence, PriceComponent,
    PriceGroup, ProductDiscriminator, ProgramReference, ProgramReferenceKind, StateOccurrence, TimeRestriction,
    UnresolvedProgramFact, ZeroRateFact,
)
from model_price_watcher.offers.policies import ci_v1, openrouter
from model_price_watcher.offers.registry import POLICY_MANIFEST, ClassificationRule
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, malformed,
    missing, not_represented, null, unknown,
)
from model_price_watcher.providers import openrouter as openrouter_parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
END = T0 + timedelta(days=7)
K = ClassificationKind
LIST, EFFECTIVE, CLAIM = CommercialRole.LIST, CommercialRole.EFFECTIVE, CommercialRole.REFERENCE_CLAIM
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
CACHED = Dimension(DimensionKind.CACHED_INPUT_READ, None)
REQUEST = Dimension(DimensionKind.REQUEST, None)
PRIMARY = (IN, OUT)
PER_MILLION = known(BillingUnit("token", 1000000))
POLICY = PolicyRef("mpw-test-classify", 1)
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_catalog.json"


def ref(snapshot_id=1, observed_at=T0, catalog="m"):
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot_id, catalog, "test", "https://example.test/c", None,
                       "$", observed_at)


def provenance(snapshot_id=1):
    return ProvenanceRecord((ref(snapshot_id),), Origin(OriginKind.SOURCE_DECLARED, None), POLICY, None, "t.rule", ())


def comp(dimension, amount, role=LIST, *, currency=known("USD"), unit=PER_MILLION):
    """A component; ``amount`` is a Value, or text for a KNOWN Decimal."""
    value = known(Decimal(amount)) if type(amount) is str else amount
    return PriceComponent(dimension, role, value, currency, unit, provenance())


def applies(mode=None, tier=None, *, time=None):
    """An applicability; ``None`` leaves an attribute NOT_REPRESENTED, text makes it KNOWN."""
    values = [not_represented() if value is None else known(value) if type(value) is str else value
              for value in (mode, tier)]
    return Applicability(values[0], values[1], not_represented(), not_represented(), not_represented(),
                         not_represented(), time or TimeRestriction.none())


def group(applicability=None, *components):
    return PriceGroup(applicability or applies(), components or (comp(IN, "2"), comp(OUT, "6")))


def offer(*groups, key=None, snapshots=(1,), **content):
    """An offer with one open occurrence of this state, observed once in each of ``snapshots``."""
    key = key or OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", None)
    identity = offer_id(key)
    state = build_offer_state(identity, price_groups=groups or (group(),), **content)
    evidence = tuple(ref(number, T0 + timedelta(hours=number)) for number in snapshots)
    occurrence = StateOccurrence(identity, 0, state, state.content_digest, evidence[0].snapshot_id,
                                 evidence[0].observed_at, evidence[-1].snapshot_id, evidence[-1].observed_at, 0,
                                 CloseReason.OPEN, evidence)
    return Offer(key, identity, ModelRef(key.seller_id, key.commercial_channel_id, key.exact_provider_catalog_id,
                                         missing()), (occurrence,), Presence.PRESENT)


def index_of(made, applicability):
    groups = made.occurrences[0].state.price_groups
    (found,) = [i for i, item in enumerate(groups) if item.applicability == applicability]
    return found


def kinds(made, rules=RULES):
    """The classifications of the offer's occurrence as (kind, group index) pairs."""
    return [(item.kind, item.group_index) for item in classify_occurrence(made, 0, rules)]


def only(made, kind):
    (found,) = [item for item in classify_occurrence(made, 0, RULES) if item.kind is kind]
    return found


def window(start=missing(), end=missing()):
    return TimeRestriction.bounded(start, end, missing())


class ClassificationTests(unittest.TestCase):
    def test_rules_of_the_module(self):
        self.assertEqual([(rule.rule_id, rule.version) for rule in RULES], [
            ("cls.normal_list", 1), ("cls.discount.list_effective", 1), ("cls.promotion.established", 1),
            ("cls.time_limited", 1), ("cls.batch", 1), ("cls.service_tier", 1), ("cls.time_window", 1)])
        self.assertEqual(RULES, (RULE_NORMAL_LIST, RULE_DISCOUNT, RULE_PROMOTION, RULE_TIME_LIMITED, RULE_BATCH,
                                 RULE_SERVICE_TIER, RULE_TIME_WINDOW))
        self.assertNotIn("free", " ".join(rule.rule_id for rule in RULES))
        self.assertEqual(POLICY_MANIFEST.classification_rules[:7], RULES)           # U6e: in the production manifest

    def test_a_known_list_price_is_normal_list(self):
        made = offer()
        found = only(made, K.NORMAL_LIST)
        self.assertEqual((found.offer_id, found.occurrence_index, found.group_index, found.rule_id, found.rule_version),
                         (made.offer_id, 0, 0, "cls.normal_list", 1))
        self.assertEqual(found.depends_on, ("$.price_groups[0].components[0]", "$.price_groups[0].components[1]"))
        self.assertEqual(found.justification, made.occurrences[0].evidence)
        self.assertEqual(kinds(made), [(K.NORMAL_LIST, 0)])
        zero = offer(group(None, comp(IN, "0"), comp(OUT, "0")))
        self.assertEqual(kinds(zero), [(K.NORMAL_LIST, 0)])
        partial = offer(group(None, comp(IN, null()), comp(OUT, "6"), comp(CACHED, "1", EFFECTIVE)))
        components = partial.occurrences[0].state.price_groups[0].components
        (position,) = [i for i, item in enumerate(components) if item.dimension == OUT]
        self.assertEqual(only(partial, K.NORMAL_LIST).depends_on, (f"$.price_groups[0].components[{position}]",))
        many = offer(group(None, *(comp(Dimension(DimensionKind.OTHER, name), "1") for name in "abcdefghijkl")))
        self.assertEqual(only(many, K.NORMAL_LIST).depends_on,
                         tuple(sorted(f"$.price_groups[0].components[{i}]" for i in range(12))))
        self.assertEqual(only(many, K.NORMAL_LIST).depends_on[1], "$.price_groups[0].components[10]")

    def test_d9_a_list_price_that_is_not_known_is_withheld(self):
        for value in (missing(), null(), malformed("x"), unknown("u"), not_represented()):
            with self.subTest(state=value.state.name):
                self.assertEqual(kinds(offer(group(None, comp(IN, value), comp(OUT, value)))), [])
        self.assertEqual(kinds(offer(group(None, comp(IN, "1", EFFECTIVE), comp(OUT, "1", CLAIM)))), [])
        self.assertEqual(kinds(offer(PriceGroup(applies(), ()))), [])

    def test_the_justification_is_the_latest_observation(self):
        made = offer(snapshots=(1, 4, 9))
        self.assertEqual(len(made.occurrences[0].evidence), 3)
        for found in classify_occurrence(made, 0, RULES):
            self.assertEqual(found.justification, (ref(9, T0 + timedelta(hours=9)),))

    def test_discount_needs_list_and_effective_for_one_dimension(self):
        made = offer(group(None, comp(IN, "2"), comp(OUT, "6"), comp(IN, "1", EFFECTIVE), comp(OUT, "6", EFFECTIVE)))
        found = only(made, K.DISCOUNT)
        components = made.occurrences[0].state.price_groups[0].components
        expected = sorted(f"$.price_groups[0].components[{i}]" for i, item in enumerate(components)
                          if item.dimension == IN)
        self.assertEqual((found.group_index, found.rule_id, found.depends_on),
                         (0, "cls.discount.list_effective", tuple(expected)))
        self.assertEqual(kinds(made), [(K.NORMAL_LIST, 0), (K.DISCOUNT, 0)])
        both = offer(group(None, comp(IN, "2"), comp(OUT, "6"), comp(IN, "1", EFFECTIVE), comp(OUT, "5", EFFECTIVE)))
        self.assertEqual(len(only(both, K.DISCOUNT).depends_on), 4)
        mixed = offer(group(None, comp(IN, "2"), comp(OUT, "6"), comp(IN, "1", EFFECTIVE), comp(OUT, "7", EFFECTIVE)))
        self.assertEqual(len(only(mixed, K.DISCOUNT).depends_on), 2)
        to_zero = offer(group(None, comp(IN, "2"), comp(IN, "0", EFFECTIVE)))
        self.assertIn((K.DISCOUNT, 0), kinds(to_zero))

    def test_what_is_never_a_discount(self):
        cases = {
            "equal": (comp(IN, "2"), comp(IN, "2.0", EFFECTIVE)),
            "higher": (comp(IN, "2"), comp(IN, "3", EFFECTIVE)),
            "no list": (comp(IN, "1", EFFECTIVE),),
            "no effective": (comp(IN, "2"),),
            "other dimension": (comp(IN, "2"), comp(OUT, "1", EFFECTIVE)),
            "reference claim above": (comp(IN, "2"), comp(IN, "9", CLAIM)),
            "reference claim below list": (comp(IN, "2"), comp(IN, "1", CLAIM)),
            "reference claim below effective": (comp(IN, "9", CLAIM), comp(IN, "1", EFFECTIVE)),
            "effective unknown": (comp(IN, "2"), comp(IN, unknown("u"), EFFECTIVE)),
            "list null": (comp(IN, null()), comp(IN, "1", EFFECTIVE)),
            "other currency": (comp(IN, "2"), comp(IN, "1", EFFECTIVE, currency=known("EUR"))),
            "currency unknown": (comp(IN, "2", currency=missing()), comp(IN, "1", EFFECTIVE, currency=missing())),
            "other quantity": (comp(IN, "2"), comp(IN, "1", EFFECTIVE, unit=known(BillingUnit("token", 1000)))),
            "other unit kind": (comp(IN, "2"), comp(IN, "1", EFFECTIVE, unit=known(BillingUnit("request", 1)))),
            "unit unknown": (comp(IN, "2"), comp(IN, "1", EFFECTIVE, unit=null())),
        }
        for name, components in cases.items():
            with self.subTest(case=name):
                self.assertNotIn(K.DISCOUNT, [kind for kind, _ in kinds(offer(group(None, *components)))])
        across = offer(group(applies("realtime"), comp(IN, "2")), group(applies("batch"), comp(IN, "1", EFFECTIVE)))
        self.assertNotIn(K.DISCOUNT, [kind for kind, _ in kinds(across)])

    def test_pr7_uninterpreted_fields_never_classify(self):
        fields = (uninterpreted_field("$.discount_percent", "50"), uninterpreted_field("$.pricing.discount", {"x": 1}),
                  uninterpreted_field("$.fee", "0", FieldClass.CHARGE_POSSIBLE))
        made = offer(uninterpreted=fields, conditions=(Condition("tier", known("promo")),),
                     eligibility=(Eligibility(known("students"), ()),))
        self.assertEqual(kinds(made), [(K.NORMAL_LIST, 0)])

    def test_promotion_needs_an_established_promotion_reference(self):
        def program(reference, kind=ProgramReferenceKind.PROMOTION, established=True):
            return ProgramReference(reference, kind, established, provenance())

        made = offer(program_references=(program("spring"),))
        found = only(made, K.PROMOTION)
        self.assertEqual((found.group_index, found.rule_id, found.depends_on),
                         (None, "cls.promotion.established", ("$.program_references[0]",)))
        self.assertEqual(kinds(made), [(K.NORMAL_LIST, 0), (K.PROMOTION, None)])
        several = offer(program_references=(program("summer"), program("autumn", established=False),
                                            program("spring"), program("camp", ProgramReferenceKind.CAMPAIGN)))
        references = several.occurrences[0].state.program_references
        expected = tuple(f"$.program_references[{i}]" for i, item in enumerate(references)
                         if item.reference in ("spring", "summer"))
        self.assertEqual(only(several, K.PROMOTION).depends_on, expected)
        self.assertEqual(len(expected), 2)
        for references in ((program("spring", established=False),), (program("c", ProgramReferenceKind.CAMPAIGN),),
                           (program("p", ProgramReferenceKind.PRICE_PROGRAM),), ()):
            with self.subTest(references=references):
                self.assertEqual(kinds(offer(program_references=references)), [(K.NORMAL_LIST, 0)])
        two_groups = offer(group(applies("realtime")), group(applies("batch")), program_references=(program("x"),))
        self.assertEqual([kind for kind, _ in kinds(two_groups)].count(K.PROMOTION), 1)

    def test_time_limited_needs_a_known_end(self):
        def timed(restriction):
            return [kind for kind, _ in kinds(offer(group(applies(time=restriction))))]

        self.assertEqual(timed(window(known(T0), known(END))), [K.NORMAL_LIST, K.TIME_LIMITED, K.TIME_WINDOW])
        self.assertEqual(timed(window(end=known(END))), [K.NORMAL_LIST, K.TIME_LIMITED, K.TIME_WINDOW])
        found = only(offer(group(applies(time=window(end=known(END))))), K.TIME_LIMITED)
        self.assertEqual((found.group_index, found.rule_id, found.depends_on),
                         (0, "cls.time_limited", ("$.price_groups[0].applicability.time_restriction",)))
        self.assertEqual(timed(TimeRestriction.none()), [K.NORMAL_LIST])
        self.assertEqual(timed(window()), [K.NORMAL_LIST])
        cases = [window(known(T0)),                                   # AM-15 §2: start only
                 window(known(T0), null()), window(end=null()), window(end=malformed("soon")),
                 window(known(T0), unknown("u")),
                 window(null(), known(END)), window(malformed("x"), known(END)),   # an unresolved start
                 window(known(END), known(T0)), window(known(T0), known(T0)),      # end not after start
                 TimeRestriction.recurring("$.schedule"), TimeRestriction.unresolved("$.until", "null_boundary")]
        for restriction in cases:
            with self.subTest(restriction=restriction):
                self.assertNotIn(K.TIME_LIMITED, timed(restriction))

    def test_time_window_is_a_declared_bounded_or_recurring_restriction(self):
        def has_window(restriction):
            return (K.TIME_WINDOW, 0) in kinds(offer(group(applies(time=restriction))))

        for restriction in (window(known(T0), known(END)), window(known(T0)), window(end=known(END)),
                            window(end=null()), window(malformed("x")), window(known(END), known(T0)),
                            TimeRestriction.recurring("$.schedule")):
            with self.subTest(restriction=restriction):
                self.assertTrue(has_window(restriction))
        for restriction in (TimeRestriction.none(), window(), TimeRestriction.unresolved("$.until", "why")):
            with self.subTest(restriction=restriction):
                self.assertFalse(has_window(restriction))
        found = only(offer(group(applies(time=TimeRestriction.recurring("$.schedule")))), K.TIME_WINDOW)
        self.assertEqual((found.rule_id, found.depends_on),
                         ("cls.time_window", ("$.price_groups[0].applicability.time_restriction",)))

    def test_cs6_batch_and_service_tier_are_read_from_the_group(self):
        batch, realtime = applies("batch", "standard"), applies("realtime", "standard")
        made = offer(group(batch), group(realtime))
        found = only(made, K.BATCH)
        position = index_of(made, batch)
        self.assertEqual((found.group_index, found.rule_id, found.depends_on),
                         (position, "cls.batch", (f"$.price_groups[{position}].applicability.execution_mode",)))
        self.assertEqual(sorted(kinds(made), key=str), sorted([(K.NORMAL_LIST, 0), (K.NORMAL_LIST, 1),
                                                                (K.BATCH, position)], key=str))
        bare = offer(group(applies("batch")), group(applies()))
        self.assertEqual([kind for kind, _ in kinds(bare)].count(K.BATCH), 1)
        flex = offer(group(applies("realtime", "flex")))
        found = only(flex, K.SERVICE_TIER)
        self.assertEqual((found.group_index, found.rule_id, found.depends_on),
                         (0, "cls.service_tier", ("$.price_groups[0].applicability.service_tier",)))
        self.assertEqual(kinds(offer(group(applies("batch", "priority")))),
                         [(K.NORMAL_LIST, 0), (K.BATCH, 0), (K.SERVICE_TIER, 0)])
        for mode in ("realtime", "BATCH", "Batch", "deferred", None, null(), unknown("u"), known(Decimal("1")),
                     known(True)):
            with self.subTest(mode=mode):
                self.assertNotIn(K.BATCH, [kind for kind, _ in kinds(offer(group(applies(mode, "standard"))))])
        for tier in ("standard", None, missing(), malformed("x"), known(7)):
            with self.subTest(tier=tier):
                self.assertNotIn(K.SERVICE_TIER, [kind for kind, _ in kinds(offer(group(applies("realtime", tier))))])
        self.assertIn(K.SERVICE_TIER, [kind for kind, _ in kinds(offer(group(applies(None, "Standard"))))])
        product = offer(key=OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", ProductDiscriminator(
            DiscriminatorKind.EXECUTION_MODE_PRODUCT, "batch")))
        self.assertEqual(kinds(product), [(K.NORMAL_LIST, 0)])

    def test_overlap_and_order(self):
        cheap = applies("batch", "flex", time=window(known(T0), known(END)))
        made = offer(group(cheap, comp(IN, "2"), comp(IN, "1", EFFECTIVE)), group(applies("realtime", "standard")),
                     program_references=(ProgramReference("spring", ProgramReferenceKind.PROMOTION, True,
                                                          provenance()),))
        first, second = index_of(made, cheap), index_of(made, applies("realtime", "standard"))
        self.assertEqual(kinds(made), [
            *sorted([(K.NORMAL_LIST, first), (K.NORMAL_LIST, second)], key=lambda item: item[1]),
            (K.DISCOUNT, first), (K.PROMOTION, None), (K.TIME_LIMITED, first), (K.BATCH, first),
            (K.SERVICE_TIER, first), (K.TIME_WINDOW, first)])
        self.assertNotIn(K.FREE, [kind for kind, _ in kinds(made)])
        for found in classify_occurrence(made, 0, RULES):
            self.assertEqual((found.offer_id, found.occurrence_index), (made.offer_id, 0))
            self.assertEqual(found.depends_on, tuple(sorted(set(found.depends_on))))

    def test_only_enabled_rules_classify(self):
        cheap = applies("batch", "flex", time=window(known(T0), known(END)))
        made = offer(group(cheap, comp(IN, "2"), comp(IN, "1", EFFECTIVE)),
                     program_references=(ProgramReference("spring", ProgramReferenceKind.PROMOTION, True,
                                                          provenance()),))
        everything = classify_occurrence(made, 0, RULES)
        self.assertEqual([item.kind for item in everything],
                         [K.NORMAL_LIST, K.DISCOUNT, K.PROMOTION, K.TIME_LIMITED, K.BATCH, K.SERVICE_TIER,
                          K.TIME_WINDOW])
        self.assertEqual(classify_occurrence(made, 0, ()), ())
        for rule, expected in zip(RULES, everything):
            with self.subTest(rule=rule.rule_id):
                self.assertEqual(classify_occurrence(made, 0, (rule,)), (expected,))
                self.assertEqual((expected.rule_id, expected.rule_version), (rule.rule_id, rule.version))
        self.assertEqual(classify_occurrence(made, 0, tuple(reversed(RULES))), everything)
        self.assertEqual(classify_occurrence(made, 0, (RULE_BATCH, RULE_NORMAL_LIST)), (everything[0], everything[4]))

    def test_arguments(self):
        made = offer()
        for bad in [("x", 0, RULES), (made, "0", RULES), (made, True, RULES), (made, 0, list(RULES)),
                    (made, 0, ("cls.batch",)), (made, 0, None)]:
            with self.subTest(bad=repr(bad[1:])[:50]), self.assertRaises(TypeError): classify_occurrence(*bad)
        for bad in [(made, 1, RULES), (made, -1, RULES), (made, 0, (RULE_BATCH, RULE_BATCH)),
                    (made, 0, (ClassificationRule("cls.batch", 2),)),
                    (made, 0, (ClassificationRule("cls.free.discovery", 1),)),
                    (made, 0, RULES + (ClassificationRule("fictional-rule", 1),))]:
            with self.subTest(bad=repr(bad[1:])[:50]), self.assertRaises(ValueError): classify_occurrence(*bad)

    def test_a_known_value_of_the_wrong_kind_is_a_programming_error(self):
        for amount in (known("2"), known(2), known(True)):
            with self.subTest(amount=amount.value), self.assertRaises(TypeError):
                classify_occurrence(offer(group(None, comp(IN, amount))), 0, RULES)
        with self.assertRaises(ValueError):
            classify_occurrence(offer(group(None, comp(IN, known(Decimal("-1"))))), 0, RULES)
        pair = lambda **kwargs: offer(group(None, comp(IN, "2"), comp(IN, "1", EFFECTIVE, **kwargs)))
        with self.assertRaises(TypeError): classify_occurrence(pair(currency=known(840)), 0, RULES)
        with self.assertRaises(TypeError): classify_occurrence(pair(unit=known("per_million")), 0, RULES)
        with self.assertRaises(TypeError):
            classify_occurrence(offer(group(applies(time=window(end=known("2026-12-01"))))), 0, RULES)
        self.assertEqual(kinds(offer(group(None, comp(IN, "2", currency=known(840)))), (RULE_NORMAL_LIST,)),
                         [(K.NORMAL_LIST, 0)])

    def test_history_is_classified_occurrence_by_occurrence(self):
        key = OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", None)
        identity = offer_id(key)
        states = [build_offer_state(identity, price_groups=(group(applies(mode)),)) for mode in ("batch", "realtime")]
        occurrences = tuple(
            StateOccurrence(identity, i, state, state.content_digest, i + 1, T0 + timedelta(hours=i), i + 1,
                            T0 + timedelta(hours=i), 0, CloseReason.OPEN if i else CloseReason.CONTENT_CHANGED,
                            (ref(i + 1, T0 + timedelta(hours=i)),)) for i, state in enumerate(states))
        made = Offer(key, identity, ModelRef("s", "s.api", "m", missing()), occurrences, Presence.PRESENT)
        first, second = (classify_occurrence(made, i, RULES) for i in (0, 1))
        self.assertEqual([(item.kind, item.occurrence_index) for item in first], [(K.NORMAL_LIST, 0), (K.BATCH, 0)])
        self.assertEqual([(item.kind, item.occurrence_index) for item in second], [(K.NORMAL_LIST, 1)])
        self.assertEqual(first[0].justification, (ref(1, T0),))
        self.assertEqual(second[0].justification, (ref(2, T0 + timedelta(hours=1)),))

    def test_the_module_is_pure(self):
        tree = ast.parse(Path(classify.__file__).read_text(encoding="utf-8"))
        self.assertEqual([node for node in ast.walk(tree) if isinstance(node, (ast.Try, ast.ExceptHandler))], [])
        calls = {node.func.id for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"isinstance", "float", "print", "open"})
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        arguments = {arg.arg for node in ast.walk(tree) if isinstance(node, ast.arguments)
                     for arg in node.args + node.kwonlyargs}
        self.assertNotIn("now", names | arguments)


class IdentityTests(unittest.TestCase):
    """OI-3 to OI-6 and FD-16 at the level of states: what changes is content and classification, never identity."""

    def changed(self, first, second):
        self.assertEqual(first.offer_id, second.offer_id)
        self.assertEqual(first.offer_key, second.offer_key)
        self.assertNotEqual(first.occurrences[0].content_digest, second.occurrences[0].content_digest)
        return kinds(first), kinds(second)

    def test_oi3_a_promotion_reference_changes(self):
        def promoted(reference):
            return offer(program_references=(ProgramReference(reference, ProgramReferenceKind.PROMOTION, True,
                                                              provenance()),))

        before, after = self.changed(promoted("spring"), promoted("summer"))
        self.assertEqual(before, after)
        self.assertEqual(before, [(K.NORMAL_LIST, 0), (K.PROMOTION, None)])
        added = self.changed(offer(), promoted("spring"))
        self.assertEqual(added, ([(K.NORMAL_LIST, 0)], [(K.NORMAL_LIST, 0), (K.PROMOTION, None)]))

    def test_oi4_campaign_dates_change(self):
        def dated(end):
            return offer(group(applies(time=window(known(T0), known(end)))))

        before, after = self.changed(dated(END), dated(END + timedelta(days=1)))
        self.assertEqual(before, after)
        self.assertIn((K.TIME_LIMITED, 0), before)

    def test_oi5_oi6_context_band_and_eligibility_change(self):
        def banded(band):
            applicability = dataclasses.replace(applies(), context_band=known(band))
            return offer(group(applicability))

        self.assertEqual(self.changed(banded("0-200k"), banded("200k+")), ([(K.NORMAL_LIST, 0)],) * 2)
        self.assertEqual(self.changed(offer(eligibility=(Eligibility(known("students"), ()),)),
                                      offer(eligibility=(Eligibility(known("enterprise"), ()),))),
                         ([(K.NORMAL_LIST, 0)],) * 2)

    def test_fd16_classifications_come_and_go_without_touching_identity(self):
        plain = offer()
        discounted = offer(group(None, comp(IN, "2"), comp(OUT, "6"), comp(IN, "1", EFFECTIVE)))
        zero = offer(group(None, comp(IN, "0"), comp(OUT, "0")))
        self.assertEqual(self.changed(plain, discounted), ([(K.NORMAL_LIST, 0)], [(K.NORMAL_LIST, 0), (K.DISCOUNT, 0)]))
        self.changed(plain, zero)
        self.assertEqual((zero_rate_facts(plain, 0, PRIMARY), len(zero_rate_facts(zero, 0, PRIMARY))), ((), 1))


class ZeroRateFactTests(unittest.TestCase):
    def facts(self, *components, required=PRIMARY, applicability=None):
        return zero_rate_facts(offer(group(applicability, *components)), 0, required)

    def test_all_primary_rates_zero(self):
        made = offer(group(None, comp(IN, "0"), comp(OUT, "0.000")))
        self.assertEqual(zero_rate_facts(made, 0, PRIMARY), (ZeroRateFact(made.offer_id, 0, 0, (IN, OUT), (), ()),))

    def test_fd8_input_zero_output_not_known(self):
        for value in (null(), missing(), malformed("x"), unknown("u"), not_represented()):
            with self.subTest(state=value.state.name):
                (found,) = self.facts(comp(IN, "0"), comp(OUT, value))
                self.assertEqual((found.zero_dimensions, found.nonzero_known_dimensions,
                                  found.unresolved_required_dimensions), ((IN,), (), (OUT,)))
        (absent,) = self.facts(comp(IN, "0"))
        self.assertEqual(absent.unresolved_required_dimensions, (OUT,))

    def test_fd19_no_zero_means_no_fact(self):
        self.assertEqual(self.facts(comp(IN, "2"), comp(OUT, "6")), ())
        self.assertEqual(self.facts(comp(IN, null()), comp(OUT, missing())), ())
        self.assertEqual(self.facts(comp(IN, "0.0000001"), comp(OUT, "6")), ())
        self.assertEqual(zero_rate_facts(offer(PriceGroup(applies(), ())), 0, PRIMARY), ())
        self.assertEqual(zero_rate_facts(offer(uninterpreted=(uninterpreted_field("$.pricing.request", "0"),)), 0,
                                         PRIMARY), ())

    def test_fd7_a_zero_outside_the_primary_scope_is_still_a_fact(self):
        (found,) = self.facts(comp(IN, "2"), comp(OUT, unknown("u")), comp(CACHED, "0"), comp(REQUEST, null()))
        self.assertEqual((found.zero_dimensions, found.nonzero_known_dimensions, found.unresolved_required_dimensions),
                         ((CACHED,), (IN,), (OUT,)))

    def test_the_rate_of_a_dimension_is_effective_where_there_is_one(self):
        (found,) = self.facts(comp(IN, "2"), comp(IN, "0", EFFECTIVE), comp(OUT, "0"), comp(OUT, "3", EFFECTIVE))
        self.assertEqual((found.zero_dimensions, found.nonzero_known_dimensions), ((IN,), (OUT,)))
        self.assertEqual(self.facts(comp(IN, "0"), comp(IN, unknown("u"), EFFECTIVE), comp(OUT, "6")), ())
        self.assertEqual(self.facts(comp(IN, "0", CLAIM), comp(OUT, "0", CLAIM)), ())
        (claim,) = self.facts(comp(IN, "0"), comp(OUT, "5", CLAIM))
        self.assertEqual((claim.zero_dimensions, claim.unresolved_required_dimensions), ((IN,), (OUT,)))

    def test_required_dimensions(self):
        (found,) = self.facts(comp(CACHED, "0"), comp(IN, "0"), comp(REQUEST, "0"), comp(OUT, "0"))
        self.assertEqual(found.zero_dimensions, (IN, OUT, CACHED, REQUEST))
        (found,) = self.facts(comp(IN, "0"), comp(OUT, null()), required=())
        self.assertEqual((found.zero_dimensions, found.unresolved_required_dimensions), ((IN,), ()))
        (found,) = self.facts(comp(IN, "0"), required=(REQUEST, OUT, IN))
        self.assertEqual(found.unresolved_required_dimensions, (OUT, REQUEST))
        names = [Dimension(DimensionKind.OTHER, name) for name in "dbca"]
        (found,) = self.facts(comp(IN, "0"), *(comp(name, "0") for name in names), required=())
        self.assertEqual(found.zero_dimensions, (IN, *sorted(names, key=lambda item: item.other)))

    def test_one_fact_per_group_with_a_zero(self):
        free, paid, mixed = applies("batch"), applies("realtime"), applies("deferred")
        made = offer(group(free, comp(IN, "0"), comp(OUT, "0")), group(paid, comp(IN, "2"), comp(OUT, "6")),
                     group(mixed, comp(IN, "0"), comp(OUT, "6")))
        found = zero_rate_facts(made, 0, PRIMARY)
        self.assertEqual([item.group_index for item in found], sorted(index_of(made, a) for a in (free, mixed)))
        by_group = {item.group_index: item for item in found}
        self.assertEqual(by_group[index_of(made, free)].zero_dimensions, (IN, OUT))
        self.assertEqual((by_group[index_of(made, mixed)].zero_dimensions,
                          by_group[index_of(made, mixed)].nonzero_known_dimensions), ((IN,), (OUT,)))

    def test_a_zero_rate_fact_is_not_a_classification(self):
        made = offer(group(None, comp(IN, "0"), comp(OUT, "0")))
        self.assertEqual(kinds(made), [(K.NORMAL_LIST, 0)])
        self.assertNotIn("FREE", [field.name.upper() for field in dataclasses.fields(ZeroRateFact)])

    def test_arguments(self):
        made = offer()
        for bad in [("x", 0, PRIMARY), (made, "0", PRIMARY), (made, 0, [IN]), (made, 0, (DimensionKind.INPUT_TOKENS,)),
                    (made, 0, None)]:
            with self.subTest(bad=repr(bad[1:])[:50]), self.assertRaises(TypeError): zero_rate_facts(*bad)
        for bad in [(made, 1, PRIMARY), (made, -1, PRIMARY), (made, 0, (IN, IN))]:
            with self.subTest(bad=repr(bad[1:])[:50]), self.assertRaises(ValueError): zero_rate_facts(*bad)
        with self.assertRaises(TypeError): zero_rate_facts(offer(group(None, comp(IN, known(0)))), 0, PRIMARY)
        with self.assertRaises(ValueError):
            zero_rate_facts(offer(group(None, comp(IN, known(Decimal("-0.1"))))), 0, PRIMARY)


class UnresolvedProgramTests(unittest.TestCase):
    def test_oi8_an_unestablished_program_is_reported_and_never_splits_the_offer(self):
        def program(reference, kind, established):
            return ProgramReference(reference, kind, established, provenance())

        references = (program("spring", ProgramReferenceKind.PROMOTION, False),
                      program("camp", ProgramReferenceKind.CAMPAIGN, False),
                      program("tier-b", ProgramReferenceKind.PRICE_PROGRAM, False),
                      program("summer", ProgramReferenceKind.PROMOTION, True))
        made, plain = offer(program_references=references), offer()
        found = unresolved_program_facts(made, 0)
        stored = made.occurrences[0].state.program_references
        self.assertEqual(found, tuple(UnresolvedProgramFact(made.offer_id, 0, item.reference, item.kind)
                                      for item in stored if not item.established_meaning))
        self.assertEqual({item.reference for item in found}, {"spring", "camp", "tier-b"})
        self.assertEqual({item.code for item in found}, {"program_applicability_unresolved"})
        self.assertEqual(made.offer_id, plain.offer_id)
        self.assertEqual(len(made.occurrences[0].state.price_groups), 1)
        self.assertEqual(only(made, K.PROMOTION).depends_on,
                         tuple(f"$.program_references[{i}]" for i, item in enumerate(stored)
                               if item.reference == "summer"))
        self.assertEqual(unresolved_program_facts(plain, 0), ())
        established = offer(program_references=(program("summer", ProgramReferenceKind.PROMOTION, True),))
        self.assertEqual(unresolved_program_facts(established, 0), ())

    def test_arguments(self):
        made = offer()
        for bad in [("x", 0), (made, "0"), (made, None)]:
            with self.assertRaises(TypeError): unresolved_program_facts(*bad)
        for bad in [(made, 1), (made, -1)]:
            with self.assertRaises(ValueError): unresolved_program_facts(*bad)


class ProductionPolicyTests(unittest.TestCase):
    """The two production policies' offers, classified with every rule enabled (PR-1, PR-7)."""

    def classified(self, provider, frame):
        report = interpret_frames({provider: (frame,)}, now=frame.snapshot.completed_at)
        result = {}
        for made in report.offers:
            name = made.offer_key.exact_provider_catalog_id
            result[name] = ([item.kind for item in classify_occurrence(made, 0, RULES)], made)
        return result

    def test_pr1_openrouter_fixture(self):
        records = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"]
        made = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                              {"acquisition_contract": "openrouter-models-v1", "total_count": len(records)})
        parsed = openrouter_parser.parse_catalog(json.dumps({"data": records}), observed_at=T0, source=made)
        self.assertTrue(parsed.accepted)
        rows = tuple(ObservationRecord(1, o.offering_id, T0, o.input_usd_per_million, o.output_usd_per_million,
                                       o.unsupported_pricing, o.raw_offering, None) for o in parsed.observations)
        found = self.classified("openrouter", SnapshotFrame(SnapshotRecord(1, "openrouter", T0, T0, made), rows))
        self.assertEqual({name: kinds_found for name, (kinds_found, _) in found.items()}, {
            "example/model": [K.NORMAL_LIST], "example/model:free": [K.NORMAL_LIST],
            "example/model:extended": [], "Example/Model": [K.NORMAL_LIST], "example/unknown": []})
        primary = tuple(Dimension(kind, None) for kind in openrouter.PRIMARY_SCOPE)
        facts = {name: zero_rate_facts(made_offer, 0, primary) for name, (_, made_offer) in found.items()}
        free = found["example/model:free"][1]
        self.assertEqual(facts["example/model:free"], (ZeroRateFact(free.offer_id, 0, 0, (IN, OUT), (), ()),))
        self.assertEqual([name for name, value in facts.items() if value], ["example/model:free"])
        self.assertEqual(len(found["example/model"][1].occurrences[0].state.uninterpreted), 4)
        for name, (_, made_offer) in found.items():
            self.assertEqual(unresolved_program_facts(made_offer, 0), ())

    def test_pr7_cheaper_inference_v1(self):
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
        raw = [dict(id="A", model_type="text", input_per_million="1", output_per_million="2", discount_percent="50",
                    reference_input_per_million="2", reference_output_per_million="4"),
               dict(id="B", model_type="text", input_per_million="0", output_per_million="0", discount_percent="100",
                    available_until=None),
               dict(id="C", model_type="text", input_per_million="0", output_per_million="2", discount_percent="0")]
        parsed = legacy.parse_catalog(json.dumps({"models": raw}), observed_at=T0, source=source)
        self.assertTrue(parsed.accepted)
        rows = tuple(ObservationRecord(1, o.offering_id, o.observed_at, None, None, o.unsupported_pricing,
                                       o.raw_offering, o.advertised_quote) for o in parsed.observations)
        found = self.classified(legacy.STREAM_ID, SnapshotFrame(SnapshotRecord(1, legacy.STREAM_ID, T0, T0, source),
                                                                rows))
        self.assertEqual({name: kinds_found for name, (kinds_found, _) in found.items()},
                         {"A": [K.NORMAL_LIST], "B": [K.NORMAL_LIST], "C": [K.NORMAL_LIST]})
        primary = tuple(Dimension(kind, None) for kind in ci_v1.PRIMARY_SCOPE)
        facts = {name: zero_rate_facts(made_offer, 0, primary) for name, (_, made_offer) in found.items()}
        self.assertEqual(facts["A"], ())
        self.assertEqual([(f.zero_dimensions, f.nonzero_known_dimensions, f.unresolved_required_dimensions)
                          for f in facts["B"]], [((IN, OUT), (), ())])
        self.assertEqual([(f.zero_dimensions, f.nonzero_known_dimensions) for f in facts["C"]], [((IN,), (OUT,))])


if __name__ == "__main__":
    unittest.main()
