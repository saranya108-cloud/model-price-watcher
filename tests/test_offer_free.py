"""Gate 1b U6c: FREE discovery (AM-1 to AM-6, AM-16; FD-1 to FD-18, FD-20, PR-8 and the FREE half of PR-1)."""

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
from model_price_watcher.offers import free
from model_price_watcher.offers.classify import RULES, classify_occurrence, zero_rate_facts
from model_price_watcher.offers.free import (
    RULE_FREE, FreeRules, OverageRule, assess_free, free_classification, free_deal_reason, free_discovery,
)
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.interpret import evaluate_offer, interpret_frames
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, ApplicabilityState, BillingScope, BillingUnit, ChargeScope, Classification,
    ClassificationKind, CloseReason, CommercialRole, Condition, Dimension, DimensionKind, Eligibility, FreeAssurance,
    FreeBasisKind, FreeDealReason, FreeDiscovery, FreeWarningCode, FreshnessState, ModelRef, Offer, OfferKey,
    Presence, PriceComponent, PriceGroup, ProgramReference, ProgramReferenceKind, SnapshotOutcome, StateOccurrence,
    TimeRestriction, UsageLimit,
)
from model_price_watcher.offers.policies import ci_v1, openrouter
from model_price_watcher.offers.registry import POLICY_MANIFEST, ClassificationRule
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, malformed,
    missing, not_represented, null, uninterpreted, unknown,
)
from model_price_watcher.providers import openrouter as openrouter_parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
SEEN = T0 + HOUR
END = T0 + timedelta(days=7)
W = FreeWarningCode
VERIFIED, QUALIFIED, POSSIBLE = FreeAssurance.VERIFIED, FreeAssurance.QUALIFIED, FreeAssurance.POSSIBLE
LIST, EFFECTIVE, CLAIM = CommercialRole.LIST, CommercialRole.EFFECTIVE, CommercialRole.REFERENCE_CLAIM
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
CACHED = Dimension(DimensionKind.CACHED_INPUT_READ, None)
REQUEST = Dimension(DimensionKind.REQUEST, None)
IMAGE = Dimension(DimensionKind.IMAGE, None)
PER_MILLION = known(BillingUnit("token", 1000000))
POLICY = PolicyRef("mpw-test-free", 1)
COMPLETE = BillingScope("test_complete_scope", "$.pricing", True)
PARTIAL = BillingScope("test_partial_scope", None, False)
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_catalog.json"
G0 = "$.price_groups[0]"
TIME0 = G0 + ".applicability.time_restriction"


def rules(scope=COMPLETE, *, primary=(IN, OUT), required=(), overage=(), modifiers=()):
    return FreeRules(primary, scope, required, overage, modifiers)


RULES_COMPLETE = rules()


def ref(snapshot_id=1, observed_at=SEEN, catalog="m"):
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot_id, catalog, "test", "https://example.test/c", None,
                       "$", observed_at)


def provenance():
    return ProvenanceRecord((ref(),), Origin(OriginKind.SOURCE_DECLARED, None), POLICY, None, "t.rule", ())


def comp(dimension, amount, role=LIST):
    """A component; ``amount`` is a Value, or text for a KNOWN Decimal."""
    value = known(Decimal(amount)) if type(amount) is str else amount
    return PriceComponent(dimension, role, value, known("USD"), PER_MILLION, provenance())


def applies(time=None, mode=None):
    return Applicability(not_represented() if mode is None else known(mode), not_represented(), not_represented(),
                         not_represented(), not_represented(), not_represented(), time or TimeRestriction.none())


def group(*components, time=None, mode=None):
    """A price group; with no components it has zero input and output list rates."""
    return PriceGroup(applies(time, mode), components or (comp(IN, "0"), comp(OUT, "0")))


def limit(quantity="1000", period="day", metric="requests"):
    """A usage limit; text makes a field KNOWN, a Value is used as it is."""
    return UsageLimit(metric, known(Decimal(quantity)) if type(quantity) is str else quantity,
                      known(period) if type(period) is str else period, provenance())


def field(name, retained="0"):
    return uninterpreted_field(name, retained, FieldClass.TERMS_POSSIBLE)


def offer(*groups, key=None, observations=1, **content):
    """A PRESENT offer with one open occurrence of this state, observed hourly from SEEN."""
    key = key or OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", None)
    identity = offer_id(key)
    state = build_offer_state(identity, price_groups=groups or (group(),), **content)
    evidence = tuple(ref(number + 1, SEEN + number * HOUR) for number in range(observations))
    occurrence = StateOccurrence(identity, 0, state, state.content_digest, 1, SEEN, evidence[-1].snapshot_id,
                                 evidence[-1].observed_at, 0, CloseReason.OPEN, evidence)
    return Offer(key, identity, ModelRef(key.seller_id, key.commercial_channel_id, key.exact_provider_catalog_id,
                                         missing()), (occurrence,), Presence.PRESENT)


def only(made, with_rules=RULES_COMPLETE):
    (found,) = assess_free(made, 0, with_rules)
    return found


def codes(assessment):
    return [item.code for item in assessment.warnings]


def one(assessment, code):
    (found,) = [item for item in assessment.warnings if item.code is code]
    return found


def window(start=missing(), end=missing()):
    return TimeRestriction.bounded(start, end, missing())


def index_of(made, wanted):
    groups = made.occurrences[0].state.price_groups
    (found,) = [index for index, item in enumerate(groups) if item == wanted]
    return found


class BasisTests(unittest.TestCase):
    """AM-3 step 1 and step 3: when a group is FREE at all."""

    def test_fd1_the_whole_scope_known_zero_is_verified(self):
        made = offer(usage_limits=(limit(),))
        self.assertEqual(codes(only(made)), [W.USAGE_LIMITED])
        found = only(offer())
        self.assertIs(found.assurance, VERIFIED)
        self.assertEqual((found.offer_id, found.occurrence_index, found.group_index), (offer().offer_id, 0, 0))
        self.assertIs(found.basis_kind, FreeBasisKind.ZERO_PRIMARY_RATES)
        self.assertEqual(found.basis_components, (G0 + ".components[0]", G0 + ".components[1]"))
        self.assertEqual(found.asserted_scope, COMPLETE)
        self.assertEqual((found.rule_id, found.rule_version), ("cls.free.discovery", 1))
        self.assertEqual(found.justification, (ref(),))
        self.assertEqual(only(offer(observations=3)).justification, (ref(3, SEEN + 2 * HOUR),))

    def test_fd6_an_unknown_primary_rate_never_supplies_a_zero(self):
        for value in (null(), missing(), malformed("0"), unknown("why"), not_represented(),
                      uninterpreted("$.pricing.prompt")):
            for components in ((comp(IN, value), comp(OUT, "0")), (comp(IN, "0"), comp(OUT, value))):
                self.assertEqual(assess_free(offer(group(*components)), 0, RULES_COMPLETE), (), msg=value.state)
        self.assertEqual(assess_free(offer(group(comp(OUT, "0"))), 0, RULES_COMPLETE), ())
        retained = offer(group(comp(IN, null()), comp(OUT, null())),
                         uninterpreted=(field('$.pricing["prompt"]', "0"), field('$.pricing["completion"]', "0")))
        self.assertEqual(assess_free(retained, 0, RULES_COMPLETE), ())

    def test_a_known_nonzero_primary_rate_is_not_free(self):
        for components in ((comp(IN, "0"), comp(OUT, "0.000001")), (comp(IN, "2"), comp(OUT, "0"))):
            self.assertEqual(assess_free(offer(group(*components)), 0, RULES_COMPLETE), ())

    def test_fd7_a_zero_outside_the_primary_scope_is_no_basis(self):
        made = offer(group(comp(IN, "2"), comp(OUT, "6"), comp(CACHED, "0")))
        self.assertEqual(assess_free(made, 0, RULES_COMPLETE), ())
        self.assertEqual(len(zero_rate_facts(made, 0, (IN, OUT))), 1)
        self.assertEqual(len(assess_free(made, 0, rules(primary=(CACHED,)))), 1)

    def test_fd8_input_zero_and_output_unknown(self):
        made = offer(group(comp(IN, "0"), comp(OUT, null())))
        self.assertEqual(assess_free(made, 0, RULES_COMPLETE), ())
        (fact,) = zero_rate_facts(made, 0, (IN, OUT))
        self.assertEqual((fact.zero_dimensions, fact.unresolved_required_dimensions), ((IN,), (OUT,)))

    def test_the_rate_is_the_effective_component_where_there_is_one(self):
        discounted = offer(group(comp(IN, "2"), comp(IN, "0", EFFECTIVE), comp(OUT, "0")))
        found = only(discounted)
        effective = index_of_component(discounted, IN, EFFECTIVE)
        self.assertIn(f"{G0}.components[{effective}]", found.basis_components)
        self.assertNotIn(W.KNOWN_ADDITIONAL_CHARGE, codes(found))
        raised = offer(group(comp(IN, "0"), comp(IN, "2", EFFECTIVE), comp(OUT, "0")))
        self.assertEqual(assess_free(raised, 0, RULES_COMPLETE), ())
        claimed = offer(group(comp(IN, "0", CLAIM), comp(OUT, "0", CLAIM)))
        self.assertEqual(assess_free(claimed, 0, RULES_COMPLETE), ())
        beside = offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "5", CLAIM)))
        self.assertEqual(codes(only(beside)), [W.USAGE_LIMIT_UNKNOWN])

    def test_am3_3_a_declared_rate_modifier_that_is_not_interpreted_undermines_the_claim(self):
        made = offer(uninterpreted=(field('$.pricing["multiplier"]', "2"), field('$.pricing["note"]', "x")))
        self.assertEqual(len(assess_free(made, 0, RULES_COMPLETE)), 1)
        self.assertEqual(assess_free(made, 0, rules(modifiers=('$.pricing["multiplier"]',))), ())
        self.assertEqual(len(assess_free(made, 0, rules(modifiers=('$.pricing["absent"]',)))), 1)

    def test_one_assessment_per_qualifying_group_in_group_order(self):
        paid = group(comp(IN, "2"), comp(OUT, "6"), mode="batch")
        free_now = group()
        free_later = group(time=window(end=known(END)))
        made = offer(paid, free_now, free_later)
        found = assess_free(made, 0, RULES_COMPLETE)
        self.assertEqual([item.group_index for item in found],
                         sorted([index_of(made, free_now), index_of(made, free_later)]))
        by_group = {item.group_index: item for item in found}
        self.assertEqual(codes(by_group[index_of(made, free_now)]), [W.USAGE_LIMIT_UNKNOWN])
        self.assertEqual(codes(by_group[index_of(made, free_later)]), [W.USAGE_LIMIT_UNKNOWN, W.TEMPORARY_FREE])
        pointer = f"$.price_groups[{index_of(made, free_later)}].applicability.time_restriction"
        self.assertEqual(one(by_group[index_of(made, free_later)], W.TEMPORARY_FREE).depends_on, (pointer,))


def index_of_component(made, dimension, role):
    components = made.occurrences[0].state.price_groups[0].components
    (found,) = [index for index, item in enumerate(components)
                if item.dimension == dimension and item.commercial_role is role]
    return found


class ChargeWarningTests(unittest.TestCase):
    """AM-3 step 4 and AM-2: what limits the completeness of a zero claim."""

    def test_fd5_uninterpreted_fields_in_scope_make_it_possible(self):
        made = offer(uninterpreted=(field('$.pricing["request"]'), field('$.pricing["image"]'), field("$.name")))
        found = only(made)
        self.assertIs(found.assurance, POSSIBLE)
        self.assertEqual(codes(found), [W.ADDITIONAL_CHARGES_UNRESOLVED, W.USAGE_LIMIT_UNKNOWN])
        warning = one(found, W.ADDITIONAL_CHARGES_UNRESOLVED)
        paths = [item.field_path for item in made.occurrences[0].state.uninterpreted]
        self.assertEqual(paths, ["$.name", '$.pricing["image"]', '$.pricing["request"]'])
        self.assertEqual(warning.depends_on, ("$.uninterpreted[1]", "$.uninterpreted[2]"))
        self.assertIs(warning.cap, POSSIBLE)
        self.assertEqual(found.unresolved, ("$.uninterpreted[1]", "$.uninterpreted[2]", "$.usage_limits"))

    def test_what_is_inside_a_scope(self):
        names = ("$.pricing", "$.pricing.request", '$.pricing["request"]', "$.pricing2", "$.pricingx.a", "$.other")
        made = offer(uninterpreted=tuple(field(name) for name in names))
        paths = [item.field_path for item in made.occurrences[0].state.uninterpreted]
        inside = lambda scope: [paths[int(pointer[len("$.uninterpreted["):-1])] for pointer in
                                one(only(made, rules(scope)), W.ADDITIONAL_CHARGES_UNRESOLVED).depends_on]
        self.assertEqual(sorted(inside(COMPLETE)), ["$.pricing", "$.pricing.request", '$.pricing["request"]'])
        self.assertEqual(sorted(inside(BillingScope("all", None, True))), sorted(names))
        outside = offer(uninterpreted=(field("$.other"),))
        self.assertIs(only(outside).assurance, VERIFIED)

    def test_fd9_a_known_charge_is_disclosed_with_its_amount(self):
        made = offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "0.01")))
        found = only(made)
        self.assertIs(found.assurance, POSSIBLE)
        warning = one(found, W.KNOWN_ADDITIONAL_CHARGE)
        self.assertEqual((warning.dimensions, warning.amount, warning.charge_scope, warning.cap),
                         ((REQUEST,), Decimal("0.01"), ChargeScope.WITHIN_FREE_SCOPE, POSSIBLE))
        self.assertEqual(warning.depends_on, (f"{G0}.components[{index_of_component(made, REQUEST, LIST)}]",))
        self.assertNotIn(warning.depends_on[0], found.unresolved)
        two = only(offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "0.01"), comp(IMAGE, "0.02"))))
        self.assertEqual({item.dimensions: item.amount for item in two.warnings
                          if item.code is W.KNOWN_ADDITIONAL_CHARGE},
                         {(REQUEST,): Decimal("0.01"), (IMAGE,): Decimal("0.02")})
        self.assertEqual(len(two.warnings), 3)
        effective = only(offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "5"),
                                     comp(REQUEST, "3", EFFECTIVE))))
        self.assertEqual(one(effective, W.KNOWN_ADDITIONAL_CHARGE).amount, Decimal("3"))
        waived = only(offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "5"),
                                  comp(REQUEST, "0", EFFECTIVE))))
        self.assertIs(waived.assurance, VERIFIED)

    def test_fd10_an_incomplete_scope_is_partial_zero_rate_only(self):
        made = offer(group(comp(IN, "0"), comp(OUT, "0"), comp(CACHED, "0"), comp(REQUEST, "1")))
        found = only(made, rules(PARTIAL))
        self.assertIs(found.assurance, POSSIBLE)
        warning = one(found, W.PARTIAL_ZERO_RATE_ONLY)
        self.assertEqual((warning.dimensions, warning.scope_code, warning.cap),
                         ((IN, OUT, CACHED), "test_partial_scope", POSSIBLE))
        self.assertEqual(warning.depends_on, tuple(sorted(
            f"{G0}.components[{index_of_component(made, dimension, LIST)}]" for dimension in (IN, OUT, CACHED))))
        self.assertEqual(found.asserted_scope, PARTIAL)
        self.assertEqual(found.basis_components, tuple(sorted(
            f"{G0}.components[{index_of_component(made, dimension, LIST)}]" for dimension in (IN, OUT))))
        self.assertEqual(found.unresolved, ("$.usage_limits",))
        self.assertNotIn(W.PARTIAL_ZERO_RATE_ONLY, codes(only(made)))
        self.assertEqual(codes(only(offer(), rules(PARTIAL))), [W.USAGE_LIMIT_UNKNOWN, W.PARTIAL_ZERO_RATE_ONLY])

    def test_a_billable_dimension_that_is_not_known_makes_the_scope_incomplete(self):
        made = offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, null()), comp(CACHED, "0", CLAIM)))
        found = only(made, rules(required=(IN, IMAGE)))
        self.assertIs(found.assurance, POSSIBLE)
        warning = one(found, W.PRICING_SCOPE_INCOMPLETE)
        self.assertEqual(warning.dimensions, (REQUEST, IMAGE))
        request = f"{G0}.components[{index_of_component(made, REQUEST, LIST)}]"
        self.assertEqual(warning.depends_on, (G0, request))
        self.assertEqual(found.unresolved, (G0, request, "$.usage_limits"))
        self.assertIs(only(made).assurance, POSSIBLE)
        self.assertEqual(one(only(made), W.PRICING_SCOPE_INCOMPLETE).dimensions, (REQUEST,))
        self.assertIs(only(offer(), rules(required=(IN, OUT))).assurance, VERIFIED)

    def test_every_assurance_and_every_warning_code_is_reached(self):
        reached, assurances = set(), set()
        overage = rules(overage=(OverageRule("requests", REQUEST),))
        cases = [(offer(), RULES_COMPLETE), (offer(usage_limits=(limit(),)), RULES_COMPLETE),
                 (offer(uninterpreted=(field("$.pricing.x"),)), RULES_COMPLETE),
                 (offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "1"))), RULES_COMPLETE),
                 (offer(usage_limits=(limit(),)), overage),
                 (offer(group(time=window(known(T0), known(END)))), RULES_COMPLETE),
                 (offer(group(time=TimeRestriction.recurring("$.schedule"))), RULES_COMPLETE),
                 (offer(eligibility=(Eligibility(known("students"), ()),)), RULES_COMPLETE),
                 (offer(), rules(PARTIAL)), (offer(), rules(required=(REQUEST,)))]
        for made, with_rules in cases:
            found = only(made, with_rules)
            reached |= set(codes(found))
            assurances.add(found.assurance)
        self.assertEqual(reached, set(FreeWarningCode))
        self.assertEqual(assurances, set(FreeAssurance))


class LimitTests(unittest.TestCase):
    """AM-5 §4–§6."""

    def test_fd2_a_known_allowance_is_qualified(self):
        made = offer(usage_limits=(limit("1000", "day"),))
        found = only(made)
        self.assertIs(found.assurance, QUALIFIED)
        self.assertEqual(codes(found), [W.USAGE_LIMITED])
        self.assertEqual((one(found, W.USAGE_LIMITED).depends_on, one(found, W.USAGE_LIMITED).cap),
                         (("$.usage_limits[0]",), QUALIFIED))
        self.assertEqual(found.unresolved, ())
        named = made.occurrences[0].state.usage_limits[0]
        self.assertEqual((named.metric, named.limit, named.period), ("requests", known(Decimal("1000")), known("day")))

    def test_fd3_unknown_limits_do_not_cap(self):
        absent = only(offer())
        self.assertIs(absent.assurance, VERIFIED)
        self.assertEqual((codes(absent), absent.warnings[0].depends_on, absent.warnings[0].cap),
                         ([W.USAGE_LIMIT_UNKNOWN], ("$.usage_limits",), None))
        unknown_quantity = only(offer(usage_limits=(limit(unknown("unpublished"), "day"),)))
        self.assertIs(unknown_quantity.assurance, VERIFIED)
        self.assertEqual(codes(unknown_quantity), [W.USAGE_LIMIT_UNKNOWN])
        self.assertEqual(unknown_quantity.warnings[0].depends_on, ("$.usage_limits[0].limit",))
        self.assertEqual(unknown_quantity.unresolved, ("$.usage_limits[0].limit",))
        unknown_period = only(offer(usage_limits=(limit("5", missing()),)))
        self.assertIs(unknown_period.assurance, QUALIFIED)
        self.assertEqual(codes(unknown_period), [W.USAGE_LIMITED, W.USAGE_LIMIT_UNKNOWN])
        self.assertEqual(one(unknown_period, W.USAGE_LIMIT_UNKNOWN).depends_on, ("$.usage_limits[0].period",))
        both = offer(usage_limits=(limit("5", "day", "requests"), limit(null(), null(), "tokens")))
        metrics = [item.metric for item in both.occurrences[0].state.usage_limits]
        tokens = metrics.index("tokens")
        self.assertEqual(one(only(both), W.USAGE_LIMIT_UNKNOWN).depends_on,
                         (f"$.usage_limits[{tokens}].limit", f"$.usage_limits[{tokens}].period"))
        self.assertEqual(one(only(both), W.USAGE_LIMITED).depends_on, (f"$.usage_limits[{1 - tokens}]",))

    def test_fd4_unknown_overage_charges_always_prevent_verified(self):
        with_rule = rules(overage=(OverageRule("requests", REQUEST),))
        known_allowance = only(offer(usage_limits=(limit("1000"),)), with_rule)
        self.assertIs(known_allowance.assurance, QUALIFIED)
        warning = one(known_allowance, W.OVERAGE_CHARGES_UNKNOWN)
        self.assertEqual((warning.dimensions, warning.cap, warning.depends_on),
                         ((REQUEST,), QUALIFIED, (G0, "$.usage_limits[0]")))
        self.assertEqual(known_allowance.unresolved, (G0, "$.usage_limits[0]"))
        for limits in ((), (limit(null()),), (limit("1000", metric="tokens"),)):
            without = only(offer(usage_limits=limits), with_rule)
            self.assertIs(without.assurance, POSSIBLE, msg=limits)
            self.assertIs(one(without, W.OVERAGE_CHARGES_UNKNOWN).cap, POSSIBLE)
        unknown_rate = offer(group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, null())),
                             usage_limits=(limit("1000"),))
        found = only(unknown_rate, with_rule)
        self.assertNotIn(W.PRICING_SCOPE_INCOMPLETE, codes(found))
        request = f"{G0}.components[{index_of_component(unknown_rate, REQUEST, LIST)}]"
        self.assertEqual(one(found, W.OVERAGE_CHARGES_UNKNOWN).depends_on, (request, "$.usage_limits[0]"))
        two_rules = rules(overage=(OverageRule("requests", IMAGE), OverageRule("requests", REQUEST)))
        both = [item for item in only(offer(usage_limits=(limit("1000"),)), two_rules).warnings
                if item.code is W.OVERAGE_CHARGES_UNKNOWN]
        self.assertEqual([(item.dimensions, item.depends_on) for item in both],
                         [((REQUEST,), (G0, "$.usage_limits[0]")), ((IMAGE,), (G0, "$.usage_limits[0]"))])
        mixed = only(offer(usage_limits=(limit("1000"), limit(null(), "month"))), with_rule)
        self.assertIs(one(mixed, W.OVERAGE_CHARGES_UNKNOWN).cap, POSSIBLE)
        self.assertEqual(one(mixed, W.OVERAGE_CHARGES_UNKNOWN).depends_on,
                         (G0, "$.usage_limits[0]", "$.usage_limits[1]"))

    def test_a_known_charge_beyond_a_known_allowance(self):
        with_rule = rules(overage=(OverageRule("requests", REQUEST),))
        charged = group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "0.01"))
        beyond = only(offer(charged, usage_limits=(limit("1000"),)), with_rule)
        self.assertIs(beyond.assurance, QUALIFIED)
        warning = one(beyond, W.KNOWN_ADDITIONAL_CHARGE)
        self.assertEqual((warning.charge_scope, warning.cap, warning.amount),
                         (ChargeScope.BEYOND_ALLOWANCE, QUALIFIED, Decimal("0.01")))
        self.assertNotIn(W.OVERAGE_CHARGES_UNKNOWN, codes(beyond))
        for limits in ((), (limit(null()),), (limit("1000", metric="tokens"),)):
            within = only(offer(charged, usage_limits=limits), with_rule)
            self.assertIs(one(within, W.KNOWN_ADDITIONAL_CHARGE).charge_scope, ChargeScope.WITHIN_FREE_SCOPE)
            self.assertIs(within.assurance, POSSIBLE)
        zero = group(comp(IN, "0"), comp(OUT, "0"), comp(REQUEST, "0"))
        self.assertEqual(codes(only(offer(zero, usage_limits=(limit("1000"),)), with_rule)), [W.USAGE_LIMITED])


class TimeAndEligibilityTests(unittest.TestCase):
    """AM-5 §1–§3 and §7, AM-15 §2–§3."""

    def test_time_warnings_of_the_free_group(self):
        qualified = lambda time: only(offer(group(time=time)))
        expected = [
            (window(end=known(END)), [W.TEMPORARY_FREE]),
            (window(known(T0), known(END)), [W.TEMPORARY_FREE, W.TIME_WINDOW_RESTRICTED]),
            (window(known(T0)), [W.TIME_WINDOW_RESTRICTED]),
            (TimeRestriction.recurring("$.schedule"), [W.SCHEDULE_EVALUATION_DEFERRED]),
        ]
        for time, wanted in expected:
            found = qualified(time)
            self.assertEqual(codes(found), [W.USAGE_LIMIT_UNKNOWN] + wanted, msg=time)
            self.assertIs(found.assurance, QUALIFIED)
            for code in wanted:
                self.assertEqual((one(found, code).depends_on, one(found, code).cap), ((TIME0,), QUALIFIED))
            self.assertEqual(found.unresolved, ("$.usage_limits",))
        for time in (TimeRestriction.none(), window()):
            self.assertEqual(codes(qualified(time)), [W.USAGE_LIMIT_UNKNOWN])
            self.assertIs(qualified(time).assurance, VERIFIED)

    def test_an_unresolved_restriction_gives_no_time_warning_and_is_listed_as_unresolved(self):
        for time in (TimeRestriction.unresolved("$.available_until", "why"), window(end=null()),
                     window(known(T0), malformed("soon")), window(unknown("why"), known(END)),
                     window(known(END), known(T0)), window(known(T0), known(T0))):
            found = only(offer(group(time=time)))
            self.assertEqual(codes(found), [W.USAGE_LIMIT_UNKNOWN], msg=time)
            self.assertEqual(found.unresolved, (TIME0, "$.usage_limits"))
            self.assertIs(found.assurance, VERIFIED)

    def test_fd15_eligibility_restricted(self):
        made = offer(eligibility=(Eligibility(known("students"), ("enrolled",)), Eligibility(unknown("why"), ())))
        found = only(made)
        self.assertIs(found.assurance, QUALIFIED)
        warning = one(found, W.ELIGIBILITY_RESTRICTED)
        self.assertEqual((warning.depends_on, warning.cap), (("$.eligibility[0]", "$.eligibility[1]"), QUALIFIED))
        audiences = [item.audience.state.name for item in made.occurrences[0].state.eligibility]
        hidden = audiences.index("UNKNOWN")
        self.assertEqual(found.unresolved, (f"$.eligibility[{hidden}].audience", "$.usage_limits"))

    def test_conditions_and_programs_change_nothing(self):
        program = ProgramReference("launch", ProgramReferenceKind.PROMOTION, True, provenance())
        made = offer(conditions=(Condition("tier", known("standard")),), program_references=(program,))
        self.assertEqual(only(made), dataclasses.replace(only(offer()), offer_id=made.offer_id))
        self.assertIn(ClassificationKind.PROMOTION, [item.kind for item in classify_occurrence(made, 0, RULES)])


class DiscoveryTests(unittest.TestCase):
    """AM-5 §8 and AM-15 §4: what is currently discoverable as free."""

    def discover(self, made, at, *, index=0):
        found = assess_free(made, len(made.occurrences) - 1, RULES_COMPLETE)[index]
        return found, free_discovery(made, found, evaluate_offer(made, at))

    def test_a_fresh_applicable_free_group_is_discoverable(self):
        made = offer()
        found, discovery = self.discover(made, SEEN + HOUR)
        self.assertEqual(discovery, FreeDiscovery(made.offer_id, 0, 0, ApplicabilityState.NO_DECLARED_RESTRICTION,
                                                  evaluate_offer(made, SEEN + HOUR).freshness, True))
        self.assertIs(discovery.freshness.state, FreshnessState.FRESH)

    def test_fd11_temporary_free_at_the_end_instant(self):
        end = SEEN + 6 * HOUR
        made = offer(group(time=window(end=known(end))))
        found, before = self.discover(made, end - timedelta(microseconds=1))
        self.assertIn(W.TEMPORARY_FREE, codes(found))
        self.assertEqual((before.applicability_at_now, before.current_discoverable),
                         (ApplicabilityState.APPLICABLE, True))
        found_at_end, at_end = self.discover(made, end)
        self.assertEqual(found_at_end, found)
        self.assertEqual((at_end.applicability_at_now, at_end.current_discoverable),
                         (ApplicabilityState.EXPIRED, False))
        self.assertIs(at_end.freshness.state, FreshnessState.FRESH)
        self.assertEqual(len(made.occurrences[0].state.price_groups), 1)
        self.assertEqual([item.kind for item in classify_occurrence(made, 0, RULES)],
                         [ClassificationKind.NORMAL_LIST, ClassificationKind.TIME_LIMITED,
                          ClassificationKind.TIME_WINDOW])

    def test_fd12_a_future_window_is_assessed_but_not_discoverable(self):
        made = offer(group(time=window(known(SEEN + 6 * HOUR), known(END))))
        found, discovery = self.discover(made, SEEN + HOUR)
        self.assertEqual(codes(found), [W.USAGE_LIMIT_UNKNOWN, W.TEMPORARY_FREE, W.TIME_WINDOW_RESTRICTED])
        self.assertEqual((discovery.applicability_at_now, discovery.current_discoverable),
                         (ApplicabilityState.NOT_YET_APPLICABLE, False))
        start_only = offer(group(time=window(known(SEEN + 6 * HOUR))))
        self.assertIs(self.discover(start_only, SEEN + HOUR)[1].current_discoverable, False)
        self.assertIs(self.discover(start_only, SEEN + 6 * HOUR)[1].current_discoverable, True)

    def test_fd13_an_expired_free_group_beside_an_active_paid_group(self):
        expired = group(time=window(end=known(SEEN + HOUR)))
        paid = group(comp(IN, "2"), comp(OUT, "6"), mode="batch")
        made = offer(expired, paid)
        at = SEEN + 2 * HOUR
        evaluation = evaluate_offer(made, at)
        self.assertIs(evaluation.status.current, True)
        (found,) = assess_free(made, 0, RULES_COMPLETE)
        self.assertEqual(found.group_index, index_of(made, expired))
        discovery = free_discovery(made, found, evaluation)
        self.assertEqual((discovery.applicability_at_now, discovery.current_discoverable),
                         (ApplicabilityState.EXPIRED, False))
        self.assertEqual(evaluation.group_states[index_of(made, paid)], ApplicabilityState.NO_DECLARED_RESTRICTION)

    def test_fd14_a_recurring_schedule_is_never_currently_discoverable(self):
        made = offer(group(time=TimeRestriction.recurring("$.schedule")))
        found, discovery = self.discover(made, SEEN + HOUR)
        self.assertIn(W.SCHEDULE_EVALUATION_DEFERRED, codes(found))
        self.assertEqual((discovery.applicability_at_now, discovery.current_discoverable),
                         (ApplicabilityState.SCHEDULE_UNEVALUATED, False))

    def test_an_unresolved_restriction_is_not_discoverable(self):
        made = offer(group(time=TimeRestriction.unresolved("$.available_until", "why")))
        found, discovery = self.discover(made, SEEN + HOUR)
        self.assertIs(found.assurance, VERIFIED)
        self.assertEqual((discovery.applicability_at_now, discovery.current_discoverable),
                         (ApplicabilityState.RESTRICTION_UNRESOLVED, False))

    def test_fd18_stale_evidence_keeps_the_assessment(self):
        made = offer()
        fresh, at_limit = self.discover(made, SEEN + 24 * HOUR - timedelta(microseconds=1))
        self.assertIs(at_limit.current_discoverable, True)
        stale, discovery = self.discover(made, SEEN + 24 * HOUR)
        self.assertEqual(stale, fresh)
        self.assertEqual((discovery.freshness.state, discovery.applicability_at_now, discovery.current_discoverable),
                         (FreshnessState.STALE, ApplicabilityState.NO_DECLARED_RESTRICTION, False))

    def history(self, last_close, presence):
        key = OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", None)
        identity = offer_id(key)
        states = [build_offer_state(identity, price_groups=(group(),)),
                  build_offer_state(identity, price_groups=(group(), group(comp(IN, "2"), comp(OUT, "6"),
                                                                           mode="batch")))]
        occurrences = []
        for number, (state, close) in enumerate(zip(states, (CloseReason.CONTENT_CHANGED, last_close))):
            seen = SEEN + number * HOUR
            occurrences.append(StateOccurrence(identity, number, state, state.content_digest, number + 1, seen,
                                               number + 1, seen, 0, close, (ref(number + 1, seen),)))
        return Offer(key, identity, ModelRef("s", "s.api", "m", missing()), tuple(occurrences), presence)

    def test_only_the_latest_occurrence_of_a_present_offer_is_discoverable(self):
        made = self.history(CloseReason.OPEN, Presence.PRESENT)
        evaluation = evaluate_offer(made, SEEN + 2 * HOUR)
        (earlier,) = assess_free(made, 0, RULES_COMPLETE)
        self.assertEqual(free_discovery(made, earlier, evaluation), FreeDiscovery(made.offer_id, 0, 0, None, None,
                                                                                  False))
        (latest,) = assess_free(made, 1, RULES_COMPLETE)
        self.assertEqual(latest.justification, (ref(2, SEEN + HOUR),))
        self.assertIs(free_discovery(made, latest, evaluation).current_discoverable, True)

    def test_an_offer_that_is_not_present_is_never_discoverable(self):
        made = self.history(CloseReason.ABSENT, Presence.ABSENT_FROM_LATEST)
        evaluation = evaluate_offer(made, SEEN + 2 * HOUR)
        (latest,) = assess_free(made, 1, RULES_COMPLETE)
        self.assertEqual(free_discovery(made, latest, evaluation),
                         FreeDiscovery(made.offer_id, 1, latest.group_index, None, None, False))

    def test_discovery_arguments(self):
        made = offer()
        found = only(made)
        evaluation = evaluate_offer(made, SEEN + HOUR)
        for bad in ((None, found, evaluation), (made, None, evaluation), (made, found, None)):
            with self.assertRaises(TypeError):
                free_discovery(*bad)
        other = offer(key=OfferKey(IDENTITY_SCHEME, "s", "s.api", "other", None))
        absent = self.history(CloseReason.ABSENT, Presence.ABSENT_FROM_LATEST)
        two_groups = offer(group(), group(comp(IN, "2"), comp(OUT, "6"), mode="batch"))
        for bad in ((other, found, evaluation), (made, only(other), evaluation),
                    (made, found, evaluate_offer(other, SEEN + HOUR)),
                    (made, found, evaluate_offer(absent, SEEN + 2 * HOUR)),
                    (absent, only(absent), evaluation),
                    (made, dataclasses.replace(found, occurrence_index=1), evaluation),
                    (made, dataclasses.replace(found, group_index=1), evaluation),
                    (two_groups, dataclasses.replace(found, group_index=0), evaluation)):
            with self.assertRaises(ValueError):
                free_discovery(*bad)


class ClassificationAndDealTests(unittest.TestCase):
    def test_the_free_classification_of_an_assessment(self):
        made = offer(group(time=window(end=known(END))))
        found = only(made)
        self.assertEqual(free_classification(found), Classification(
            ClassificationKind.FREE, made.offer_id, 0, 0, "cls.free.discovery", 1, (ref(),),
            (G0 + ".components[0]", G0 + ".components[1]")))
        self.assertEqual(RULE_FREE, ClassificationRule("cls.free.discovery", 1))
        self.assertNotIn(RULE_FREE, RULES)
        self.assertNotIn(ClassificationKind.FREE, [item.kind for item in classify_occurrence(made, 0, RULES)])
        self.assertEqual(POLICY_MANIFEST.classification_rules[7:], (RULE_FREE,))    # U6e; AM-1 §5
        with self.assertRaises(TypeError):
            free_classification(None)

    def test_fd16_free_never_touches_identity(self):
        key = OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", None)
        free_offer, paid_offer = offer(key=key), offer(group(comp(IN, "2"), comp(OUT, "6")), key=key)
        self.assertEqual(free_offer.offer_id, paid_offer.offer_id)
        self.assertEqual((len(assess_free(free_offer, 0, RULES_COMPLETE)), assess_free(paid_offer, 0, RULES_COMPLETE)),
                         (1, ()))
        self.assertEqual(free_offer.offer_id, offer_id(key))

    def test_fd17_what_free_contributes_to_a_deal(self):
        at = SEEN + HOUR
        cases = [(offer(), VERIFIED, FreeDealReason.FREE_VERIFIED),
                 (offer(usage_limits=(limit(),)), QUALIFIED, FreeDealReason.FREE_QUALIFIED),
                 (offer(uninterpreted=(field("$.pricing.x"),)), POSSIBLE, None)]
        for made, assurance, reason in cases:
            found = only(made)
            self.assertIs(found.assurance, assurance)
            self.assertIs(free_deal_reason(found, free_discovery(made, found, evaluate_offer(made, at))), reason)
            stale = free_discovery(made, found, evaluate_offer(made, at + 48 * HOUR))
            self.assertIs(free_deal_reason(found, stale), None)
        qualified = only(cases[1][0])
        self.assertEqual(codes(qualified), [W.USAGE_LIMITED])
        names = {field.name for field in dataclasses.fields(type(qualified))}
        self.assertFalse({name for name in names if "saving" in name or "percent" in name})

    def test_deal_arguments(self):
        made = offer()
        found = only(made)
        discovery = free_discovery(made, found, evaluate_offer(made, SEEN + HOUR))
        for bad in ((None, discovery), (found, None)):
            with self.assertRaises(TypeError):
                free_deal_reason(*bad)
        for change in (dict(offer_id="mpwo1:" + "0" * 64), dict(occurrence_index=1), dict(group_index=1)):
            with self.assertRaises(ValueError, msg=change):
                free_deal_reason(found, dataclasses.replace(discovery, **change))


class RulesAndArgumentTests(unittest.TestCase):
    def test_free_rules(self):
        made = rules(PARTIAL, required=(IN, REQUEST), overage=(OverageRule("requests", IMAGE),), modifiers=("$.m",))
        self.assertEqual([item.name for item in dataclasses.fields(FreeRules)],
                         ["primary_scope", "billing_scope", "required_dimensions", "overage", "rate_modifier_paths"])
        self.assertEqual([item.name for item in dataclasses.fields(OverageRule)], ["limit_metric", "dimension"])
        self.assertEqual(made.billing_scope, PARTIAL)
        for bad in (dict(primary=()), dict(primary=(IN, IN)), dict(required=(REQUEST, REQUEST)),
                    dict(overage=(OverageRule("a", REQUEST), OverageRule("b", REQUEST))),
                    dict(overage=(OverageRule("a", IN),)),
                    dict(required=(REQUEST,), overage=(OverageRule("a", REQUEST),)),
                    dict(modifiers=(" ",)), dict(modifiers=("$.m", "$.m"))):
            with self.assertRaises(ValueError, msg=bad):
                rules(**bad)
        for bad in (dict(primary=[IN]), dict(primary=("in",)), dict(required=[IN]), dict(overage=[]),
                    dict(overage=(("a", REQUEST),)), dict(modifiers=["$.m"]), dict(modifiers=(1,))):
            with self.assertRaises(TypeError, msg=bad):
                rules(**bad)
        with self.assertRaises(TypeError):
            FreeRules((IN,), "scope", (), (), ())
        for bad in ((1, REQUEST), ("a", "request")):
            with self.assertRaises(TypeError):
                OverageRule(*bad)
        with self.assertRaises(ValueError):
            OverageRule(" ", REQUEST)

    def test_assess_arguments(self):
        made = offer()
        for bad in ((None, 0, RULES_COMPLETE), (made, "0", RULES_COMPLETE), (made, True, RULES_COMPLETE),
                    (made, 0, None), (made, 0, (IN, OUT))):
            with self.assertRaises(TypeError):
                assess_free(*bad)
        for bad in (1, -1):
            with self.assertRaises(ValueError):
                assess_free(made, bad, RULES_COMPLETE)

    def test_a_known_value_of_the_wrong_kind_is_a_programming_error(self):
        paid = (comp(IN, "2"), comp(OUT, "6"))
        for wrong, error in ((known(0), TypeError), (known("0"), TypeError), (known(Decimal("-1")), ValueError)):
            for components in ((comp(IN, wrong), comp(OUT, "0")), paid + (comp(REQUEST, wrong),),
                               paid + (comp(REQUEST, wrong, CLAIM),)):
                with self.assertRaises(error, msg=wrong):
                    assess_free(offer(group(*components)), 0, RULES_COMPLETE)
        for time in (window(end=known("2026-12-01")), window(known("2026-12-01"), known(END))):
            with self.assertRaises(TypeError):
                assess_free(offer(group(*paid, time=time)), 0, RULES_COMPLETE)
        for wrong, error in ((known(1000), TypeError), (known("1000"), TypeError), (known(Decimal("-1")), ValueError)):
            with self.assertRaises(error, msg=wrong):
                assess_free(offer(group(*paid), usage_limits=(limit(wrong),)), 0, RULES_COMPLETE)

    def test_the_module_is_pure(self):
        tree = ast.parse(Path(free.__file__).read_text(encoding="utf-8"))
        self.assertEqual([node for node in ast.walk(tree) if isinstance(node, (ast.Try, ast.ExceptHandler))], [])
        calls = {node.func.id for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"isinstance", "float", "print", "open"})
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        arguments = {arg.arg for node in ast.walk(tree) if isinstance(node, ast.arguments)
                     for arg in node.args + node.kwonlyargs}
        self.assertNotIn("now", names | arguments)
        imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.assertEqual(tree.body.index(imports[-1]) - tree.body.index(imports[0]), len(imports) - 1)


class ProductionPolicyTests(unittest.TestCase):
    """The production policies' offers, assessed with rules built from their declarations."""

    def offers(self, provider, frame):
        report = interpret_frames({provider: (frame,)}, now=frame.snapshot.completed_at)
        return {made.offer_key.exact_provider_catalog_id: made for made in report.offers}

    def test_pr1_openrouter_fixture(self):
        records = json.loads(FIXTURE.read_text(encoding="utf-8"))["data"]
        source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                                {"acquisition_contract": "openrouter-models-v1", "total_count": len(records)})
        parsed = openrouter_parser.parse_catalog(json.dumps({"data": records}), observed_at=T0, source=source)
        self.assertTrue(parsed.accepted)
        rows = tuple(ObservationRecord(1, o.offering_id, T0, o.input_usd_per_million, o.output_usd_per_million,
                                       o.unsupported_pricing, o.raw_offering, None) for o in parsed.observations)
        found = self.offers("openrouter", SnapshotFrame(SnapshotRecord(1, "openrouter", T0, T0, source), rows))
        with_rules = FreeRules(tuple(Dimension(kind, None) for kind in openrouter.PRIMARY_SCOPE),
                               BillingScope("openrouter_catalog_pricing_record", openrouter.BILLING_SCOPE_ROOT,
                                            openrouter.BILLING_SCOPE_COMPLETE), (), (), ())
        assessed = {name: assess_free(made, 0, with_rules) for name, made in found.items()}
        self.assertEqual([name for name, value in assessed.items() if value], ["example/model:free"])
        (free_one,) = assessed["example/model:free"]
        self.assertIs(free_one.assurance, VERIFIED)
        self.assertEqual(codes(free_one), [W.USAGE_LIMIT_UNKNOWN])
        self.assertEqual(free_one.asserted_scope, BillingScope("openrouter_catalog_pricing_record", "$.pricing", True))
        made = found["example/model:free"]
        discovery = free_discovery(made, free_one, evaluate_offer(made, T0 + HOUR))
        self.assertIs(discovery.current_discoverable, True)
        self.assertIs(free_deal_reason(free_one, discovery), FreeDealReason.FREE_VERIFIED)
        extra = dict(records[1], id="example/extra:free", pricing={"prompt": "0", "completion": "0", "request": "0"})
        parsed = openrouter_parser.parse_catalog(json.dumps({"data": [extra]}), observed_at=T0,
                                                 source=dataclasses.replace(source, metadata=dict(
                                                     source.metadata, total_count=1)))
        rows = tuple(ObservationRecord(2, o.offering_id, T0, o.input_usd_per_million, o.output_usd_per_million,
                                       o.unsupported_pricing, o.raw_offering, None) for o in parsed.observations)
        frame = SnapshotFrame(SnapshotRecord(2, "openrouter", T0, T0, dataclasses.replace(
            source, metadata=dict(source.metadata, total_count=1))), rows)
        (possible,) = assess_free(self.offers("openrouter", frame)["example/extra:free"], 0, with_rules)
        self.assertIs(possible.assurance, POSSIBLE)
        self.assertEqual(codes(possible), [W.ADDITIONAL_CHARGES_UNRESOLVED, W.USAGE_LIMIT_UNKNOWN])

    def test_pr8_cheaper_inference_v1(self):
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
        raw = [dict(id="A", model_type="text", input_per_million="1", output_per_million="2", discount_percent="50"),
               dict(id="B", model_type="text", input_per_million="0", output_per_million="0", discount_percent="100",
                    reference_input_per_million="2"),
               dict(id="C", model_type="text", input_per_million="0", output_per_million="2", discount_percent="0"),
               dict(id="D", model_type="text", input_per_million="0", output_per_million="0", discount_percent="0",
                    available_until=None)]
        parsed = legacy.parse_catalog(json.dumps({"models": raw}), observed_at=T0, source=source)
        self.assertTrue(parsed.accepted)
        rows = tuple(ObservationRecord(1, o.offering_id, o.observed_at, None, None, o.unsupported_pricing,
                                       o.raw_offering, o.advertised_quote) for o in parsed.observations)
        found = self.offers(legacy.STREAM_ID, SnapshotFrame(SnapshotRecord(1, legacy.STREAM_ID, T0, T0, source), rows))
        self.assertEqual(ci_v1.PARTIAL_RATE_SCOPE_CODE, "ci_v1_advertised_base_token_rates")
        scope = BillingScope(ci_v1.PARTIAL_RATE_SCOPE_CODE, ci_v1.BILLING_SCOPE_ROOT, ci_v1.BILLING_SCOPE_COMPLETE)
        with_rules = FreeRules(tuple(Dimension(kind, None) for kind in ci_v1.PRIMARY_SCOPE), scope, (), (), ())
        assessed = {name: assess_free(made, 0, with_rules) for name, made in found.items()}
        self.assertEqual({name: len(value) for name, value in assessed.items()}, {"A": 0, "B": 1, "C": 0, "D": 1})
        (free_one,) = assessed["B"]
        self.assertIs(free_one.assurance, POSSIBLE)
        self.assertEqual(codes(free_one), [W.ADDITIONAL_CHARGES_UNRESOLVED, W.USAGE_LIMIT_UNKNOWN,
                                           W.PARTIAL_ZERO_RATE_ONLY])
        partial = one(free_one, W.PARTIAL_ZERO_RATE_ONLY)
        self.assertEqual((partial.scope_code, partial.dimensions), ("ci_v1_advertised_base_token_rates", (IN, OUT)))
        state = found["B"].occurrences[0].state
        unresolved_paths = [state.uninterpreted[int(pointer[len("$.uninterpreted["):-1])].field_path
                            for pointer in one(free_one, W.ADDITIONAL_CHARGES_UNRESOLVED).depends_on]
        self.assertEqual(unresolved_paths, ["$.discount_percent", "$.reference_input_per_million"])
        self.assertEqual(len(unresolved_paths), len(state.uninterpreted))
        discovery = free_discovery(found["B"], free_one, evaluate_offer(found["B"], T0 + HOUR))
        self.assertIs(discovery.current_discoverable, True)
        self.assertIs(free_deal_reason(free_one, discovery), None)
        (withdrawn,) = assessed["D"]
        self.assertIn("$.price_groups[0].applicability.time_restriction", withdrawn.unresolved)
        hidden = free_discovery(found["D"], withdrawn, evaluate_offer(found["D"], T0 + HOUR))
        self.assertEqual((hidden.applicability_at_now, hidden.current_discoverable),
                         (ApplicabilityState.RESTRICTION_UNRESOLVED, False))

    def test_fd20_cheaper_inference_v2_has_nothing_to_assess(self):
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.SOURCE_METADATA))
        rows = (ObservationRecord(1, "vendor/model", T0, None, None, {"reason": "x"},
                                  {"id": "vendor/model", "input_per_million": "0", "output_per_million": "0"}, None),)
        report = interpret_frames({legacy.STREAM_ID: (SnapshotFrame(SnapshotRecord(1, legacy.STREAM_ID, T0, T0, source),
                                                                    rows),)}, now=T0)
        self.assertEqual(report.offers, ())
        self.assertEqual([item.outcome for item in report.reductions[0].snapshots], [SnapshotOutcome.EVIDENCE_ONLY])


if __name__ == "__main__":
    unittest.main()
