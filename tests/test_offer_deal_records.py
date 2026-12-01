"""Gate 1b U6d: the deal-candidate records (Revision 2 §E.7; AM-16)."""

import dataclasses
import unittest

from model_price_watcher.offers.canonical import encode_tagged, tag
from model_price_watcher.offers.model import (
    DEAL_OUTCOMES, DealCandidate, DealFree, DealSaving, FreeDealReason, GroupRef, SavingsOutcome, SavingsQualifier,
    deal_saving_sort_key,
)

OFFER = "mpwo1:" + "a" * 64
OTHER = "mpwo1:" + "b" * 64
Q, O = SavingsQualifier, SavingsOutcome
VERIFIED, QUALIFIED = FreeDealReason.FREE_VERIFIED, FreeDealReason.FREE_QUALIFIED
GOLDEN = ('["r","DealCandidate",[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],["occurrence_index",["d","2e0"]],'
          '["savings",["a",[["r","DealSaving",[["qualifier",["e","BATCH_SAVINGS"]],["candidate",["r","GroupRef",'
          '[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],["occurrence_index",["d","2e0"]],["group_index",'
          '["d","1e0"]]]]],'
          '["reference",["r","GroupRef",[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],["occurrence_index",["d","2e0"]],'
          '["group_index",["d","0"]]]]],["outcome",["e","QUALIFIED"]]]]]]],["free",["a",[["r","DealFree",'
          '[["group_index",["d","0"]],["reason",["e","FREE_VERIFIED"]]]]]]],["observed_decreases",["a",[["d","0"],'
          '["d","2e0"]]]]]]')


def saving(qualifier=Q.BATCH_SAVINGS, group=1, reference=None, outcome=O.QUALIFIED, occurrence=2, offer=OFFER):
    return DealSaving(qualifier, GroupRef(offer, occurrence, group), reference or GroupRef(OFFER, 2, 0), outcome)


def candidate(savings=(), free=(), observed_decreases=(), **changes):
    fields = dict(offer_id=OFFER, occurrence_index=2, savings=tuple(savings), free=tuple(free),
                  observed_decreases=tuple(observed_decreases))
    fields.update(changes)
    return DealCandidate(**fields)


class VocabularyTests(unittest.TestCase):
    def test_field_order_is_part_of_the_contract(self):
        names = lambda kind: [field.name for field in dataclasses.fields(kind)]
        self.assertEqual(names(DealSaving), ["qualifier", "candidate", "reference", "outcome"])
        self.assertEqual(names(DealFree), ["group_index", "reason"])
        self.assertEqual(names(DealCandidate), ["offer_id", "occurrence_index", "savings", "free",
                                                "observed_decreases"])
        self.assertEqual(DEAL_OUTCOMES, frozenset({O.QUALIFIED, O.QUALIFIED_WITH_CONDITIONS}))

    def test_golden_tagged_text(self):
        made = candidate([saving()], [DealFree(0, VERIFIED)], [0, 2])
        self.assertEqual(encode_tagged(tag(made)), GOLDEN)

    def test_no_record_holds_a_percentage_or_a_classification(self):
        for kind in (DealSaving, DealFree, DealCandidate):
            for field in dataclasses.fields(kind):
                self.assertNotIn("percent", field.name)
                self.assertNotIn("classif", field.name)


class DealSavingTests(unittest.TestCase):
    def test_only_the_two_qualifying_outcomes(self):
        for outcome in SavingsOutcome:
            if outcome in DEAL_OUTCOMES:
                self.assertIs(saving(outcome=outcome).outcome, outcome)
            else:
                with self.assertRaises(ValueError, msg=outcome):
                    saving(outcome=outcome)

    def test_types_are_checked(self):
        good = dict(qualifier=Q.BATCH_SAVINGS, candidate=GroupRef(OFFER, 2, 1), reference=GroupRef(OFFER, 2, 0),
                    outcome=O.QUALIFIED)
        for bad in (dict(qualifier="batch_savings"), dict(candidate=(OFFER, 2, 1)), dict(reference=None),
                    dict(outcome="qualified")):
            with self.assertRaises(TypeError, msg=bad):
                DealSaving(**{**good, **bad})

    def test_the_sort_key(self):
        self.assertEqual(deal_saving_sort_key(saving()), (2, 1, OFFER, 2, 0))
        other = saving(Q.DISCOUNT_SAVINGS, 0, GroupRef(OTHER, 5, 3))
        self.assertEqual(deal_saving_sort_key(other), (0, 0, OTHER, 5, 3))
        with self.assertRaises(TypeError):
            deal_saving_sort_key((2, 1))


class DealFreeTests(unittest.TestCase):
    def test_a_free_reason(self):
        self.assertEqual((DealFree(0, QUALIFIED).group_index, DealFree(0, QUALIFIED).reason), (0, QUALIFIED))
        for bad in ((True, VERIFIED), ("0", VERIFIED), (0, "free_verified"), (0, None)):
            with self.assertRaises(TypeError, msg=bad):
                DealFree(*bad)
        with self.assertRaises(ValueError):
            DealFree(-1, VERIFIED)


class DealCandidateTests(unittest.TestCase):
    def test_each_reason_alone_is_enough(self):
        self.assertEqual(candidate([saving()]).savings, (saving(),))
        self.assertEqual(candidate(free=[DealFree(0, VERIFIED)]).free, (DealFree(0, VERIFIED),))
        self.assertEqual(candidate(observed_decreases=[1]).observed_decreases, (1,))
        with self.assertRaises(ValueError):
            candidate()

    def test_savings_belong_to_the_occurrence_and_are_ordered(self):
        first = saving(Q.DISCOUNT_SAVINGS, 1, GroupRef(OFFER, 2, 1))
        second = saving(Q.BATCH_SAVINGS, 0, GroupRef(OFFER, 2, 1))
        third = saving(Q.BATCH_SAVINGS, 1)
        fourth = saving(Q.BATCH_SAVINGS, 1, GroupRef(OFFER, 2, 2))
        fifth = saving(Q.BATCH_SAVINGS, 1, GroupRef(OTHER, 0, 0))
        self.assertEqual(len(candidate([first, second, third, fourth, fifth]).savings), 5)
        for bad in ([second, first], [third, second], [fourth, third], [fifth, fourth], [third, third]):
            with self.assertRaises(ValueError, msg=bad):
                candidate(bad)
        for bad in (saving(occurrence=1), saving(offer=OTHER)):
            with self.assertRaises(ValueError):
                candidate([bad])

    def test_free_reasons_are_ordered_by_group(self):
        self.assertEqual(len(candidate(free=[DealFree(0, VERIFIED), DealFree(1, QUALIFIED)]).free), 2)
        for bad in ([DealFree(1, VERIFIED), DealFree(0, VERIFIED)], [DealFree(0, VERIFIED), DealFree(0, QUALIFIED)]):
            with self.assertRaises(ValueError, msg=bad):
                candidate(free=bad)

    def test_observed_decreases_are_group_indexes_in_order(self):
        self.assertEqual(candidate(observed_decreases=[0, 1, 4]).observed_decreases, (0, 1, 4))
        for bad in ([1, 0], [0, 0], [-1], [-1, 0]):
            with self.assertRaises(ValueError, msg=bad):
                candidate(observed_decreases=bad)

    def test_values_are_checked(self):
        good = dict(offer_id=OFFER, occurrence_index=2, savings=(saving(),), free=(DealFree(0, VERIFIED),),
                    observed_decreases=(0,))
        self.assertEqual(DealCandidate(**good).occurrence_index, 2)
        with self.assertRaises(ValueError):
            DealCandidate(**{**good, "occurrence_index": -1, "savings": ()})
        for bad in (dict(offer_id=1), dict(occurrence_index="2"), dict(occurrence_index=True), dict(savings=[saving()]),
                    dict(savings=("s",)), dict(free=[DealFree(0, VERIFIED)]), dict(free=(0,)),
                    dict(observed_decreases=[0]), dict(observed_decreases=(True,)), dict(observed_decreases=("0",)),
                    dict(observed_decreases=True), dict(observed_decreases=None)):
            with self.assertRaises(TypeError, msg=bad):
                DealCandidate(**{**good, **bad})


if __name__ == "__main__":
    unittest.main()
