"""Gate 1b U6c: the FREE records (AM-1 §3–§4, AM-2, AM-3 §2 and §4, AM-5 §8)."""

import dataclasses
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from model_price_watcher.offers.model import (
    ApplicabilityState, BillingScope, CapSource, ChargeScope, ClassificationKind, Dimension, DimensionKind,
    FreeAssessment, FreeAssurance, FreeBasisKind, FreeDealReason, FreeDiscovery, FreeWarning, FreeWarningCode,
    FreshnessAssessment, FreshnessBasisKind, FreshnessCategory, FreshnessState, assurance_under,
)
from model_price_watcher.offers.values import EvidenceKind, EvidenceRef, known

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
W = FreeWarningCode
VERIFIED, QUALIFIED, POSSIBLE = FreeAssurance.VERIFIED, FreeAssurance.QUALIFIED, FreeAssurance.POSSIBLE
WITHIN, BEYOND = ChargeScope.WITHIN_FREE_SCOPE, ChargeScope.BEYOND_ALLOWANCE
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
REQUEST = Dimension(DimensionKind.REQUEST, None)
SCOPE = BillingScope("test_scope", "$.pricing", True)
REF = EvidenceRef(EvidenceKind.FEED_OBSERVATION, 1, "m", "test", "https://example.test/c", None, "$", T0)
P = "$.price_groups[0].components[0]"


def warning(code, cap, depends_on=(P,), dimensions=(), charge_scope=None, amount=None, scope_code=None):
    return FreeWarning(code, cap, depends_on, dimensions, charge_scope, amount, scope_code)


def charge(scope=WITHIN, amount="0.01", depends_on=(P,)):
    return warning(W.KNOWN_ADDITIONAL_CHARGE, POSSIBLE if scope is WITHIN else QUALIFIED, depends_on, (REQUEST,),
                   scope, Decimal(amount))


def assessment(warnings=(), **changes):
    fields = dict(offer_id="mpwo1:" + "a" * 64, occurrence_index=0, group_index=0,
                  basis_kind=FreeBasisKind.ZERO_PRIMARY_RATES, basis_components=(P,), asserted_scope=SCOPE,
                  assurance=assurance_under(tuple(warnings)), warnings=tuple(warnings), unresolved=(),
                  rule_id="cls.free.discovery", rule_version=1, justification=(REF,))
    fields.update(changes)
    return FreeAssessment(**fields)


def freshness(state=FreshnessState.FRESH):
    return FreshnessAssessment(FreshnessCategory.LIVE_FEED, FreshnessBasisKind.OBSERVED, known(T0),
                               T0 + timedelta(hours=24), CapSource.LIMIT, state)


class VocabularyTests(unittest.TestCase):
    def test_the_vocabulary(self):
        self.assertEqual([item.name for item in FreeBasisKind], ["ZERO_PRIMARY_RATES", "DECLARED_FREE_CONDITION"])
        self.assertEqual([item.name for item in FreeAssurance], ["VERIFIED", "QUALIFIED", "POSSIBLE"])
        self.assertEqual([item.name for item in FreeWarningCode], [
            "ADDITIONAL_CHARGES_UNRESOLVED", "KNOWN_ADDITIONAL_CHARGE", "USAGE_LIMITED", "USAGE_LIMIT_UNKNOWN",
            "OVERAGE_CHARGES_UNKNOWN", "TEMPORARY_FREE", "TIME_WINDOW_RESTRICTED", "SCHEDULE_EVALUATION_DEFERRED",
            "ELIGIBILITY_RESTRICTED", "PARTIAL_ZERO_RATE_ONLY", "PRICING_SCOPE_INCOMPLETE"])
        self.assertEqual([item.name for item in ChargeScope], ["WITHIN_FREE_SCOPE", "BEYOND_ALLOWANCE"])
        self.assertEqual([item.name for item in FreeDealReason], ["FREE_VERIFIED", "FREE_QUALIFIED"])
        for kind in (FreeBasisKind, FreeAssurance, FreeWarningCode, ChargeScope, FreeDealReason):
            self.assertEqual([item.value for item in kind], [item.name.lower() for item in kind])
        self.assertIn(ClassificationKind.FREE, ClassificationKind)

    def test_field_order_is_part_of_the_contract(self):
        names = lambda kind: [field.name for field in dataclasses.fields(kind)]
        self.assertEqual(names(BillingScope), ["label_code", "root", "complete"])
        self.assertEqual(names(FreeWarning), ["code", "cap", "depends_on", "dimensions", "charge_scope", "amount",
                                              "scope_code"])
        self.assertEqual(names(FreeAssessment), [
            "offer_id", "occurrence_index", "group_index", "basis_kind", "basis_components", "asserted_scope",
            "assurance", "warnings", "unresolved", "rule_id", "rule_version", "justification"])
        self.assertEqual(names(FreeDiscovery), ["offer_id", "occurrence_index", "group_index",
                                                "applicability_at_now", "freshness", "current_discoverable"])

    def test_fd15_no_record_says_that_a_user_qualifies(self):
        for kind in (FreeWarning, FreeAssessment, FreeDiscovery):
            for field in dataclasses.fields(kind):
                self.assertNotIn("qualif", field.name)
                self.assertNotIn("user", field.name)


class BillingScopeTests(unittest.TestCase):
    def test_a_scope(self):
        self.assertEqual(BillingScope("a", None, False).root, None)
        self.assertEqual(SCOPE.label_code, "test_scope")
        for bad in (dict(label_code=1), dict(root=1), dict(complete=1), dict(complete=None)):
            with self.assertRaises(TypeError):
                BillingScope(**{**dict(label_code="a", root="$.p", complete=True), **bad})
        for bad in (dict(label_code=" "), dict(root="")):
            with self.assertRaises(ValueError):
                BillingScope(**{**dict(label_code="a", root="$.p", complete=True), **bad})


class FreeWarningTests(unittest.TestCase):
    def test_every_code_with_its_cap(self):
        made = [warning(W.ADDITIONAL_CHARGES_UNRESOLVED, POSSIBLE), charge(WITHIN), charge(BEYOND),
                warning(W.USAGE_LIMITED, QUALIFIED), warning(W.USAGE_LIMIT_UNKNOWN, None),
                warning(W.OVERAGE_CHARGES_UNKNOWN, QUALIFIED, dimensions=(REQUEST,)),
                warning(W.OVERAGE_CHARGES_UNKNOWN, POSSIBLE, dimensions=(REQUEST,)),
                warning(W.TEMPORARY_FREE, QUALIFIED), warning(W.TIME_WINDOW_RESTRICTED, QUALIFIED),
                warning(W.SCHEDULE_EVALUATION_DEFERRED, QUALIFIED), warning(W.ELIGIBILITY_RESTRICTED, QUALIFIED),
                warning(W.PARTIAL_ZERO_RATE_ONLY, POSSIBLE, dimensions=(IN, OUT), scope_code="code"),
                warning(W.PRICING_SCOPE_INCOMPLETE, POSSIBLE, dimensions=(REQUEST,))]
        self.assertEqual({item.code for item in made}, set(FreeWarningCode))
        self.assertEqual(charge().amount, Decimal("0.01"))

    def test_the_wrong_cap_is_refused(self):
        dimensions = {W.KNOWN_ADDITIONAL_CHARGE: (REQUEST,), W.OVERAGE_CHARGES_UNKNOWN: (REQUEST,),
                      W.PARTIAL_ZERO_RATE_ONLY: (IN,), W.PRICING_SCOPE_INCOMPLETE: (IN,)}
        allowed = {W.ADDITIONAL_CHARGES_UNRESOLVED: {POSSIBLE}, W.USAGE_LIMITED: {QUALIFIED},
                   W.USAGE_LIMIT_UNKNOWN: {None}, W.OVERAGE_CHARGES_UNKNOWN: {QUALIFIED, POSSIBLE},
                   W.TEMPORARY_FREE: {QUALIFIED}, W.TIME_WINDOW_RESTRICTED: {QUALIFIED},
                   W.SCHEDULE_EVALUATION_DEFERRED: {QUALIFIED}, W.ELIGIBILITY_RESTRICTED: {QUALIFIED},
                   W.PARTIAL_ZERO_RATE_ONLY: {POSSIBLE}, W.PRICING_SCOPE_INCOMPLETE: {POSSIBLE}}
        refused = 0
        for code, good in allowed.items():
            for cap in (None, VERIFIED, QUALIFIED, POSSIBLE):
                build = lambda: warning(code, cap, dimensions=dimensions.get(code, ()),
                                        scope_code="c" if code is W.PARTIAL_ZERO_RATE_ONLY else None)
                if cap in good:
                    self.assertIs(build().cap, cap)
                else:
                    refused += 1
                    with self.assertRaises(ValueError, msg=(code, cap)):
                        build()
        self.assertEqual(refused, 29)
        for scope, good in ((WITHIN, POSSIBLE), (BEYOND, QUALIFIED)):
            for cap in (None, VERIFIED, QUALIFIED, POSSIBLE):
                build = lambda: warning(W.KNOWN_ADDITIONAL_CHARGE, cap, (P,), (REQUEST,), scope, Decimal("1"))
                if cap is good:
                    self.assertIs(build().charge_scope, scope)
                else:
                    with self.assertRaises(ValueError, msg=(scope, cap)):
                        build()

    def test_what_each_code_carries(self):
        for code in FreeWarningCode:
            if code not in (W.KNOWN_ADDITIONAL_CHARGE, W.OVERAGE_CHARGES_UNKNOWN, W.PARTIAL_ZERO_RATE_ONLY,
                            W.PRICING_SCOPE_INCOMPLETE):
                cap = {W.ADDITIONAL_CHARGES_UNRESOLVED: POSSIBLE, W.USAGE_LIMIT_UNKNOWN: None}.get(code, QUALIFIED)
                with self.assertRaises(ValueError, msg=code):
                    warning(code, cap, dimensions=(IN,))
            if code is not W.KNOWN_ADDITIONAL_CHARGE:
                cap = None if code is W.USAGE_LIMIT_UNKNOWN else QUALIFIED
                for extra in (dict(charge_scope=WITHIN), dict(amount=Decimal("1"))):
                    with self.assertRaises(ValueError, msg=(code, extra)):
                        warning(code, cap, **extra)
        for count in ((), (IN, REQUEST)):
            with self.assertRaises(ValueError):
                warning(W.KNOWN_ADDITIONAL_CHARGE, POSSIBLE, (P,), count, WITHIN, Decimal("1"))
            with self.assertRaises(ValueError):
                warning(W.OVERAGE_CHARGES_UNKNOWN, POSSIBLE, dimensions=count)
        for code in (W.PARTIAL_ZERO_RATE_ONLY, W.PRICING_SCOPE_INCOMPLETE):
            with self.assertRaises(ValueError):
                warning(code, POSSIBLE, scope_code="c" if code is W.PARTIAL_ZERO_RATE_ONLY else None)
        with self.assertRaises(ValueError):
            warning(W.PARTIAL_ZERO_RATE_ONLY, POSSIBLE, dimensions=(IN,))
        with self.assertRaises(ValueError):
            warning(W.PARTIAL_ZERO_RATE_ONLY, POSSIBLE, dimensions=(IN,), scope_code=" ")
        with self.assertRaises(ValueError):
            warning(W.PRICING_SCOPE_INCOMPLETE, POSSIBLE, dimensions=(IN,), scope_code="c")
        with self.assertRaises(ValueError):
            warning(W.USAGE_LIMITED, QUALIFIED, scope_code="c")

    def test_a_known_charge_carries_its_scope_and_a_positive_amount(self):
        build = lambda scope, amount: warning(W.KNOWN_ADDITIONAL_CHARGE, POSSIBLE, (P,), (REQUEST,), scope, amount)
        for scope, amount in ((None, Decimal("1")), (WITHIN, None), (WITHIN, Decimal("0")), (WITHIN, Decimal("-1")),
                              (WITHIN, Decimal("NaN")), (WITHIN, Decimal("Infinity"))):
            with self.assertRaises(ValueError, msg=(scope, amount)):
                build(scope, amount)
        for scope, amount in (("within_free_scope", Decimal("1")), (WITHIN, 1), (WITHIN, "1")):
            with self.assertRaises(TypeError, msg=(scope, amount)):
                build(scope, amount)

    def test_pointers_and_dimensions_are_ordered(self):
        for bad in ((), ("b", "a"), ("a", "a"), ("a", " ")):
            with self.assertRaises(ValueError, msg=bad):
                warning(W.USAGE_LIMITED, QUALIFIED, bad)
        for bad in ([P], (1,), P):
            with self.assertRaises(TypeError, msg=bad):
                warning(W.USAGE_LIMITED, QUALIFIED, bad)
        for bad in ((OUT, IN), (IN, IN)):
            with self.assertRaises(ValueError, msg=bad):
                warning(W.PRICING_SCOPE_INCOMPLETE, POSSIBLE, dimensions=bad)
        for bad in ([IN], ("in",)):
            with self.assertRaises(TypeError, msg=bad):
                warning(W.PRICING_SCOPE_INCOMPLETE, POSSIBLE, dimensions=bad)
        for bad in (dict(code="usage_limited"), dict(cap="qualified"), dict(scope_code=1)):
            with self.assertRaises(TypeError, msg=bad):
                FreeWarning(**{**dict(code=W.USAGE_LIMITED, cap=QUALIFIED, depends_on=(P,), dimensions=(),
                                      charge_scope=None, amount=None, scope_code=None), **bad})


class AssuranceTests(unittest.TestCase):
    def test_the_assurance_is_the_weakest_cap(self):
        limited = warning(W.USAGE_LIMITED, QUALIFIED)
        unknown = warning(W.USAGE_LIMIT_UNKNOWN, None)
        partial = warning(W.PRICING_SCOPE_INCOMPLETE, POSSIBLE, dimensions=(REQUEST,))
        self.assertIs(assurance_under(()), VERIFIED)
        self.assertIs(assurance_under((unknown,)), VERIFIED)
        self.assertIs(assurance_under((unknown, limited)), QUALIFIED)
        self.assertIs(assurance_under((limited, partial)), POSSIBLE)
        self.assertIs(assurance_under((partial, limited, unknown)), POSSIBLE)
        with self.assertRaises(TypeError):
            assurance_under([limited])
        with self.assertRaises(TypeError):
            assurance_under((W.USAGE_LIMITED,))


class FreeAssessmentTests(unittest.TestCase):
    def test_an_assessment(self):
        made = assessment([warning(W.USAGE_LIMIT_UNKNOWN, None, ("$.usage_limits",))],
                          unresolved=("$.usage_limits",))
        self.assertIs(made.assurance, VERIFIED)
        self.assertEqual((made.rule_id, made.rule_version), ("cls.free.discovery", 1))
        self.assertIs(assessment(basis_kind=FreeBasisKind.DECLARED_FREE_CONDITION).basis_kind,
                      FreeBasisKind.DECLARED_FREE_CONDITION)

    def test_the_assurance_must_follow_the_warnings(self):
        limited = warning(W.USAGE_LIMITED, QUALIFIED)
        for wrong in (VERIFIED, POSSIBLE):
            with self.assertRaises(ValueError):
                assessment([limited], assurance=wrong)
        with self.assertRaises(ValueError):
            assessment([], assurance=QUALIFIED)

    def test_warnings_are_ordered_by_code_then_depends_on_then_dimensions(self):
        first, second = charge(depends_on=("a",)), charge(depends_on=("b",))
        limited = warning(W.USAGE_LIMITED, QUALIFIED)
        self.assertEqual(len(assessment([first, second, limited]).warnings), 3)
        for bad in ([second, first], [limited, first], [first, first]):
            with self.assertRaises(ValueError):
                assessment(bad)
        over_in = warning(W.OVERAGE_CHARGES_UNKNOWN, POSSIBLE, dimensions=(IN,))
        over_request = warning(W.OVERAGE_CHARGES_UNKNOWN, POSSIBLE, dimensions=(REQUEST,))
        self.assertEqual(over_in.depends_on, over_request.depends_on)
        self.assertEqual(assessment([over_in, over_request]).warnings, (over_in, over_request))
        for bad in ([over_request, over_in], [over_in, over_in]):
            with self.assertRaises(ValueError):
                assessment(bad)

    def test_values_are_checked(self):
        for bad in (dict(occurrence_index=-1), dict(group_index=-1), dict(basis_components=()),
                    dict(basis_components=("b", "a")), dict(unresolved=("b", "a")), dict(unresolved=("a", "a")),
                    dict(unresolved=(" ",)), dict(rule_id=" "), dict(rule_version=0), dict(justification=())):
            with self.assertRaises(ValueError, msg=bad):
                assessment(**bad)
        for bad in (dict(offer_id=1), dict(occurrence_index="0"), dict(occurrence_index=True), dict(group_index=None),
                    dict(basis_kind="zero_primary_rates"), dict(basis_components=[P]), dict(asserted_scope="s"),
                    dict(assurance="verified"), dict(warnings=("w",)), dict(unresolved=[]),
                    dict(rule_id=1), dict(rule_version="1"), dict(justification=[REF]), dict(justification=("r",))):
            with self.assertRaises(TypeError, msg=bad):
                assessment(**bad)


class FreeDiscoveryTests(unittest.TestCase):
    def build(self, applicability, fresh, discoverable, **changes):
        fields = dict(offer_id="o", occurrence_index=0, group_index=0, applicability_at_now=applicability,
                      freshness=fresh, current_discoverable=discoverable)
        fields.update(changes)
        return FreeDiscovery(**fields)

    def test_am5_8_discoverable_exactly_when_fresh_and_applicable(self):
        seen = set()
        for state in ApplicabilityState:
            for fresh_state in FreshnessState:
                if fresh_state is FreshnessState.UNVERIFIABLE:
                    fresh = FreshnessAssessment(FreshnessCategory.LIVE_FEED, FreshnessBasisKind.OBSERVED,
                                                known(T0), None, None, fresh_state)
                else:
                    fresh = freshness(fresh_state)
                expected = fresh_state is FreshnessState.FRESH and state in (
                    ApplicabilityState.APPLICABLE, ApplicabilityState.NO_DECLARED_RESTRICTION)
                self.assertIs(self.build(state, fresh, expected).current_discoverable, expected)
                with self.assertRaises(ValueError, msg=(state, fresh_state)):
                    self.build(state, fresh, not expected)
                seen.add(expected)
        self.assertEqual(seen, {True, False})

    def test_no_facts_means_not_discoverable(self):
        self.assertIs(self.build(None, None, False).current_discoverable, False)
        with self.assertRaises(ValueError):
            self.build(None, None, True)
        with self.assertRaises(ValueError):
            self.build(ApplicabilityState.APPLICABLE, None, False)
        with self.assertRaises(ValueError):
            self.build(None, freshness(), False)

    def test_values_are_checked(self):
        good = (ApplicabilityState.APPLICABLE, freshness(), True)
        for bad in (dict(occurrence_index=-1), dict(group_index=-1)):
            with self.assertRaises(ValueError, msg=bad):
                self.build(*good, **bad)
        for bad in (dict(offer_id=1), dict(occurrence_index="0"), dict(group_index=None),
                    dict(applicability_at_now="applicable"), dict(freshness="fresh"),
                    dict(current_discoverable=1)):
            with self.assertRaises(TypeError, msg=bad):
                self.build(*good, **bad)


if __name__ == "__main__":
    unittest.main()
