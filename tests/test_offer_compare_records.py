"""Gate 1b U6a: comparison and savings records (C.10, C.11, E.2, E.3; AM-10 §4)."""

import dataclasses
import hashlib
import itertools
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from model_price_watcher.offers.canonical import encode_tagged, tag
from model_price_watcher.offers.model import (
    ASSUMPTION_OTHER_CHARGES_UNRESOLVED, DEFINING_DIFFERENCE, EXECUTION_MODE_BATCH, EXECUTION_MODE_REALTIME,
    SERVICE_TIER_STANDARD, CommercialRole, ComparisonCondition, ComparisonDirection, ComparisonReason,
    ComparisonStatus, ComponentComparison, ComponentRef, Dimension, DimensionKind, GroupRef, PercentageStatus,
    SavingsOutcome, SavingsQualification, SavingsQualifier, SavingsReason, comparison_status, savings_outcome,
)

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
R, C, S, D = ComparisonReason, ComparisonCondition, ComparisonStatus, ComparisonDirection
Q, O, SR = SavingsQualifier, SavingsOutcome, SavingsReason
IN, OUT = Dimension(DimensionKind.INPUT_TOKENS, None), Dimension(DimensionKind.OUTPUT_TOKENS, None)
CANDIDATE, REFERENCE = GroupRef("mpwo1:" + "a" * 64, 0, 1), GroupRef("mpwo1:" + "a" * 64, 0, 0)
LIST = CommercialRole.LIST


def comparison(dimension=IN, **replaced):
    fields = dict(left=ComponentRef(CANDIDATE, dimension, LIST), right=ComponentRef(REFERENCE, dimension, LIST),
                  status=S.CONDITIONALLY_COMPARABLE, reasons=(), conditions=(C.EXECUTION_MODE_DIFFERS,),
                  assumptions=(), direction=D.LOWER, delta=Decimal("1"), percentage=Decimal("50"),
                  percentage_status=PercentageStatus.EXACT, evaluated_at=T0)
    fields.update(replaced)
    return ComponentComparison(**fields)


def blocked(dimension=IN, reasons=(R.VALUE_UNKNOWN,), **replaced):
    fields = dict(status=comparison_status(reasons, (C.EXECUTION_MODE_DIFFERS,)), reasons=reasons, direction=None,
                  delta=None, percentage=None, percentage_status=None)
    fields.update(replaced)
    return comparison(dimension, **fields)


def level(dimension=OUT):
    return comparison(dimension, direction=D.EQUAL, delta=Decimal("0"), percentage=Decimal("0"))


def higher(dimension=OUT):
    return comparison(dimension, direction=D.HIGHER, delta=Decimal("-1"), percentage=Decimal("-50"))


def qualification(**replaced):
    fields = dict(qualifier=Q.BATCH_SAVINGS, candidate=CANDIDATE, reference=REFERENCE, scope=(IN, OUT),
                  component_results=(comparison(), level()), outcome=O.QUALIFIED, conditions=(), reasons=(),
                  evaluated_at=T0)
    fields.update(replaced)
    return SavingsQualification(**fields)


class VocabularyTests(unittest.TestCase):
    def test_names_and_order(self):
        self.assertEqual([m.name for m in S], ["NON_COMPARABLE", "INSUFFICIENT_EVIDENCE", "CONDITIONALLY_COMPARABLE",
                                               "DIRECTLY_COMPARABLE"])
        self.assertEqual([m.name for m in R], [
            "DIMENSION_MISMATCH", "CURRENCY_MISMATCH", "UNIT_KIND_MISMATCH", "MODEL_EQUIVALENCE_UNRESOLVED",
            "VALUE_MISSING", "VALUE_NULL", "VALUE_MALFORMED", "VALUE_UNSUPPORTED", "VALUE_UNINTERPRETED",
            "VALUE_UNKNOWN", "VALUE_NOT_REPRESENTED", "VALUE_NOT_PUBLISHED", "VALUE_UNAVAILABLE",
            "VALUE_NOT_APPLICABLE", "CURRENCY_UNKNOWN", "UNIT_UNKNOWN", "UNIT_SCALING_OUT_OF_RANGE",
            "REFERENCE_CLAIM_ROLE", "NOT_CURRENT", "STALE", "UNVERIFIABLE", "NOT_APPLICABLE_NOW",
            "RESTRICTION_UNRESOLVED", "SCHEDULE_EVALUATION_DEFERRED", "TERMS_UNRESOLVED", "APPLICABILITY_UNRESOLVED",
            "CONTEXT_UNRESOLVED"])
        self.assertEqual([m.name for m in C], [
            "EXECUTION_MODE_DIFFERS", "SERVICE_TIER_DIFFERS", "PRICING_VARIANT_DIFFERS", "CONTEXT_BAND_DIFFERS",
            "REGION_DIFFERS", "DATA_RETENTION_DIFFERS", "TIME_WINDOW_DIFFERS", "ROLE_DIFFERS", "CONDITIONS_DIFFER",
            "ELIGIBILITY_DIFFERS", "USAGE_LIMITS_DIFFER", "PROGRAM_REFERENCES_DIFFER"])
        self.assertEqual([m.name for m in D], ["LOWER", "EQUAL", "HIGHER"])
        self.assertEqual([m.name for m in Q], ["DISCOUNT_SAVINGS", "PROMOTION_SAVINGS", "BATCH_SAVINGS",
                                               "SERVICE_TIER_SAVINGS", "TIME_WINDOW_SAVINGS"])
        self.assertEqual([m.name for m in O], ["NON_COMPARABLE", "NOT_QUALIFIED", "INSUFFICIENT_EVIDENCE",
                                               "QUALIFIED_WITH_CONDITIONS", "QUALIFIED"])
        self.assertEqual([m.name for m in SR], [
            "KNOWN_HIGHER_COMPONENT", "NO_LOWER_COMPONENT", "QUALIFIER_SUBJECT_UNESTABLISHED",
            "COUNTERPART_APPLICABILITY_UNRESOLVED", "PROMOTION_UNESTABLISHED", "OFFER_WIDE_CHARGE_UNRESOLVED",
            "OTHER_CHARGES_UNRESOLVED", "UNSUPPORTED_SCENARIO"])
        for kind in (S, R, C, D, Q, O, SR):
            self.assertEqual([m.value for m in kind], [m.name.lower() for m in kind])
        self.assertEqual((EXECUTION_MODE_BATCH, EXECUTION_MODE_REALTIME, SERVICE_TIER_STANDARD,
                          ASSUMPTION_OTHER_CHARGES_UNRESOLVED),
                         ("batch", "realtime", "standard", "other_charges_unresolved"))
        self.assertEqual(DEFINING_DIFFERENCE, {
            Q.DISCOUNT_SAVINGS: C.ROLE_DIFFERS, Q.PROMOTION_SAVINGS: C.ROLE_DIFFERS,
            Q.BATCH_SAVINGS: C.EXECUTION_MODE_DIFFERS, Q.SERVICE_TIER_SAVINGS: C.SERVICE_TIER_DIFFERS,
            Q.TIME_WINDOW_SAVINGS: C.TIME_WINDOW_DIFFERS})

    def test_e2_status_precedence(self):
        hard = {R.DIMENSION_MISMATCH, R.CURRENCY_MISMATCH, R.UNIT_KIND_MISMATCH}
        for reason in R:
            expected = S.NON_COMPARABLE if reason in hard else S.INSUFFICIENT_EVIDENCE
            self.assertIs(comparison_status((reason,), ()), expected, reason)
            self.assertIs(comparison_status((reason,), (C.ROLE_DIFFERS,)), expected, reason)
        self.assertIs(comparison_status((R.CURRENCY_MISMATCH, R.VALUE_UNKNOWN), ()), S.NON_COMPARABLE)
        self.assertIs(comparison_status((R.VALUE_UNKNOWN, R.STALE), ()), S.INSUFFICIENT_EVIDENCE)
        for condition in C:
            self.assertIs(comparison_status((), (condition,)), S.CONDITIONALLY_COMPARABLE)
        self.assertIs(comparison_status((), ()), S.DIRECTLY_COMPARABLE)
        for bad in [([], ()), ((), []), (("STALE",), ()), ((), ("ROLE_DIFFERS",)), ((C.ROLE_DIFFERS,), ())]:
            with self.subTest(bad=bad), self.assertRaises(TypeError): comparison_status(*bad)


class ComponentComparisonRecordTests(unittest.TestCase):
    def test_a_comparison_is_a_plain_record(self):
        made = comparison()
        self.assertEqual([field.name for field in dataclasses.fields(made)],
                         ["left", "right", "status", "reasons", "conditions", "assumptions", "direction", "delta",
                          "percentage", "percentage_status", "evaluated_at"])
        self.assertEqual([field.name for field in dataclasses.fields(made.left)], ["group", "dimension", "role"])
        self.assertEqual([field.name for field in dataclasses.fields(CANDIDATE)],
                         ["offer_id", "occurrence_index", "group_index"])
        with self.assertRaises(dataclasses.FrozenInstanceError): made.status = S.DIRECTLY_COMPARABLE
        self.assertEqual(comparison(delta=None).delta, None)
        self.assertEqual(comparison(assumptions=("other_charges_unresolved",)).assumptions,
                         (ASSUMPTION_OTHER_CHARGES_UNRESOLVED,))
        comparison(status=S.DIRECTLY_COMPARABLE, conditions=())
        comparison(direction=D.HIGHER, delta=Decimal("-3"), percentage=None,
                   percentage_status=PercentageStatus.ZERO_BASE)
        comparison(direction=D.HIGHER, delta=None, percentage=None, percentage_status=PercentageStatus.NUMERIC_RANGE)
        blocked()
        blocked(reasons=(R.CURRENCY_MISMATCH, R.VALUE_UNKNOWN), assumptions=("other_charges_unresolved",))

    def test_comparison_rules(self):
        for bad in [dict(status=S.DIRECTLY_COMPARABLE), dict(status=S.INSUFFICIENT_EVIDENCE),
                    dict(conditions=(C.ROLE_DIFFERS, C.EXECUTION_MODE_DIFFERS)),
                    dict(conditions=(C.ROLE_DIFFERS, C.ROLE_DIFFERS)), dict(assumptions=("x",)),
                    dict(assumptions=("other_charges_unresolved",) * 2), dict(direction=None),
                    dict(percentage_status=None), dict(percentage_status=PercentageStatus.UNKNOWN_PRICE),
                    dict(percentage_status=PercentageStatus.UNKNOWN_PRICE, percentage=None),
                    dict(percentage=None), dict(percentage_status=PercentageStatus.ZERO_BASE),
                    dict(percentage_status=PercentageStatus.NUMERIC_RANGE), dict(delta=Decimal("0")),
                    dict(delta=Decimal("-1")), dict(direction=D.EQUAL), dict(direction=D.HIGHER),
                    dict(evaluated_at=datetime(2026, 11, 1))]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(ValueError): comparison(**bad)
        for bad in [dict(direction=D.LOWER), dict(delta=Decimal("1")), dict(percentage=Decimal("50")),
                    dict(percentage_status=PercentageStatus.EXACT), dict(reasons=(R.STALE, R.VALUE_UNKNOWN)),
                    dict(reasons=(R.STALE, R.STALE)), dict(status=S.NON_COMPARABLE)]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(ValueError): blocked(**bad)
        for bad in [dict(left=CANDIDATE), dict(right="x"), dict(status="DIRECTLY_COMPARABLE"),
                    dict(reasons=[R.STALE]), dict(reasons=("STALE",)), dict(conditions=[C.ROLE_DIFFERS]),
                    dict(conditions=(R.STALE,)), dict(assumptions=["other_charges_unresolved"]),
                    dict(assumptions=(1,)), dict(direction="LOWER"), dict(delta=1), dict(delta=Decimal("NaN")),
                    dict(percentage="50"), dict(percentage=Decimal("Infinity")), dict(percentage_status="EXACT"),
                    dict(evaluated_at="now")]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(TypeError): comparison(**bad)

    def test_refs(self):
        for bad in [("x" * 70, "0", 0), (5, 0, 0), ("x", True, 0), ("x", 0, None)]:
            with self.subTest(bad=bad), self.assertRaises(TypeError): GroupRef(*bad)
        for bad in [("x", -1, 0), ("x", 0, -1)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError): GroupRef(*bad)
        for bad in [("x", IN, LIST), (CANDIDATE, "input", LIST), (CANDIDATE, IN, "LIST")]:
            with self.subTest(bad=bad), self.assertRaises(TypeError): ComponentRef(*bad)
        self.assertEqual(GroupRef("x", 0, 0), GroupRef("x", 0, 0))

    def test_golden_tagged_text(self):
        self.assertEqual(encode_tagged(tag(comparison(assumptions=("other_charges_unresolved",)))), COMPARISON_TEXT)
        self.assertIn('["direction",["n"]],["delta",["n"]],["percentage",["n"]],["percentage_status",["n"]]',
                      encode_tagged(tag(blocked())))


class SavingsOutcomeTests(unittest.TestCase):
    def test_am10_decision_procedure_step_by_step(self):
        hard = blocked(OUT, (R.CURRENCY_MISMATCH,))
        table = [
            ((comparison(), hard), (), (), O.NON_COMPARABLE),                                  # (a)
            ((higher(IN), hard), (SR.KNOWN_HIGHER_COMPONENT,), (), O.NON_COMPARABLE),          # (a) before (b)
            ((comparison(), higher()), (SR.KNOWN_HIGHER_COMPONENT,), (), O.NOT_QUALIFIED),     # (b)
            ((higher(IN), blocked(OUT)), (SR.KNOWN_HIGHER_COMPONENT,), (), O.NOT_QUALIFIED),   # (b) before (c)
            ((higher(IN), level()), (SR.KNOWN_HIGHER_COMPONENT, SR.UNSUPPORTED_SCENARIO), (C.REGION_DIFFERS,),
             O.NOT_QUALIFIED),
            ((comparison(), blocked(OUT)), (), (), O.INSUFFICIENT_EVIDENCE),                   # (c) a comparison
            ((level(IN), blocked(OUT)), (), (), O.INSUFFICIENT_EVIDENCE),                      # (c) before (d)
            ((comparison(), level()), (SR.OTHER_CHARGES_UNRESOLVED,), (), O.INSUFFICIENT_EVIDENCE),
            ((level(IN), level()), (SR.OFFER_WIDE_CHARGE_UNRESOLVED,), (), O.INSUFFICIENT_EVIDENCE),
            ((level(IN), level()), (SR.NO_LOWER_COMPONENT,), (), O.NOT_QUALIFIED),             # (d)
            ((level(IN), level()), (SR.NO_LOWER_COMPONENT,), (C.REGION_DIFFERS,), O.NOT_QUALIFIED),
            ((comparison(), level()), (), (C.REGION_DIFFERS,), O.QUALIFIED_WITH_CONDITIONS),   # (e)
            ((comparison(), level()), (), (), O.QUALIFIED),                                    # (f)
            ((comparison(),), (), (), O.QUALIFIED),
        ]
        for results, reasons, conditions, expected in table:
            with self.subTest(expected=expected.name, reasons=reasons):
                self.assertIs(savings_outcome(results, reasons, conditions), expected)
        for reason in SR:
            blocking = reason not in (SR.KNOWN_HIGHER_COMPONENT, SR.NO_LOWER_COMPONENT)
            self.assertIs(savings_outcome((comparison(), level()), (reason,), ()),
                          O.INSUFFICIENT_EVIDENCE if blocking else O.QUALIFIED, reason)
        with self.assertRaises(ValueError): savings_outcome((), (), ())
        for bad in [([comparison()], (), ()), ((comparison(),), [], ()), ((comparison(),), (), [C.REGION_DIFFERS]),
                    (("x",), (), ()), ((comparison(),), ("x",), ())]:
            with self.subTest(bad=repr(bad)[:50]), self.assertRaises(TypeError): savings_outcome(*bad)

    def test_every_combination_of_two_components(self):
        kinds = {"lower": comparison, "equal": level, "higher": higher, "insufficient": blocked,
                 "non": lambda dimension: blocked(dimension, (R.UNIT_KIND_MISMATCH,))}
        for (first, make_first), (second, make_second) in itertools.product(kinds.items(), repeat=2):
            for block in (False, True):
                for conditions in ((), (C.REGION_DIFFERS,)):
                    names = (first, second)
                    reasons = (SR.OTHER_CHARGES_UNRESOLVED,) * block
                    if "non" in names:
                        expected = O.NON_COMPARABLE
                    elif "higher" in names:
                        expected = O.NOT_QUALIFIED
                    elif "insufficient" in names or block:
                        expected = O.INSUFFICIENT_EVIDENCE
                    elif "lower" not in names:
                        expected = O.NOT_QUALIFIED
                    else:
                        expected = O.QUALIFIED_WITH_CONDITIONS if conditions else O.QUALIFIED
                    with self.subTest(names=names, block=block, conditions=conditions):
                        self.assertIs(savings_outcome((make_first(IN), make_second(OUT)), reasons, conditions),
                                      expected)


class SavingsQualificationRecordTests(unittest.TestCase):
    def test_a_qualification_is_a_plain_record(self):
        made = qualification()
        self.assertEqual([field.name for field in dataclasses.fields(made)],
                         ["qualifier", "candidate", "reference", "scope", "component_results", "outcome",
                          "conditions", "reasons", "evaluated_at"])
        with self.assertRaises(dataclasses.FrozenInstanceError): made.outcome = O.NOT_QUALIFIED
        self.assertEqual(made.component_reasons, ())
        both = qualification(component_results=(blocked(IN, (R.VALUE_UNKNOWN, R.STALE)),
                                                blocked(OUT, (R.CURRENCY_MISMATCH, R.STALE))),
                             outcome=O.NON_COMPARABLE)
        self.assertEqual(both.component_reasons, (R.CURRENCY_MISMATCH, R.VALUE_UNKNOWN, R.STALE))
        self.assertNotIn("component_reasons", [field.name for field in dataclasses.fields(both)])

    def test_qualification_rules(self):
        region = (C.EXECUTION_MODE_DIFFERS, C.REGION_DIFFERS)
        with_region = (comparison(conditions=region), level())
        qualification(component_results=with_region, conditions=(C.REGION_DIFFERS,),
                      outcome=O.QUALIFIED_WITH_CONDITIONS)
        qualification(component_results=(comparison(), higher()), reasons=(SR.KNOWN_HIGHER_COMPONENT,),
                      outcome=O.NOT_QUALIFIED)
        qualification(component_results=(level(IN), level()), reasons=(SR.NO_LOWER_COMPONENT,),
                      outcome=O.NOT_QUALIFIED)
        qualification(reasons=(SR.UNSUPPORTED_SCENARIO,), outcome=O.INSUFFICIENT_EVIDENCE)
        discount = GroupRef(CANDIDATE.offer_id, 0, 1)
        roles = tuple(dataclasses.replace(item, left=ComponentRef(discount, item.left.dimension,
                                                                  CommercialRole.EFFECTIVE),
                                          right=ComponentRef(discount, item.left.dimension, LIST),
                                          conditions=(C.ROLE_DIFFERS,)) for item in (comparison(), level()))
        qualification(qualifier=Q.DISCOUNT_SAVINGS, reference=discount, component_results=roles)
        for bad in [dict(outcome=O.QUALIFIED_WITH_CONDITIONS), dict(outcome=O.NOT_QUALIFIED), dict(scope=()),
                    dict(scope=(IN, IN)), dict(scope=(IN, IN), component_results=(comparison(), comparison())),
                    dict(scope=(IN,)), dict(scope=(OUT, IN)),
                    dict(component_results=(comparison(),)), dict(component_results=(level(), comparison())),
                    dict(candidate=REFERENCE), dict(reference=CANDIDATE), dict(conditions=(C.REGION_DIFFERS,)),
                    dict(conditions=(C.EXECUTION_MODE_DIFFERS,)), dict(component_results=with_region),
                    dict(qualifier=Q.SERVICE_TIER_SAVINGS), dict(reasons=(SR.KNOWN_HIGHER_COMPONENT,)),
                    dict(reasons=(SR.NO_LOWER_COMPONENT,)),
                    dict(reasons=(SR.UNSUPPORTED_SCENARIO, SR.OTHER_CHARGES_UNRESOLVED)),
                    dict(reasons=(SR.UNSUPPORTED_SCENARIO,) * 2), dict(reasons=(SR.UNSUPPORTED_SCENARIO,)),
                    dict(component_results=(comparison(), higher())),
                    dict(component_results=(comparison(), higher()), outcome=O.NOT_QUALIFIED),
                    dict(component_results=(level(IN), level()), outcome=O.NOT_QUALIFIED),
                    dict(component_results=(level(IN), level()), reasons=(SR.NO_LOWER_COMPONENT,)),
                    dict(component_results=(level(IN), blocked(OUT)), reasons=(SR.NO_LOWER_COMPONENT,),
                         outcome=O.INSUFFICIENT_EVIDENCE),
                    dict(component_results=(comparison(), dataclasses.replace(
                        level(), evaluated_at=datetime(2026, 11, 2, tzinfo=timezone.utc)))),
                    dict(evaluated_at=datetime(2026, 11, 1))]:
            with self.subTest(bad=repr(bad)[:70]), self.assertRaises(ValueError): qualification(**bad)
        for bad in [dict(qualifier="BATCH_SAVINGS"), dict(candidate="x"), dict(reference=None), dict(scope=[IN, OUT]),
                    dict(scope=("input", "output")), dict(component_results=[comparison(), level()]),
                    dict(component_results=("x", "y")), dict(outcome="QUALIFIED"), dict(conditions=[]),
                    dict(conditions=("REGION_DIFFERS",)), dict(reasons=[]), dict(reasons=(R.STALE,)),
                    dict(evaluated_at="now")]:
            with self.subTest(bad=repr(bad)[:70]), self.assertRaises(TypeError): qualification(**bad)

    def test_golden_tagged_text(self):
        made = qualification(component_results=(comparison(), blocked(OUT)), outcome=O.INSUFFICIENT_EVIDENCE,
                             reasons=(SR.OFFER_WIDE_CHARGE_UNRESOLVED,))
        text = encode_tagged(tag(made))
        self.assertTrue(text.startswith('["r","SavingsQualification",[["qualifier",["e","BATCH_SAVINGS"]],'
                                        '["candidate",["r","GroupRef",[["offer_id",["s","mpwo1:'), text[:120])
        self.assertTrue(text.endswith('["outcome",["e","INSUFFICIENT_EVIDENCE"]],["conditions",["a",[]]],'
                                      '["reasons",["a",[["e","OFFER_WIDE_CHARGE_UNRESOLVED"]]]],'
                                      '["evaluated_at",["t","2026-11-01T12:00:00.000000Z"]]]]'), text[-200:])
        self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(), QUALIFICATION_SHA256)


COMPARISON_TEXT = (
    '["r","ComponentComparison",[["left",["r","ComponentRef",[["group",["r","GroupRef",[["offer_id",'
    '["s","mpwo1:' + "a" * 64 + '"]],'
    '["occurrence_index",["d","0"]],["group_index",["d","1e0"]]]]],'
    '["dimension",["r","Dimension",[["kind",["e","INPUT_TOKENS"]],["other",["n"]]]]],'
    '["role",["e","LIST"]]]]],'
    '["right",["r","ComponentRef",[["group",["r","GroupRef",[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],'
    '["occurrence_index",["d","0"]],["group_index",["d","0"]]]]],'
    '["dimension",["r","Dimension",[["kind",["e","INPUT_TOKENS"]],["other",["n"]]]]],'
    '["role",["e","LIST"]]]]],["status",["e","CONDITIONALLY_COMPARABLE"]],["reasons",["a",[]]],'
    '["conditions",["a",[["e","EXECUTION_MODE_DIFFERS"]]]],'
    '["assumptions",["a",[["s","other_charges_unresolved"]]]],["direction",["e","LOWER"]],'
    '["delta",["d","1e0"]],["percentage",["d","5e1"]],["percentage_status",["e","EXACT"]],'
    '["evaluated_at",["t","2026-11-01T12:00:00.000000Z"]]]]')
QUALIFICATION_SHA256 = "4dc98ef1f5ff2d5c1e1dbdc55ffdc964a1ab56932160f71942947eaf6a4912ea"


if __name__ == "__main__":
    unittest.main()
