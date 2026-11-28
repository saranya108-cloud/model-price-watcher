"""Gate 1b U6a: component comparison and savings qualification (E.2–E.5; AM-10; CS-1 to CS-17)."""

import ast
import dataclasses
import unittest
from datetime import datetime, timedelta, timezone
from decimal import MAX_EMAX, MIN_EMIN, Decimal, localcontext
from pathlib import Path

from model_price_watcher.offers import compare
from model_price_watcher.offers.compare import (
    ATTRIBUTES, ComparisonRules, GroupSubject, compare_offer_component, uniform_rules,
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


if __name__ == "__main__":
    unittest.main()
