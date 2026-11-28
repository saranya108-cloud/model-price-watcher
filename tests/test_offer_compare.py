"""Gate 1b U6a: component comparison and savings qualification (E.2–E.5; AM-10; CS-1 to CS-17)."""

import ast
import dataclasses
import unittest
from datetime import datetime, timedelta, timezone
from decimal import MAX_EMAX, MIN_EMIN, Decimal, localcontext
from pathlib import Path

from model_price_watcher.offers import compare
from model_price_watcher.offers.compare import (
    ATTRIBUTES, ComparisonRules, GroupSubject, compare_offer_component, qualify_savings, uniform_rules,
)
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.model import (
    ASSUMPTION_OTHER_CHARGES_UNRESOLVED, IDENTITY_SCHEME, Applicability, BillingUnit, CloseReason,
    CommercialRole, ComparisonCondition, ComparisonDirection, ComparisonReason, ComparisonStatus, Condition,
    Dimension, DimensionKind, DiscriminatorKind, Eligibility, GroupRef, ModelRef, Offer, OfferKey,
    PercentageStatus, Presence, PriceComponent, PriceGroup, ProductDiscriminator, ProgramReference,
    ProgramReferenceKind, SavingsOutcome, SavingsQualifier, SavingsReason, StateOccurrence, TimeRestriction,
    UsageLimit,
)
from model_price_watcher.offers.policies import ci_v1, openrouter
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, malformed,
    missing, not_applicable, not_published, not_represented, null, unavailable, uninterpreted, unknown,
    unsupported,
)

US = timedelta(microseconds=1)
T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
NOW = T0 + timedelta(hours=1)
END = T0 + timedelta(days=7)
R, C, S, D = ComparisonReason, ComparisonCondition, ComparisonStatus, ComparisonDirection
Q, O, SR = SavingsQualifier, SavingsOutcome, SavingsReason
LIST, EFFECTIVE, CLAIM = CommercialRole.LIST, CommercialRole.EFFECTIVE, CommercialRole.REFERENCE_CLAIM
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
CACHED = Dimension(DimensionKind.CACHED_INPUT_READ, None)
REQUEST = Dimension(DimensionKind.REQUEST, None)
PER_MILLION = known(BillingUnit("token", 1000000))
POLICY = PolicyRef("mpw-test-compare", 1)
RULES = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS), ("execution_mode", "service_tier"), ())


def ref(snapshot_id=1, observed_at=T0, catalog="m"):
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot_id, catalog, "test", "https://example.test/c", None,
                       "$", observed_at)


def provenance(snapshot_id=1):
    return ProvenanceRecord((ref(snapshot_id),), Origin(OriginKind.SOURCE_DECLARED, None), POLICY, None, "t.rule", ())


def comp(dimension, amount, role=LIST, *, currency=known("USD"), unit=PER_MILLION):
    """A component; ``amount`` is a Value, or text for a KNOWN Decimal."""
    value = known(Decimal(amount)) if type(amount) is str else amount
    return PriceComponent(dimension, role, value, currency, unit, provenance())


def applies(mode="realtime", tier="standard", *, time=None, **other):
    """An applicability; ``None`` leaves an attribute NOT_REPRESENTED, text makes it KNOWN."""
    fields = dict(execution_mode=mode, service_tier=tier, pricing_variant=None, context_band=None, region=None,
                  data_retention=None)
    fields.update(other)
    values = {name: not_represented() if value is None else known(value) if type(value) is str else value
              for name, value in fields.items()}
    return Applicability(time_restriction=time or TimeRestriction.none(), **values)


REALTIME, BATCH = applies(), applies("batch")


def group(applicability=REALTIME, input_amount="2", output_amount="6", *extra):
    components = [comp(IN, input_amount)] if input_amount is not None else []
    if output_amount is not None:
        components.append(comp(OUT, output_amount))
    return PriceGroup(applicability, tuple(components) + extra)


def offer(*groups, catalog="m", seller="s", discriminator=None, observed_at=T0, presence=Presence.PRESENT,
          earlier=None, **content):
    """An offer with one open occurrence observed at ``observed_at``; ``earlier`` adds a closed
    occurrence of another state before it."""
    key = OfferKey(IDENTITY_SCHEME, seller, "s.api", catalog, discriminator)
    identity = offer_id(key)
    states = [] if earlier is None else [build_offer_state(identity, price_groups=earlier)]
    states.append(build_offer_state(identity, price_groups=groups or (group(),), **content))
    occurrences = []
    for index, state in enumerate(states):
        last = index == len(states) - 1
        when = observed_at if last else observed_at - timedelta(hours=1)
        reason = CloseReason.CONTENT_CHANGED if not last else (
            CloseReason.OPEN if presence is Presence.PRESENT else CloseReason.ABSENT)
        occurrences.append(StateOccurrence(identity, index, state, state.content_digest, index + 1, when, index + 1,
                                           when, 0, reason, (ref(index + 1, when, catalog),)))
    return Offer(key, identity, ModelRef(seller, "s.api", catalog, missing()), tuple(occurrences), presence)


def subject(made, applicability=None, *, occurrence=None, rules=RULES):
    """The subject for the group of ``made`` with this applicability (default: its only group)."""
    index = len(made.occurrences) - 1 if occurrence is None else occurrence
    groups = made.occurrences[index].state.price_groups
    found = [i for i, item in enumerate(groups) if applicability is None or item.applicability == applicability]
    assert len(found) == 1, found
    return GroupSubject(made, index, found[0], rules)


def compared(left, right, *, dimension=IN, right_dimension=None, left_role=LIST, right_role=LIST, now=NOW):
    return compare_offer_component(left, right, left_dimension=dimension, left_role=left_role,
                                   right_dimension=right_dimension or dimension, right_role=right_role, now=now)


def pair(left_group, right_group, **kwargs):
    """Compare the input components of two one-group offers of one model."""
    return compared(subject(offer(left_group)), subject(offer(right_group)), **kwargs)


class ComponentComparisonTests(unittest.TestCase):
    def assertInsufficient(self, result, *reasons):
        self.assertIs(result.status, S.INSUFFICIENT_EVIDENCE)
        self.assertEqual(result.reasons, reasons)
        self.assertEqual((result.direction, result.delta, result.percentage, result.percentage_status), (None,) * 4)

    def test_cs1_known_values_are_directly_comparable_and_oriented(self):
        lower = pair(group(REALTIME, "1"), group(REALTIME, "2"))
        self.assertEqual((lower.status, lower.reasons, lower.conditions, lower.assumptions),
                         (S.DIRECTLY_COMPARABLE, (), (), ()))
        self.assertEqual((lower.direction, lower.delta, lower.percentage, lower.percentage_status),
                         (D.LOWER, Decimal("1"), Decimal("50"), PercentageStatus.EXACT))
        self.assertEqual(lower.evaluated_at, NOW)
        self.assertEqual(lower.left.group, GroupRef(lower.left.group.offer_id, 0, 0))
        self.assertEqual((lower.left.dimension, lower.left.role, lower.right.dimension, lower.right.role),
                         (IN, LIST, IN, LIST))
        higher = pair(group(REALTIME, "2"), group(REALTIME, "1"))
        self.assertEqual((higher.direction, higher.delta, higher.percentage, higher.percentage_status),
                         (D.HIGHER, Decimal("-1"), Decimal("-100"), PercentageStatus.EXACT))
        equal = pair(group(REALTIME, "2.50"), group(REALTIME, "2.5"))
        self.assertEqual((equal.direction, equal.delta, equal.percentage, equal.percentage_status),
                         (D.EQUAL, Decimal("0"), Decimal("0"), PercentageStatus.EXACT))
        output = pair(group(REALTIME, "1", "3"), group(REALTIME, "2", "4"), dimension=OUT)
        self.assertEqual((output.direction, output.delta, output.percentage), (D.LOWER, Decimal("1"), Decimal("25")))

    def test_cs10_percentage_statuses_are_kept(self):
        zero_base = pair(group(REALTIME, "3"), group(REALTIME, "0"))
        self.assertEqual((zero_base.status, zero_base.direction, zero_base.delta, zero_base.percentage,
                          zero_base.percentage_status),
                         (S.DIRECTLY_COMPARABLE, D.HIGHER, Decimal("-3"), None, PercentageStatus.ZERO_BASE))
        both_zero = pair(group(REALTIME, "0"), group(REALTIME, "0.0"))
        self.assertEqual((both_zero.direction, both_zero.percentage, both_zero.percentage_status),
                         (D.EQUAL, None, PercentageStatus.ZERO_BASE))
        to_zero = pair(group(REALTIME, "0"), group(REALTIME, "3"))
        self.assertEqual((to_zero.direction, to_zero.percentage, to_zero.percentage_status),
                         (D.LOWER, Decimal("100"), PercentageStatus.EXACT))
        rounded = pair(group(REALTIME, "2"), group(REALTIME, "3"))
        self.assertEqual((rounded.direction, rounded.delta, rounded.percentage_status),
                         (D.LOWER, Decimal("1"), PercentageStatus.ROUNDED))
        self.assertEqual(rounded.percentage, Decimal("33.33333333333333333333333333333333"))
        tiny, huge = known(Decimal((0, (1,), MIN_EMIN))), known(Decimal((0, (1,), MAX_EMAX)))
        ranged = pair(group(REALTIME, huge), group(REALTIME, tiny))
        self.assertEqual((ranged.status, ranged.direction, ranged.delta, ranged.percentage, ranged.percentage_status),
                         (S.DIRECTLY_COMPARABLE, D.HIGHER, None, None, PercentageStatus.NUMERIC_RANGE))

    def test_delta_is_exact_or_absent(self):
        wide = pair(group(REALTIME, "1"), group(REALTIME, "1" + "0" * 34))
        self.assertEqual((wide.direction, wide.delta), (D.LOWER, Decimal("9" * 34)))
        wider = pair(group(REALTIME, "1"), group(REALTIME, "1" + "0" * 35))
        self.assertEqual((wider.direction, wider.delta), (D.LOWER, None))
        self.assertEqual(wider.percentage_status, PercentageStatus.ROUNDED)
        small = pair(group(REALTIME, "0.0000000000000000000000000000000001"), group(REALTIME, "1"))
        self.assertEqual(small.delta, Decimal("0.9999999999999999999999999999999999"))
        smaller = pair(group(REALTIME, "0.00000000000000000000000000000000001"), group(REALTIME, "1"))
        self.assertEqual((smaller.direction, smaller.delta), (D.LOWER, None))

    def test_unit_quantities_are_scaled_exactly(self):
        def build(amount, quantity):
            return PriceGroup(REALTIME, (comp(IN, amount, unit=known(BillingUnit("token", quantity))), comp(OUT, "6")))

        same = compared(subject(offer(build("0.002", 1000))), subject(offer(build("2", 1000000))))
        self.assertEqual((same.status, same.direction, same.delta, same.percentage), (S.DIRECTLY_COMPARABLE, D.EQUAL,
                                                                                    Decimal("0"), Decimal("0")))
        lower = compared(subject(offer(build("0.001", 1000))), subject(offer(build("2", 1000000))))
        self.assertEqual((lower.direction, lower.delta, lower.percentage), (D.LOWER, Decimal("1"), Decimal("50")))
        thirds = compared(subject(offer(build("1", 3))), subject(offer(build("1", 2))))
        self.assertEqual((thirds.direction, thirds.delta, thirds.percentage_status),
                         (D.LOWER, Decimal("1"), PercentageStatus.ROUNDED))
        self.assertEqual(thirds.percentage, Decimal("33.33333333333333333333333333333333"))
        huge = known(Decimal((0, (9,), MAX_EMAX)))
        self.assertInsufficient(compared(subject(offer(build(huge, 1))), subject(offer(build("2", 1000000)))),
                                R.UNIT_SCALING_OUT_OF_RANGE)
        unscaled = compared(subject(offer(build(huge, 7))), subject(offer(build("2", 7))))
        self.assertEqual((unscaled.status, unscaled.direction), (S.DIRECTLY_COMPARABLE, D.HIGHER))

    def test_cs9_hard_incompatibilities(self):
        cached = group(REALTIME, "2", "6", comp(CACHED, "1"))
        result = pair(group(), cached, right_dimension=CACHED)
        self.assertEqual((result.status, result.reasons, result.direction), (S.NON_COMPARABLE, (R.DIMENSION_MISMATCH,),
                                                                           None))
        self.assertEqual(pair(group(), group(), right_dimension=OUT).reasons, (R.DIMENSION_MISMATCH,))
        other = (Dimension(DimensionKind.OTHER, "a"), Dimension(DimensionKind.OTHER, "b"))
        named = [group(REALTIME, "2", "6", comp(item, "1")) for item in other]
        self.assertEqual(pair(named[0], named[1], dimension=other[0], right_dimension=other[1]).reasons,
                         (R.DIMENSION_MISMATCH,))
        self.assertIs(pair(named[0], named[0], dimension=other[0]).status, S.DIRECTLY_COMPARABLE)
        per_request = PriceGroup(REALTIME, (comp(IN, "2", unit=known(BillingUnit("request", 1))), comp(OUT, "6")))
        result = pair(group(), per_request)
        self.assertEqual((result.status, result.reasons), (S.NON_COMPARABLE, (R.UNIT_KIND_MISMATCH,)))
        euros = PriceGroup(REALTIME, (comp(IN, "2", currency=known("EUR")), comp(OUT, "6")))
        self.assertEqual(pair(group(), euros).reasons, (R.CURRENCY_MISMATCH,))
        lower_case = PriceGroup(REALTIME, (comp(IN, "2", currency=known("usd")), comp(OUT, "6")))
        self.assertEqual(pair(group(), lower_case).reasons, (R.CURRENCY_MISMATCH,))

    def test_cs8_a_hard_incompatibility_wins_and_every_reason_is_kept(self):
        euros = PriceGroup(REALTIME, (comp(IN, unknown("u"), currency=known("EUR")), comp(OUT, "6")))
        result = pair(group(), euros)
        self.assertEqual((result.status, result.reasons), (S.NON_COMPARABLE, (R.CURRENCY_MISMATCH, R.VALUE_UNKNOWN)))

    def test_every_value_state_blocks_arithmetic(self):
        states = [(missing(), R.VALUE_MISSING), (null(), R.VALUE_NULL), (malformed("x"), R.VALUE_MALFORMED),
                  (unsupported("{}"), R.VALUE_UNSUPPORTED), (uninterpreted("$.p"), R.VALUE_UNINTERPRETED),
                  (unknown("u"), R.VALUE_UNKNOWN), (not_represented(), R.VALUE_NOT_REPRESENTED),
                  (not_published(), R.VALUE_NOT_PUBLISHED), (unavailable(), R.VALUE_UNAVAILABLE),
                  (not_applicable(), R.VALUE_NOT_APPLICABLE)]
        self.assertEqual({reason.name for _, reason in states}, {r.name for r in R if r.name.startswith("VALUE_")})
        for value, reason in states:
            with self.subTest(state=value.state.name):
                self.assertInsufficient(pair(group(REALTIME, value), group()), reason)
                self.assertInsufficient(pair(group(), group(REALTIME, value)), reason)
        self.assertInsufficient(pair(group(REALTIME, null()), group(REALTIME, missing())), R.VALUE_MISSING, R.VALUE_NULL)
        self.assertInsufficient(pair(group(REALTIME, null()), group(REALTIME, null())), R.VALUE_NULL)

    def test_an_absent_component_is_not_represented(self):
        self.assertInsufficient(pair(group(REALTIME, None), group()), R.VALUE_NOT_REPRESENTED)
        self.assertInsufficient(pair(group(), group(), right_role=EFFECTIVE), R.VALUE_NOT_REPRESENTED)
        no_currency = PriceGroup(REALTIME, (comp(IN, "2", currency=missing(), unit=missing()), comp(OUT, "6")))
        self.assertInsufficient(pair(group(REALTIME, None), no_currency), R.VALUE_NOT_REPRESENTED)

    def test_unknown_currency_and_unit(self):
        for value in (missing(), null(), unknown("u"), not_represented()):
            with self.subTest(state=value.state.name):
                no_currency = PriceGroup(REALTIME, (comp(IN, "2", currency=value), comp(OUT, "6")))
                self.assertInsufficient(pair(group(), no_currency), R.CURRENCY_UNKNOWN)
                self.assertInsufficient(pair(no_currency, no_currency), R.CURRENCY_UNKNOWN)
                no_unit = PriceGroup(REALTIME, (comp(IN, "2", unit=value), comp(OUT, "6")))
                self.assertInsufficient(pair(no_unit, group()), R.UNIT_UNKNOWN)
        neither = PriceGroup(REALTIME, (comp(IN, "2", currency=missing(), unit=missing()), comp(OUT, "6")))
        self.assertInsufficient(pair(group(), neither), R.CURRENCY_UNKNOWN, R.UNIT_UNKNOWN)

    def test_e5_model_scope(self):
        base = subject(offer())
        for other in (offer(seller="t"), offer(catalog="m:free"), offer(catalog="M")):
            with self.subTest(other=other.model_ref):
                result = compared(base, subject(other))
                self.assertInsufficient(result, R.MODEL_EQUIVALENCE_UNRESOLVED)
                self.assertNotIn("MODEL_UNRELATED", [reason.name for reason in R])
        sibling = offer(group(BATCH, "1"), discriminator=ProductDiscriminator(
            DiscriminatorKind.EXECUTION_MODE_PRODUCT, "batch"))
        result = compared(subject(sibling), base)
        self.assertNotEqual(sibling.offer_id, base.offer.offer_id)
        self.assertEqual((result.status, result.conditions, result.direction),
                         (S.CONDITIONALLY_COMPARABLE, (C.EXECUTION_MODE_DIFFERS,), D.LOWER))
        named = dataclasses.replace(base.offer, model_ref=ModelRef("s", "s.api", "m", known("Model M")))
        self.assertIs(compared(base, subject(named)).status, S.DIRECTLY_COMPARABLE)

    def test_freshness_and_presence(self):
        fresh, other = subject(offer()), subject(offer(group(REALTIME, "1")))
        day = T0 + timedelta(hours=24)
        self.assertIs(compared(fresh, other, now=day - US).status, S.DIRECTLY_COMPARABLE)
        self.assertInsufficient(compared(fresh, other, now=day), R.STALE)
        older = subject(offer(observed_at=T0 - timedelta(hours=2)))
        self.assertInsufficient(compared(older, other, now=day - timedelta(hours=1)), R.STALE)
        self.assertInsufficient(compared(other, older, now=day - timedelta(hours=1)), R.STALE)
        for presence in Presence:
            if presence is not Presence.PRESENT:
                with self.subTest(presence=presence.name):
                    self.assertInsufficient(compared(subject(offer(presence=presence)), other), R.NOT_CURRENT)
        history = offer(earlier=(group(REALTIME, "9"),))
        self.assertIs(compared(subject(history), other).status, S.DIRECTLY_COMPARABLE)
        self.assertInsufficient(compared(subject(history, occurrence=0), other), R.NOT_CURRENT)
        self.assertInsufficient(compared(other, subject(history, occurrence=0), now=day), R.NOT_CURRENT, R.STALE)

    def test_time_restrictions(self):
        window = TimeRestriction.bounded(known(T0), known(END), missing())
        timed, plain = subject(offer(group(applies(time=window), "1"))), subject(offer())
        inside = compared(timed, plain, now=NOW)
        self.assertEqual((inside.status, inside.conditions, inside.direction),
                         (S.CONDITIONALLY_COMPARABLE, (C.TIME_WINDOW_DIFFERS,), D.LOWER))
        recent = subject(offer(group(applies(time=window), "1"), observed_at=END - timedelta(hours=1)))
        late = subject(offer(observed_at=END - timedelta(hours=1)))
        self.assertIs(compared(recent, late, now=END - US).status, S.CONDITIONALLY_COMPARABLE)
        self.assertInsufficient(compared(recent, late, now=END), R.NOT_APPLICABLE_NOW)
        future = TimeRestriction.bounded(known(END), missing(), missing())
        self.assertInsufficient(compared(subject(offer(group(applies(time=future)))), plain), R.NOT_APPLICABLE_NOW)
        both = subject(offer(group(applies(time=window))))
        self.assertEqual(compared(timed, both).status, S.DIRECTLY_COMPARABLE)
        broken = TimeRestriction.unresolved("$.until", "null_boundary")
        self.assertInsufficient(compared(plain, subject(offer(group(applies(time=broken))))), R.RESTRICTION_UNRESOLVED)
        null_end = TimeRestriction.bounded(missing(), null(), missing())
        self.assertInsufficient(compared(plain, subject(offer(group(applies(time=null_end))))),
                                R.RESTRICTION_UNRESOLVED)
        history = offer(group(), earlier=(group(applies(time=future), "9"),))
        self.assertInsufficient(compared(subject(history, occurrence=0), plain), R.NOT_CURRENT, R.NOT_APPLICABLE_NOW)

    def test_cs11_a_recurring_window_is_not_evaluated(self):
        recurring = subject(offer(group(applies(time=TimeRestriction.recurring("$.schedule")), "1")))
        self.assertInsufficient(compared(recurring, subject(offer())), R.SCHEDULE_EVALUATION_DEFERRED)
        self.assertInsufficient(compared(recurring, recurring), R.SCHEDULE_EVALUATION_DEFERRED)

    def test_cs4_cs3b_a_terms_possible_field_blocks_the_comparison(self):
        for retained in ("0", None, {"percent": "10"}, ["x"]):
            with self.subTest(retained=retained):
                field = uninterpreted_field("$.pricing.discount", retained)
                self.assertIs(field.field_class, FieldClass.TERMS_POSSIBLE)
                with_field = subject(offer(group(REALTIME, "1"), uninterpreted=(field,)))
                self.assertInsufficient(compared(with_field, subject(offer())), R.TERMS_UNRESOLVED)
                self.assertInsufficient(compared(subject(offer()), with_field), R.TERMS_UNRESOLVED)
                self.assertEqual(compared(with_field, with_field).assumptions, ())

    def test_cs3_a_charge_possible_field_is_an_assumption_only(self):
        fee = uninterpreted_field("$.pricing.request", "0.01", FieldClass.CHARGE_POSSIBLE)
        with_fee = subject(offer(group(REALTIME, "1"), uninterpreted=(fee,)))
        for result in (compared(with_fee, subject(offer())), compared(subject(offer()), with_fee)):
            self.assertIs(result.status, S.DIRECTLY_COMPARABLE)
            self.assertEqual(result.assumptions, (ASSUMPTION_OTHER_CHARGES_UNRESOLVED,))
            self.assertEqual(result.assumptions, ("other_charges_unresolved",))
            self.assertIsNotNone(result.direction)
        terms = uninterpreted_field("$.pricing.discount", "0")
        mixed = subject(offer(uninterpreted=(fee, terms)))
        result = compared(mixed, subject(offer()))
        self.assertInsufficient(result, R.TERMS_UNRESOLVED)
        self.assertEqual(result.assumptions, ("other_charges_unresolved",))

    def test_cs15_a_required_attribute_must_be_known_on_both_sides(self):
        bare = Applicability.unrepresented()
        self.assertInsufficient(pair(group(bare), group(bare)), R.APPLICABILITY_UNRESOLVED)
        self.assertInsufficient(pair(group(bare), group()), R.APPLICABILITY_UNRESOLVED)
        self.assertInsufficient(pair(group(applies(tier=None)), group(applies(tier=None))), R.APPLICABILITY_UNRESOLVED)
        nothing = uniform_rules((DimensionKind.INPUT_TOKENS,), (), ())
        free = lambda *groups: subject(offer(*groups), rules=nothing)
        self.assertIs(compared(free(group(bare)), free(group(bare))).status, S.DIRECTLY_COMPARABLE)
        self.assertInsufficient(compared(free(group(bare)), free(group())), R.APPLICABILITY_UNRESOLVED)
        one_sided = compared(free(group(bare)), subject(offer(group(bare))))
        self.assertInsufficient(one_sided, R.APPLICABILITY_UNRESOLVED)
        self.assertInsufficient(compared(subject(offer(group(bare))), free(group(bare))), R.APPLICABILITY_UNRESOLVED)

    def test_an_attribute_that_is_not_required_must_be_known_or_silent_on_both_sides(self):
        for name in ATTRIBUTES[2:]:
            for value in (missing(), null(), malformed("x"), unknown("u"), unavailable(), not_applicable()):
                with self.subTest(name=name, state=value.state.name):
                    odd = group(applies(**{name: value}))
                    self.assertInsufficient(pair(odd, group()), R.APPLICABILITY_UNRESOLVED)
                    self.assertInsufficient(pair(odd, odd), R.APPLICABILITY_UNRESOLVED)
                    self.assertInsufficient(pair(group(applies(**{name: "x"})), odd), R.APPLICABILITY_UNRESOLVED)
            with self.subTest(name=name):
                self.assertInsufficient(pair(group(applies(**{name: "x"})), group()), R.APPLICABILITY_UNRESOLVED)
                self.assertIs(pair(group(applies(**{name: "x"})), group(applies(**{name: "x"}))).status,
                              S.DIRECTLY_COMPARABLE)

    def test_cs5_known_stated_differences_are_conditions(self):
        result = pair(group(BATCH, "1"), group())
        self.assertEqual((result.status, result.reasons, result.conditions),
                         (S.CONDITIONALLY_COMPARABLE, (), (C.EXECUTION_MODE_DIFFERS,)))
        self.assertEqual((result.direction, result.delta, result.percentage), (D.LOWER, Decimal("1"), Decimal("50")))
        expected = dict(zip(ATTRIBUTES, [C.EXECUTION_MODE_DIFFERS, C.SERVICE_TIER_DIFFERS, C.PRICING_VARIANT_DIFFERS,
                                         C.CONTEXT_BAND_DIFFERS, C.REGION_DIFFERS, C.DATA_RETENTION_DIFFERS]))
        self.assertEqual(ATTRIBUTES, ("execution_mode", "service_tier", "pricing_variant", "context_band", "region",
                                      "data_retention"))
        for name, condition in expected.items():
            with self.subTest(name=name):
                base = dict(mode="realtime", tier="standard")
                key = {"execution_mode": "mode", "service_tier": "tier"}.get(name, name)
                first, second = applies(**dict(base, **{key: "x"})), applies(**dict(base, **{key: "y"}))
                self.assertEqual(pair(group(first), group(second)).conditions, (condition,))
                self.assertEqual(pair(group(first), group(first)).conditions, ())
        self.assertEqual(pair(group(applies(region="eu")), group(applies(region="EU"))).conditions, (C.REGION_DIFFERS,))
        every = pair(group(applies("batch", "flex", pricing_variant="a", context_band="a", region="a",
                                   data_retention="a")),
                     group(applies(pricing_variant="b", context_band="b", region="b", data_retention="b")))
        self.assertEqual(every.conditions, tuple(expected.values()))

    def test_roles(self):
        both = group(REALTIME, "2", "6", comp(IN, "1", EFFECTIVE), comp(IN, "3", CLAIM))
        made = subject(offer(both))
        result = compared(made, made, left_role=EFFECTIVE, right_role=LIST)
        self.assertEqual((result.status, result.conditions, result.direction, result.percentage),
                         (S.CONDITIONALLY_COMPARABLE, (C.ROLE_DIFFERS,), D.LOWER, Decimal("50")))
        self.assertEqual((result.left.group, result.left.role, result.right.role), (result.right.group, EFFECTIVE, LIST))
        self.assertEqual(compared(made, made, left_role=EFFECTIVE, right_role=EFFECTIVE).conditions, ())
        for roles in ((CLAIM, LIST), (LIST, CLAIM), (EFFECTIVE, CLAIM), (CLAIM, CLAIM)):
            with self.subTest(roles=roles):
                result = compared(made, made, left_role=roles[0], right_role=roles[1])
                self.assertInsufficient(result, R.REFERENCE_CLAIM_ROLE)
                self.assertEqual(result.conditions, ())

    def test_offer_wide_content_that_differs_is_a_condition_when_resolved(self):
        def limit(value, snapshot_id=1, period=known("day")):
            return UsageLimit("requests", value, period, provenance(snapshot_id))

        def program(reference, established=True, snapshot_id=1):
            return ProgramReference(reference, ProgramReferenceKind.PROMOTION, established, provenance(snapshot_id))

        cases = [
            ("conditions", (Condition("tier", known("base")),), (Condition("tier", known("plus")),),
             (Condition("tier", unknown("u")),), C.CONDITIONS_DIFFER),
            ("eligibility", (Eligibility(known("students"), ()),), (Eligibility(known("everyone"), ()),),
             (Eligibility(not_represented(), ("signup",)),), C.ELIGIBILITY_DIFFERS),
            ("usage_limits", (limit(known(Decimal("50"))),), (limit(known(Decimal("60"))),),
             (limit(unknown("u")),), C.USAGE_LIMITS_DIFFER),
            ("program_references", (program("spring"),), (program("summer"),), (program("x", False),),
             C.PROGRAM_REFERENCES_DIFFER),
        ]
        plain = subject(offer())
        for name, first, second, unresolved, condition in cases:
            with self.subTest(name=name):
                one, two, three = (subject(offer(**{name: items})) for items in (first, second, unresolved))
                self.assertEqual(compared(one, one).status, S.DIRECTLY_COMPARABLE)
                for result in (compared(one, two), compared(one, plain), compared(plain, two)):
                    self.assertEqual((result.status, result.conditions), (S.CONDITIONALLY_COMPARABLE, (condition,)))
                self.assertEqual(compared(three, three).status, S.DIRECTLY_COMPARABLE)
                for result in (compared(one, three), compared(three, plain)):
                    self.assertInsufficient(result, R.CONTEXT_UNRESOLVED)
                    self.assertEqual(result.conditions, ())
        no_period = subject(offer(usage_limits=(limit(known(Decimal("50")), period=not_represented()),)))
        self.assertInsufficient(compared(no_period, plain), R.CONTEXT_UNRESOLVED)
        requirements = [subject(offer(eligibility=(Eligibility(known("students"), items),)))
                        for items in (("a",), ("b",))]
        self.assertEqual(compared(*requirements).conditions, (C.ELIGIBILITY_DIFFERS,))

    def test_provenance_never_makes_a_difference(self):
        def made(snapshot_id):
            return subject(offer(
                usage_limits=(UsageLimit("requests", known(Decimal("50")), known("day"), provenance(snapshot_id)),),
                program_references=(ProgramReference("spring", ProgramReferenceKind.PROMOTION, True,
                                                     provenance(snapshot_id)),)))

        first, second = made(1), made(2)
        self.assertNotEqual(first.state.usage_limits, second.state.usage_limits)
        self.assertEqual(first.state.content_digest, second.state.content_digest)
        result = compared(first, second)
        self.assertEqual((result.status, result.conditions), (S.DIRECTLY_COMPARABLE, ()))

    def test_cs17_several_problems_at_once(self):
        window = TimeRestriction.bounded(known(T0 - timedelta(days=9)), known(T0 - timedelta(days=2)), missing())
        left = subject(offer(
            PriceGroup(applies("batch", None, region="eu", time=window),
                       (comp(IN, null(), currency=known("EUR"), unit=known(BillingUnit("request", 1))),)),
            uninterpreted=(uninterpreted_field("$.a", 1), uninterpreted_field("$.b", 1, FieldClass.CHARGE_POSSIBLE)),
            conditions=(Condition("tier", unknown("u")),), observed_at=T0 - timedelta(days=3)))
        right = subject(offer(group(applies(region="us"), "2", "6", comp(CACHED, "1", EFFECTIVE)), seller="t"))
        result = compared(left, right, right_dimension=CACHED, right_role=EFFECTIVE)
        self.assertIs(result.status, S.NON_COMPARABLE)
        self.assertEqual(result.reasons, (
            R.DIMENSION_MISMATCH, R.CURRENCY_MISMATCH, R.UNIT_KIND_MISMATCH, R.MODEL_EQUIVALENCE_UNRESOLVED,
            R.VALUE_NULL, R.STALE, R.NOT_APPLICABLE_NOW, R.TERMS_UNRESOLVED, R.APPLICABILITY_UNRESOLVED,
            R.CONTEXT_UNRESOLVED))
        self.assertEqual(result.conditions, (C.EXECUTION_MODE_DIFFERS, C.REGION_DIFFERS, C.TIME_WINDOW_DIFFERS,
                                             C.ROLE_DIFFERS))
        self.assertEqual(result.assumptions, ("other_charges_unresolved",))
        self.assertEqual((result.direction, result.delta, result.percentage, result.percentage_status), (None,) * 4)

    def test_am10_production_declarations_make_every_comparison_insufficient(self):
        for policy in (openrouter, ci_v1):
            with self.subTest(policy=policy.POLICY.policy_id):
                rules = uniform_rules(policy.PRIMARY_SCOPE, policy.APPLICABILITY_REQUIREMENTS,
                                      policy.SUPPORTED_SCENARIOS)
                self.assertEqual(rules.required_dimensions, (IN, OUT))
                self.assertEqual(rules.component_requirements, ("execution_mode", "service_tier"))
                self.assertEqual(rules.qualifier_requirements,
                                 tuple((q, ("execution_mode", "service_tier")) for q in Q))
                self.assertEqual(rules.supported_scenarios, tuple((q, ()) for q in Q))
                made = [subject(offer(group(Applicability.unrepresented(), amount)), rules=rules)
                        for amount in ("1", "2")]
                self.assertInsufficient(compared(*made), R.APPLICABILITY_UNRESOLVED)

    def test_subjects_and_rules(self):
        made = offer(group(), group(BATCH, "1"))
        found = subject(made, BATCH)
        self.assertEqual((found.ref, found.group.applicability, found.state),
                         (GroupRef(made.offer_id, 0, found.group_index), BATCH, made.occurrences[0].state))
        for bad in [dict(offer="x"), dict(occurrence_index="0"), dict(occurrence_index=True), dict(group_index=None),
                    dict(rules=())]:
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                GroupSubject(**dict(dict(offer=made, occurrence_index=0, group_index=0, rules=RULES), **bad))
        for bad in [dict(occurrence_index=1), dict(occurrence_index=-1), dict(group_index=2), dict(group_index=-1)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                GroupSubject(**dict(dict(offer=made, occurrence_index=0, group_index=0, rules=RULES), **bad))
        good = dict(required_dimensions=(IN,), component_requirements=("region",),
                    qualifier_requirements=tuple((q, ()) for q in Q),
                    supported_scenarios=tuple((q, (C.REGION_DIFFERS,)) for q in Q))
        ComparisonRules(**good)
        for bad in [dict(required_dimensions=[IN]), dict(required_dimensions=("input",)),
                    dict(component_requirements=["region"]), dict(component_requirements=(1,)),
                    dict(qualifier_requirements=[(q, ()) for q in Q]),
                    dict(qualifier_requirements=tuple(("BATCH_SAVINGS", ()) for q in Q)),
                    dict(qualifier_requirements=tuple((q, ["region"]) for q in Q)),
                    dict(supported_scenarios=tuple((q, ("REGION_DIFFERS",)) for q in Q)),
                    dict(supported_scenarios=tuple([q, ()] for q in Q))]:
            with self.subTest(bad=repr(bad)[:70]), self.assertRaises(TypeError):
                ComparisonRules(**dict(good, **bad))
        for bad in [dict(required_dimensions=()), dict(required_dimensions=(IN, IN)),
                    dict(component_requirements=("time_restriction",)),
                    dict(component_requirements=("region", "region")),
                    dict(qualifier_requirements=tuple((q, ()) for q in list(Q)[:4])),
                    dict(qualifier_requirements=tuple((q, ()) for q in reversed(Q))),
                    dict(qualifier_requirements=tuple((q, ("tier",)) for q in Q)),
                    dict(supported_scenarios=()),
                    dict(supported_scenarios=tuple((q, (C.REGION_DIFFERS, C.REGION_DIFFERS)) for q in Q))]:
            with self.subTest(bad=repr(bad)[:70]), self.assertRaises(ValueError):
                ComparisonRules(**dict(good, **bad))
        with self.assertRaises(TypeError): uniform_rules(("INPUT_TOKENS",), (), ())
        with self.assertRaises(ValueError): uniform_rules((DimensionKind.OTHER,), (), ())

    def test_arguments(self):
        made = subject(offer())
        good = dict(left_dimension=IN, left_role=LIST, right_dimension=IN, right_role=LIST, now=NOW)
        for bad in [dict(left_dimension="input"), dict(right_dimension=DimensionKind.INPUT_TOKENS),
                    dict(left_role="LIST"), dict(right_role=None)]:
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                compare_offer_component(made, made, **dict(good, **bad))
        for bad in [(made.offer, made), (made, None)]:
            with self.assertRaises(TypeError): compare_offer_component(*bad, **good)
        for bad in (datetime(2026, 11, 1), "now", None):
            with self.subTest(now=bad), self.assertRaises(ValueError):
                compare_offer_component(made, made, **dict(good, now=bad))
        with self.assertRaises(TypeError): compare_offer_component(made, made, IN, LIST, IN, LIST, now=NOW)

    def test_a_known_value_of_the_wrong_kind_is_a_programming_error(self):
        for amount in (known("2"), known(2), known(True)):
            with self.subTest(amount=amount.value), self.assertRaises(TypeError):
                pair(group(REALTIME, amount), group())
        with self.assertRaises(ValueError): pair(group(), group(REALTIME, known(Decimal("-1"))))
        with self.assertRaises(ValueError): pair(group(REALTIME, known(Decimal("-0.000001"))), group())
        elsewhere = subject(offer(seller="t"))
        with self.assertRaises(TypeError): compared(subject(offer(group(REALTIME, known("2")))), elsewhere)
        with self.assertRaises(ValueError): compared(elsewhere, subject(offer(group(REALTIME, known(Decimal("-1"))))))
        with self.assertRaises(TypeError):
            pair(group(), PriceGroup(REALTIME, (comp(IN, "2", currency=known(840)),)))
        with self.assertRaises(TypeError):
            pair(PriceGroup(REALTIME, (comp(IN, "2", unit=known("per_million")),)), group())

    def test_ambient_decimal_context_does_not_matter(self):
        def run():
            results = [pair(group(REALTIME, "2"), group(REALTIME, "3")),
                       pair(group(REALTIME, "1"), group(REALTIME, "1" + "0" * 34)),
                       compared(subject(offer(PriceGroup(REALTIME, (comp(IN, "1.23456789", unit=known(
                           BillingUnit("token", 3))),)))), subject(offer(PriceGroup(REALTIME, (comp(
                               IN, "1.2345678", unit=known(BillingUnit("token", 7))),)))))]
            return [(r.status, r.direction, r.delta, r.percentage, r.percentage_status) for r in results]

        expected = run()
        self.assertEqual(expected[2][2], Decimal("-4.93827183"))
        with localcontext() as context:
            context.prec = 2
            context.Emax, context.Emin = 3, -3
            self.assertEqual(run(), expected)

    def test_the_module_is_pure(self):
        tree = ast.parse(Path(compare.__file__).read_text(encoding="utf-8"))
        handlers = [node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)]
        self.assertEqual([ast.unparse(handler.type) for handler in handlers], ["DecimalException"] * 2)
        calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"isinstance", "float", "print", "open"})


def rules_with(*scenarios, requirements=("execution_mode", "service_tier")):
    return uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS), requirements, scenarios)


def batch(candidate_group, reference_group=None, *others, rules=RULES, now=NOW, **content):
    """BATCH_SAVINGS between two groups of one offer; the reference defaults to realtime 2 and 6."""
    made = offer(candidate_group, reference_group or group(), *others, **content)
    return qualify_savings(Q.BATCH_SAVINGS, subject(made, candidate_group.applicability, rules=rules),
                           subject(made, (reference_group or group()).applicability, rules=rules), now=now)


def facts(result):
    return (result.outcome, result.reasons, result.conditions, result.component_reasons)


def directions(result):
    return tuple(item.direction for item in result.component_results)


class SavingsQualificationTests(unittest.TestCase):
    def test_a_lower_batch_rate_qualifies(self):
        result = batch(group(BATCH, "1", "6"))
        self.assertEqual(facts(result), (O.QUALIFIED, (), (), ()))
        self.assertEqual((result.qualifier, result.scope, result.evaluated_at), (Q.BATCH_SAVINGS, (IN, OUT), NOW))
        self.assertEqual(directions(result), (D.LOWER, D.EQUAL))
        self.assertEqual([item.percentage for item in result.component_results], [Decimal("50"), Decimal("0")])
        for item in result.component_results:
            self.assertEqual((item.left.group, item.right.group), (result.candidate, result.reference))
            self.assertEqual((item.status, item.conditions, item.left.role, item.right.role),
                             (S.CONDITIONALLY_COMPARABLE, (C.EXECUTION_MODE_DIFFERS,), LIST, LIST))
        self.assertNotEqual(result.candidate, result.reference)
        self.assertEqual(result.candidate.offer_id, result.reference.offer_id)
        self.assertEqual(facts(batch(group(BATCH, "1", "5"))), (O.QUALIFIED, (), (), ()))
        self.assertEqual(facts(batch(group(BATCH, "0", "0"))), (O.QUALIFIED, (), (), ()))

    def test_nothing_lower_is_not_qualified(self):
        result = batch(group(BATCH, "2", "6.0"))
        self.assertEqual(facts(result), (O.NOT_QUALIFIED, (SR.NO_LOWER_COMPONENT,), (), ()))
        self.assertEqual(directions(result), (D.EQUAL, D.EQUAL))

    def test_cs7_a_known_higher_component_disqualifies(self):
        result = batch(group(BATCH, "1", "7"))
        self.assertEqual(facts(result), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,), (), ()))
        self.assertEqual(directions(result), (D.LOWER, D.HIGHER))
        unknown_too = batch(group(BATCH, "1", "7", comp(CACHED, unknown("u"))),
                            group(REALTIME, "2", "6", comp(CACHED, "1")))
        self.assertEqual(facts(unknown_too), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,), (), (R.VALUE_UNKNOWN,)))
        self.assertEqual(unknown_too.scope, (IN, OUT, CACHED))

    def test_cs2_cs12_cs13_unknown_values_block_only_positive_claims(self):
        lower = batch(group(BATCH, "1", unknown("u")))
        self.assertEqual(facts(lower), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_UNKNOWN,)))
        self.assertEqual(directions(lower), (D.LOWER, None))
        self.assertIs(lower.component_results[0].status, S.CONDITIONALLY_COMPARABLE)
        equal = batch(group(BATCH, "2", unknown("u")))
        self.assertEqual(facts(equal), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_UNKNOWN,)))
        higher = batch(group(BATCH, "3", unknown("u")))
        self.assertEqual(facts(higher), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,), (), (R.VALUE_UNKNOWN,)))
        reference_unknown = batch(group(BATCH, "3", "6"), group(REALTIME, "2", null()))
        self.assertEqual(facts(reference_unknown),
                         (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,), (), (R.VALUE_NULL,)))

    def test_a_higher_amount_disqualifies_only_when_validly_comparable(self):
        stale = batch(group(BATCH, "3", "6"), now=T0 + timedelta(hours=24))
        self.assertEqual(facts(stale), (O.INSUFFICIENT_EVIDENCE, (), (), (R.STALE,)))
        self.assertEqual(directions(stale), (None, None))
        terms = batch(group(BATCH, "3", "6"), uninterpreted=(uninterpreted_field("$.x", "0"),))
        self.assertEqual(facts(terms), (O.INSUFFICIENT_EVIDENCE, (), (), (R.TERMS_UNRESOLVED,)))
        absent = offer(group(BATCH, "3", "6"), group(), presence=Presence.ABSENT_FROM_LATEST)
        result = qualify_savings(Q.BATCH_SAVINGS, subject(absent, BATCH), subject(absent, REALTIME), now=NOW)
        self.assertEqual(facts(result), (O.INSUFFICIENT_EVIDENCE, (), (), (R.NOT_CURRENT,)))

    def test_cs6_the_counterpart_must_be_established(self):
        bare = Applicability.unrepresented()
        result = batch(group(BATCH, "1"), group(bare))
        self.assertEqual(facts(result), (O.INSUFFICIENT_EVIDENCE, (SR.COUNTERPART_APPLICABILITY_UNRESOLVED,), (),
                                         (R.APPLICABILITY_UNRESOLVED,)))
        flex = batch(group(BATCH, "1"), group(applies(tier="flex")))
        self.assertEqual(facts(flex), (O.INSUFFICIENT_EVIDENCE,
                                       (SR.COUNTERPART_APPLICABILITY_UNRESOLVED, SR.UNSUPPORTED_SCENARIO),
                                       (C.SERVICE_TIER_DIFFERS,), ()))
        other_mode = batch(group(BATCH, "1"), group(applies("deferred")))
        self.assertEqual(facts(other_mode), (O.INSUFFICIENT_EVIDENCE, (SR.COUNTERPART_APPLICABILITY_UNRESOLVED,), (),
                                             ()))
        not_batch = batch(group(applies("deferred"), "1"))
        self.assertEqual(facts(not_batch), (O.INSUFFICIENT_EVIDENCE, (SR.QUALIFIER_SUBJECT_UNESTABLISHED,), (), ()))
        upper = batch(group(applies("BATCH"), "1"))
        self.assertEqual(upper.reasons, (SR.QUALIFIER_SUBJECT_UNESTABLISHED,))
        higher = batch(group(BATCH, "3"), group(applies("deferred")))
        self.assertEqual(facts(higher), (O.NOT_QUALIFIED,
                                         (SR.KNOWN_HIGHER_COMPONENT, SR.COUNTERPART_APPLICABILITY_UNRESOLVED), (), ()))

    def test_cs3_an_unresolved_possible_charge_blocks_savings(self):
        fee = uninterpreted_field("$.pricing.request", "0.01", FieldClass.CHARGE_POSSIBLE)
        result = batch(group(BATCH, "1"), uninterpreted=(fee,))
        self.assertEqual(facts(result), (O.INSUFFICIENT_EVIDENCE, (SR.OTHER_CHARGES_UNRESOLVED,), (), ()))
        for item in result.component_results:
            self.assertEqual((item.status, item.assumptions), (S.CONDITIONALLY_COMPARABLE, ("other_charges_unresolved",)))
        self.assertEqual(directions(result), (D.LOWER, D.EQUAL))

    def test_cs14_an_offer_wide_charge_is_in_scope(self):
        bare = Applicability.unrepresented()
        fee = PriceGroup(bare, (comp(REQUEST, "0.01"),))
        result = batch(group(BATCH, "1"), None, fee)
        self.assertEqual(facts(result), (O.INSUFFICIENT_EVIDENCE, (SR.OFFER_WIDE_CHARGE_UNRESOLVED,), (), ()))
        self.assertEqual(result.scope, (IN, OUT))
        unknown_fee = PriceGroup(bare, (comp(REQUEST, unknown("u"), EFFECTIVE),))
        self.assertEqual(batch(group(BATCH, "1"), None, unknown_fee).reasons, (SR.OFFER_WIDE_CHARGE_UNRESOLVED,))
        half = PriceGroup(applies("batch", None), (comp(REQUEST, "0.01"),))
        self.assertEqual(batch(group(BATCH, "1"), None, half).reasons, (SR.OFFER_WIDE_CHARGE_UNRESOLVED,))
        elsewhere = PriceGroup(applies(region="eu"), (comp(REQUEST, "0.01"),))
        self.assertEqual(batch(group(applies("batch", region="us"), "1"), group(applies(region="us")),
                               elsewhere).reasons, ())
        one_side = batch(group(applies("batch", region="us"), "1"), group(), elsewhere)
        self.assertEqual(one_side.reasons, (SR.OFFER_WIDE_CHARGE_UNRESOLVED,))
        for harmless in (PriceGroup(applies(tier="flex"), (comp(REQUEST, "0.01"),)),
                         PriceGroup(bare, (comp(REQUEST, "0.01", CLAIM),)), PriceGroup(bare, ())):
            with self.subTest(group=harmless.applicability.service_tier.state.name, size=len(harmless.components)):
                self.assertEqual(facts(batch(group(BATCH, "1"), None, harmless)), (O.QUALIFIED, (), (), ()))
        self.assertEqual(facts(batch(group(BATCH, "3"), None, fee)),
                         (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT, SR.OFFER_WIDE_CHARGE_UNRESOLVED), (), ()))
        sibling = offer(group(BATCH, "1"), discriminator=ProductDiscriminator(
            DiscriminatorKind.EXECUTION_MODE_PRODUCT, "batch"))
        for groups, expected in (((group(),), ()), ((group(), fee), (SR.OFFER_WIDE_CHARGE_UNRESOLVED,))):
            other = offer(*groups)
            across = qualify_savings(Q.BATCH_SAVINGS, subject(sibling), subject(other, REALTIME), now=NOW)
            self.assertEqual(across.reasons, expected)
            self.assertNotEqual(across.candidate.offer_id, across.reference.offer_id)
        two = offer(group(BATCH, "1"), group(applies("batch", "flex"), "1"), discriminator=ProductDiscriminator(
            DiscriminatorKind.EXECUTION_MODE_PRODUCT, "batch"))
        candidate, reference = subject(two, BATCH), subject(offer(group(), fee), REALTIME)
        self.assertEqual((candidate.group_index, reference.group_index), (1, 0))
        self.assertEqual(reference.state.price_groups[1], fee)
        self.assertEqual(qualify_savings(Q.BATCH_SAVINGS, candidate, reference, now=NOW).reasons,
                         (SR.OFFER_WIDE_CHARGE_UNRESOLVED,))
        self.assertEqual(qualify_savings(Q.BATCH_SAVINGS, candidate, subject(offer()), now=NOW).reasons, ())

    def test_cs16_a_difference_outside_the_supported_scenarios_never_qualifies(self):
        candidate, reference = group(applies("batch", region="eu"), "1"), group(applies(region="us"))
        unsupported_result = batch(candidate, reference)
        self.assertEqual(facts(unsupported_result),
                         (O.INSUFFICIENT_EVIDENCE, (SR.UNSUPPORTED_SCENARIO,), (C.REGION_DIFFERS,), ()))
        supported = batch(candidate, reference, rules=rules_with(C.REGION_DIFFERS))
        self.assertEqual(facts(supported), (O.QUALIFIED_WITH_CONDITIONS, (), (C.REGION_DIFFERS,), ()))
        self.assertEqual(directions(supported), (D.LOWER, D.EQUAL))
        other = batch(candidate, reference, rules=rules_with(C.CONTEXT_BAND_DIFFERS, C.EXECUTION_MODE_DIFFERS))
        self.assertEqual(facts(other), (O.INSUFFICIENT_EVIDENCE, (SR.UNSUPPORTED_SCENARIO,), (C.REGION_DIFFERS,), ()))
        made = offer(candidate, reference)
        for rules in ((rules_with(C.REGION_DIFFERS), RULES), (RULES, rules_with(C.REGION_DIFFERS))):
            one_sided = qualify_savings(Q.BATCH_SAVINGS, subject(made, candidate.applicability, rules=rules[0]),
                                        subject(made, reference.applicability, rules=rules[1]), now=NOW)
            self.assertEqual(one_sided.reasons, (SR.UNSUPPORTED_SCENARIO,))
        per_qualifier = dataclasses.replace(RULES, supported_scenarios=tuple(
            (q, (C.REGION_DIFFERS,) if q is Q.SERVICE_TIER_SAVINGS else ()) for q in Q))
        self.assertEqual(batch(candidate, reference, rules=per_qualifier).reasons, (SR.UNSUPPORTED_SCENARIO,))
        higher = batch(group(applies("batch", region="eu"), "3"), reference)
        self.assertEqual(facts(higher), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT, SR.UNSUPPORTED_SCENARIO),
                                         (C.REGION_DIFFERS,), ()))
        nothing_lower = batch(group(applies("batch", region="eu"), "2"), reference,
                              rules=rules_with(C.REGION_DIFFERS))
        self.assertEqual(facts(nothing_lower), (O.NOT_QUALIFIED, (SR.NO_LOWER_COMPONENT,), (C.REGION_DIFFERS,), ()))
        unresolved = batch(group(BATCH, "1"), conditions=(Condition("tier", unknown("u")),))
        self.assertEqual(facts(unresolved), (O.QUALIFIED, (), (), ()))

    def test_the_payable_role_is_effective_where_there_is_one(self):
        candidate = group(BATCH, "2", "6", comp(IN, "1", EFFECTIVE))
        result = batch(candidate, rules=rules_with(C.ROLE_DIFFERS))
        self.assertEqual(facts(result), (O.QUALIFIED_WITH_CONDITIONS, (), (C.ROLE_DIFFERS,), ()))
        self.assertEqual([(item.left.role, item.right.role, item.conditions) for item in result.component_results],
                         [(EFFECTIVE, LIST, (C.EXECUTION_MODE_DIFFERS, C.ROLE_DIFFERS)),
                          (LIST, LIST, (C.EXECUTION_MODE_DIFFERS,))])
        self.assertEqual(batch(candidate).reasons, (SR.UNSUPPORTED_SCENARIO,))
        both = batch(candidate, group(REALTIME, "2", "6", comp(IN, "1.5", EFFECTIVE)))
        self.assertEqual(facts(both), (O.QUALIFIED, (), (), ()))
        self.assertEqual(both.component_results[0].percentage_status, PercentageStatus.ROUNDED)

    def test_scope(self):
        fee = batch(group(BATCH, "1", "6", comp(REQUEST, "0.01")))
        self.assertEqual(fee.scope, (IN, OUT, REQUEST))
        self.assertEqual(facts(fee), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_NOT_REPRESENTED,)))
        self.assertEqual([item.status for item in fee.component_results],
                         [S.CONDITIONALLY_COMPARABLE, S.CONDITIONALLY_COMPARABLE, S.INSUFFICIENT_EVIDENCE])
        reference_fee = batch(group(BATCH, "1"), group(REALTIME, "2", "6", comp(REQUEST, unknown("u"))))
        self.assertEqual((reference_fee.scope, reference_fee.component_reasons),
                         ((IN, OUT, REQUEST), (R.VALUE_UNKNOWN, R.VALUE_NOT_REPRESENTED)))
        input_only = batch(group(BATCH, "1", None), group(REALTIME, "2", None))
        self.assertEqual(input_only.scope, (IN, OUT))
        self.assertEqual(facts(input_only), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_NOT_REPRESENTED,)))
        narrow = uniform_rules((DimensionKind.INPUT_TOKENS,), ("execution_mode", "service_tier"), ())
        self.assertEqual(facts(batch(group(BATCH, "1", None), group(REALTIME, "2", None), rules=narrow)),
                         (O.QUALIFIED, (), (), ()))
        made = offer(group(BATCH, "1", None), group(REALTIME, "2", None))
        mixed = qualify_savings(Q.BATCH_SAVINGS, subject(made, BATCH, rules=narrow), subject(made, REALTIME), now=NOW)
        self.assertEqual(mixed.scope, (IN, OUT))
        mixed = qualify_savings(Q.BATCH_SAVINGS, subject(made, BATCH), subject(made, REALTIME, rules=narrow), now=NOW)
        self.assertEqual(mixed.scope, (IN, OUT))
        claim = batch(group(BATCH, "1", "6", comp(CACHED, "0.1", CLAIM)))
        self.assertEqual((claim.scope, claim.outcome), ((IN, OUT), O.QUALIFIED))
        names = [Dimension(DimensionKind.OTHER, name) for name in "fbdaec"]
        image = Dimension(DimensionKind.IMAGE, None)
        ordered = batch(group(BATCH, "1", "6", comp(REQUEST, "1"), comp(CACHED, "1"),
                              *(comp(name, "1") for name in names)),
                        group(REALTIME, "2", "6", comp(image, "1")))
        self.assertEqual(ordered.scope, (IN, OUT, CACHED, REQUEST, image,
                                         *sorted(names, key=lambda item: item.other)))

    def test_non_comparable_wins(self):
        euros = group(REALTIME, "2", None, comp(OUT, "6", currency=known("EUR")))
        result = batch(group(BATCH, "3"), euros)
        self.assertEqual(facts(result), (O.NON_COMPARABLE, (SR.KNOWN_HIGHER_COMPONENT,), (), (R.CURRENCY_MISMATCH,)))
        self.assertEqual(directions(result), (D.HIGHER, None))

    def test_service_tier_savings(self):
        flex = applies(tier="flex")

        def tier(candidate_group, reference_group=None, **kwargs):
            made = offer(candidate_group, reference_group or group())
            return qualify_savings(Q.SERVICE_TIER_SAVINGS, subject(made, candidate_group.applicability, **kwargs),
                                   subject(made, (reference_group or group()).applicability, **kwargs), now=NOW)

        result = tier(group(flex, "1"))
        self.assertEqual(facts(result), (O.QUALIFIED, (), (), ()))
        self.assertEqual(result.component_results[0].conditions, (C.SERVICE_TIER_DIFFERS,))
        self.assertEqual(facts(tier(group(applies("batch", "flex"), "1"), group(BATCH))), (O.QUALIFIED, (), (), ()))
        other_mode = tier(group(applies("batch", "flex"), "1"))
        self.assertEqual(facts(other_mode), (O.INSUFFICIENT_EVIDENCE,
                                             (SR.COUNTERPART_APPLICABILITY_UNRESOLVED, SR.UNSUPPORTED_SCENARIO),
                                             (C.EXECUTION_MODE_DIFFERS,), ()))
        not_standard = tier(group(flex, "1"), group(applies(tier="priority")))
        self.assertEqual(not_standard.reasons, (SR.COUNTERPART_APPLICABILITY_UNRESOLVED,))
        standard_candidate = tier(group(REALTIME, "1"), group(flex))
        self.assertEqual(standard_candidate.reasons, (SR.QUALIFIER_SUBJECT_UNESTABLISHED,
                                                      SR.COUNTERPART_APPLICABILITY_UNRESOLVED))
        loose = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS), (), ())
        no_mode = tier(group(applies(None, "flex"), "1"), group(applies(None)), rules=loose)
        self.assertEqual(facts(no_mode), (O.INSUFFICIENT_EVIDENCE, (SR.COUNTERPART_APPLICABILITY_UNRESOLVED,), (), ()))
        no_tier = tier(group(applies("batch", None), "1"), rules=loose)
        self.assertEqual(no_tier.reasons, (SR.QUALIFIER_SUBJECT_UNESTABLISHED, SR.COUNTERPART_APPLICABILITY_UNRESOLVED,
                                           SR.UNSUPPORTED_SCENARIO))

    def test_time_window_savings_and_cs11(self):
        window = TimeRestriction.bounded(known(T0), known(END), missing())

        def timed(restriction, amount="1", *, reference=None, now=NOW, observed_at=T0):
            candidate = group(applies(time=restriction), amount)
            made = offer(candidate, reference or group(), observed_at=observed_at)
            return qualify_savings(Q.TIME_WINDOW_SAVINGS, subject(made, candidate.applicability),
                                   subject(made, (reference or group()).applicability), now=now)

        result = timed(window)
        self.assertEqual(facts(result), (O.QUALIFIED, (), (), ()))
        self.assertEqual(result.component_results[0].conditions, (C.TIME_WINDOW_DIFFERS,))
        last = timed(window, now=END - US, observed_at=END - timedelta(hours=1))
        self.assertIs(last.outcome, O.QUALIFIED)
        ended = timed(window, now=END, observed_at=END - timedelta(hours=1))
        self.assertEqual(facts(ended), (O.INSUFFICIENT_EVIDENCE, (), (), (R.NOT_APPLICABLE_NOW,)))
        recurring = timed(TimeRestriction.recurring("$.schedule"))
        self.assertEqual(facts(recurring), (O.INSUFFICIENT_EVIDENCE, (), (), (R.SCHEDULE_EVALUATION_DEFERRED,)))
        start_only = timed(TimeRestriction.bounded(known(T0), missing(), missing()))
        self.assertIs(start_only.outcome, O.QUALIFIED)
        unresolved = timed(TimeRestriction.unresolved("$.until", "null_boundary"))
        self.assertEqual(facts(unresolved), (O.INSUFFICIENT_EVIDENCE, (SR.QUALIFIER_SUBJECT_UNESTABLISHED,), (),
                                             (R.RESTRICTION_UNRESOLVED,)))
        empty = timed(TimeRestriction.bounded(missing(), missing(), missing()))
        self.assertEqual(empty.reasons, (SR.QUALIFIER_SUBJECT_UNESTABLISHED,))
        other_window = group(applies(time=TimeRestriction.bounded(known(T0), known(END + timedelta(days=1)),
                                                                  missing())))
        self.assertEqual(timed(window, reference=other_window).reasons, (SR.COUNTERPART_APPLICABILITY_UNRESOLVED,))
        higher = timed(window, "3")
        self.assertEqual(facts(higher), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,), (), ()))
        made = offer(group(), group(BATCH, "1"))
        plain = qualify_savings(Q.TIME_WINDOW_SAVINGS, subject(made, BATCH), subject(made, REALTIME), now=NOW)
        self.assertEqual(facts(plain), (O.INSUFFICIENT_EVIDENCE,
                                        (SR.QUALIFIER_SUBJECT_UNESTABLISHED, SR.UNSUPPORTED_SCENARIO),
                                        (C.EXECUTION_MODE_DIFFERS,), ()))

    def test_discount_and_promotion_savings(self):
        def roles(qualifier, *extra, input_amount="2", output_amount="6", **content):
            made = offer(group(REALTIME, input_amount, output_amount, *extra), **content)
            return qualify_savings(qualifier, subject(made), subject(made), now=NOW)

        effective = (comp(IN, "1", EFFECTIVE), comp(OUT, "6", EFFECTIVE))
        result = roles(Q.DISCOUNT_SAVINGS, *effective)
        self.assertEqual(facts(result), (O.QUALIFIED, (), (), ()))
        self.assertEqual(result.candidate, result.reference)
        self.assertEqual([(item.left.role, item.right.role, item.conditions, item.direction)
                          for item in result.component_results],
                         [(EFFECTIVE, LIST, (C.ROLE_DIFFERS,), D.LOWER), (EFFECTIVE, LIST, (C.ROLE_DIFFERS,), D.EQUAL)])
        one_role = roles(Q.DISCOUNT_SAVINGS, comp(IN, "1", EFFECTIVE))
        self.assertEqual(facts(one_role), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_NOT_REPRESENTED,)))
        no_list = roles(Q.DISCOUNT_SAVINGS, *effective, output_amount=None)
        self.assertEqual(facts(no_list), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_NOT_REPRESENTED,)))
        claim_only = roles(Q.DISCOUNT_SAVINGS, comp(IN, "9", CLAIM), comp(OUT, "9", CLAIM))
        self.assertEqual(facts(claim_only), (O.INSUFFICIENT_EVIDENCE, (), (), (R.VALUE_NOT_REPRESENTED,)))
        self.assertEqual(directions(claim_only), (None, None))
        dearer = roles(Q.DISCOUNT_SAVINGS, comp(IN, "3", EFFECTIVE), comp(OUT, "6", EFFECTIVE))
        self.assertEqual(facts(dearer), (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT,), (), ()))
        same = roles(Q.DISCOUNT_SAVINGS, comp(IN, "2", EFFECTIVE), comp(OUT, "6", EFFECTIVE))
        self.assertEqual(facts(same), (O.NOT_QUALIFIED, (SR.NO_LOWER_COMPONENT,), (), ()))

        def program(kind=ProgramReferenceKind.PROMOTION, established=True):
            return (ProgramReference("spring", kind, established, provenance()),)

        self.assertEqual(facts(roles(Q.PROMOTION_SAVINGS, *effective, program_references=program())),
                         (O.QUALIFIED, (), (), ()))
        self.assertEqual(facts(roles(Q.DISCOUNT_SAVINGS, *effective, program_references=program())),
                         (O.QUALIFIED, (), (), ()))
        for references in ((), program(established=False), program(ProgramReferenceKind.CAMPAIGN),
                           program(ProgramReferenceKind.PRICE_PROGRAM)):
            with self.subTest(references=len(references)):
                self.assertEqual(facts(roles(Q.PROMOTION_SAVINGS, *effective, program_references=references)),
                                 (O.INSUFFICIENT_EVIDENCE, (SR.PROMOTION_UNESTABLISHED,), (), ()))
        self.assertEqual(facts(roles(Q.PROMOTION_SAVINGS, comp(IN, "3", EFFECTIVE), comp(OUT, "6", EFFECTIVE))),
                         (O.NOT_QUALIFIED, (SR.KNOWN_HIGHER_COMPONENT, SR.PROMOTION_UNESTABLISHED), (), ()))

    def test_which_groups_a_qualifier_takes(self):
        made = offer(group(), group(BATCH, "1"))
        first, second = subject(made, BATCH), subject(made, REALTIME)
        for qualifier in (Q.DISCOUNT_SAVINGS, Q.PROMOTION_SAVINGS):
            with self.subTest(qualifier=qualifier.name), self.assertRaises(ValueError):
                qualify_savings(qualifier, first, second, now=NOW)
        for qualifier in (Q.BATCH_SAVINGS, Q.SERVICE_TIER_SAVINGS, Q.TIME_WINDOW_SAVINGS):
            with self.subTest(qualifier=qualifier.name), self.assertRaises(ValueError):
                qualify_savings(qualifier, first, first, now=NOW)
        history = offer(group(), group(BATCH, "1"), earlier=(group(), group(BATCH, "0.5")))
        with self.assertRaises(ValueError):
            qualify_savings(Q.DISCOUNT_SAVINGS, subject(history, BATCH), subject(history, BATCH, occurrence=0), now=NOW)
        for bad in [("BATCH_SAVINGS", first, second), (Q.BATCH_SAVINGS, made, second), (Q.BATCH_SAVINGS, first, None)]:
            with self.assertRaises(TypeError): qualify_savings(*bad, now=NOW)
        with self.assertRaises(ValueError): qualify_savings(Q.BATCH_SAVINGS, first, second, now=datetime(2026, 11, 1))
        with self.assertRaises(TypeError): qualify_savings(Q.BATCH_SAVINGS, first, second, NOW)

    def test_model_scope_and_history(self):
        sibling = offer(group(BATCH, "1"), discriminator=ProductDiscriminator(
            DiscriminatorKind.EXECUTION_MODE_PRODUCT, "batch"))
        same_model = qualify_savings(Q.BATCH_SAVINGS, subject(sibling), subject(offer()), now=NOW)
        self.assertEqual(facts(same_model), (O.QUALIFIED, (), (), ()))
        elsewhere = qualify_savings(Q.BATCH_SAVINGS, subject(sibling), subject(offer(seller="t")), now=NOW)
        self.assertEqual(facts(elsewhere), (O.INSUFFICIENT_EVIDENCE, (), (), (R.MODEL_EQUIVALENCE_UNRESOLVED,)))
        history = offer(group(), group(BATCH, "1"), earlier=(group(), group(BATCH, "0.5")))
        past = qualify_savings(Q.BATCH_SAVINGS, subject(history, BATCH, occurrence=0),
                               subject(history, REALTIME, occurrence=0), now=NOW)
        self.assertEqual(facts(past), (O.INSUFFICIENT_EVIDENCE, (), (), (R.NOT_CURRENT,)))
        self.assertEqual((past.candidate.occurrence_index, past.reference.occurrence_index), (0, 0))

    def test_qualifier_requirements_add_to_the_component_requirements(self):
        rules = ComparisonRules((IN, OUT), ("execution_mode", "service_tier"),
                                tuple((q, ("region",) if q is Q.BATCH_SAVINGS else ()) for q in Q),
                                tuple((q, ()) for q in Q))
        made = offer(group(applies(tier="flex")), group(BATCH, "1"), group())
        flex, cheap, plain = (subject(made, item, rules=rules) for item in (applies(tier="flex"), BATCH, REALTIME))
        self.assertIs(compared(cheap, plain).status, S.CONDITIONALLY_COMPARABLE)
        self.assertEqual(facts(qualify_savings(Q.BATCH_SAVINGS, cheap, plain, now=NOW)),
                         (O.INSUFFICIENT_EVIDENCE, (), (), (R.APPLICABILITY_UNRESOLVED,)))
        self.assertIs(qualify_savings(Q.SERVICE_TIER_SAVINGS, flex, plain, now=NOW).outcome, O.NOT_QUALIFIED)
        component_only = ComparisonRules((IN, OUT), ("region",), tuple((q, ()) for q in Q), tuple((q, ()) for q in Q))
        for rules in ((component_only, RULES), (RULES, component_only)):
            result = qualify_savings(Q.BATCH_SAVINGS, subject(made, BATCH, rules=rules[0]),
                                     subject(made, REALTIME, rules=rules[1]), now=NOW)
            self.assertEqual(facts(result), (O.INSUFFICIENT_EVIDENCE, (), (), (R.APPLICABILITY_UNRESOLVED,)))

    def test_cs17_several_problems_at_once(self):
        bare = Applicability.unrepresented()
        made = offer(
            PriceGroup(applies("batch", region="eu"), (comp(IN, "3"), comp(OUT, null()),
                                                       comp(CACHED, "1", currency=known("EUR")))),
            PriceGroup(applies(None, region="us"), (comp(IN, "2"), comp(OUT, "6"), comp(CACHED, "1"))),
            PriceGroup(bare, (comp(REQUEST, "0.01"),)),
            uninterpreted=(uninterpreted_field("$.fee", "1", FieldClass.CHARGE_POSSIBLE),))
        result = qualify_savings(Q.BATCH_SAVINGS, subject(made, applies("batch", region="eu")),
                                 subject(made, applies(None, region="us")), now=NOW)
        self.assertEqual(facts(result), (
            O.NON_COMPARABLE,
            (SR.COUNTERPART_APPLICABILITY_UNRESOLVED, SR.OFFER_WIDE_CHARGE_UNRESOLVED, SR.OTHER_CHARGES_UNRESOLVED,
             SR.UNSUPPORTED_SCENARIO),
            (C.REGION_DIFFERS,), (R.CURRENCY_MISMATCH, R.VALUE_NULL, R.APPLICABILITY_UNRESOLVED)))
        self.assertEqual([item.status for item in result.component_results],
                         [S.INSUFFICIENT_EVIDENCE, S.INSUFFICIENT_EVIDENCE, S.NON_COMPARABLE])
        self.assertEqual([item.assumptions for item in result.component_results], [("other_charges_unresolved",)] * 3)

    def test_am10_production_declarations_make_every_qualification_insufficient(self):
        bare = Applicability.unrepresented()
        for policy in (openrouter, ci_v1):
            rules = uniform_rules(policy.PRIMARY_SCOPE, policy.APPLICABILITY_REQUIREMENTS, policy.SUPPORTED_SCENARIOS)
            made = offer(group(bare, "2", "6", comp(IN, "1", EFFECTIVE), comp(OUT, "7", EFFECTIVE)))
            only = subject(made, rules=rules)
            for qualifier in (Q.DISCOUNT_SAVINGS, Q.PROMOTION_SAVINGS):
                with self.subTest(policy=policy.POLICY.policy_id, qualifier=qualifier.name):
                    result = qualify_savings(qualifier, only, only, now=NOW)
                    self.assertIs(result.outcome, O.INSUFFICIENT_EVIDENCE)
                    self.assertEqual(result.component_reasons, (R.APPLICABILITY_UNRESOLVED,))
                    self.assertEqual(directions(result), (None, None))
            other = subject(offer(group(bare, "9", "9"), catalog="m", discriminator=ProductDiscriminator(
                DiscriminatorKind.ROUTE_PRODUCT, "x")), rules=rules)
            for qualifier in (Q.BATCH_SAVINGS, Q.SERVICE_TIER_SAVINGS, Q.TIME_WINDOW_SAVINGS):
                with self.subTest(policy=policy.POLICY.policy_id, qualifier=qualifier.name):
                    result = qualify_savings(qualifier, only, other, now=NOW)
                    self.assertIs(result.outcome, O.INSUFFICIENT_EVIDENCE)
                    self.assertIn(R.APPLICABILITY_UNRESOLVED, result.component_reasons)
                    self.assertIn(SR.QUALIFIER_SUBJECT_UNESTABLISHED, result.reasons)

    def test_every_outcome_agrees_with_an_independent_reading_of_the_procedure(self):
        amounts = ("1", "2", "3", unknown("u"))
        seen = set()
        for candidate_in in amounts:
            for candidate_out in amounts:
                for region in (None, "eu"):
                    for supported in (False, True):
                        for euros in (False, True):
                            for fee in (False, True):
                                out = comp(OUT, candidate_out, currency=known("EUR" if euros else "USD"))
                                candidate = group(applies("batch", region="us" if region else None), candidate_in,
                                                  None, out)
                                reference = group(applies(region=region), "2", "2")
                                others = (PriceGroup(Applicability.unrepresented(), (comp(REQUEST, "1"),)),) * fee
                                rules = rules_with(C.REGION_DIFFERS) if supported else RULES
                                result = batch(candidate, reference, *others, rules=rules)
                                known_pair = [type(a) is str for a in (candidate_in, candidate_out)]
                                valid = [known_pair[0], known_pair[1] and not euros]
                                higher = [valid[0] and candidate_in == "3", valid[1] and candidate_out == "3"]
                                lower = [valid[0] and candidate_in == "1", valid[1] and candidate_out == "1"]
                                if euros:
                                    expected = O.NON_COMPARABLE
                                elif any(higher):
                                    expected = O.NOT_QUALIFIED
                                elif not all(valid) or fee or (region and not supported):
                                    expected = O.INSUFFICIENT_EVIDENCE
                                elif not any(lower):
                                    expected = O.NOT_QUALIFIED
                                else:
                                    expected = O.QUALIFIED_WITH_CONDITIONS if region else O.QUALIFIED
                                self.assertIs(result.outcome, expected,
                                              (candidate_in, candidate_out, region, supported, euros, fee))
                                self.assertEqual(SR.KNOWN_HIGHER_COMPONENT in result.reasons, any(higher))
                                seen.add((result.outcome, SR.NO_LOWER_COMPONENT in result.reasons))
        self.assertEqual(seen, {(O.NON_COMPARABLE, False), (O.NOT_QUALIFIED, False), (O.NOT_QUALIFIED, True),
                                (O.INSUFFICIENT_EVIDENCE, False), (O.QUALIFIED_WITH_CONDITIONS, False),
                                (O.QUALIFIED, False)})



if __name__ == "__main__":
    unittest.main()
