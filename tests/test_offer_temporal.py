"""Gate 1b U2: applicability and freshness primitives (F.1–F.4, AM-15; TP-1 to TP-11)."""

import unittest
from datetime import datetime, timedelta, timezone

from model_price_watcher.offers.model import ApplicabilityState, TimeRestriction
from model_price_watcher.offers.temporal import evaluate_restriction, is_applicable, require_now
from model_price_watcher.offers.values import (
    known, malformed, missing, not_applicable, not_published, not_represented, null,
    unavailable, uninterpreted, unknown, unsupported,
)

US = timedelta(microseconds=1)
START = datetime(2026, 12, 1, tzinfo=timezone.utc)
END = datetime(2026, 12, 8, tzinfo=timezone.utc)
A = ApplicabilityState


def bounded(start, end):
    return TimeRestriction.bounded(start, end, missing())


class RestrictionTests(unittest.TestCase):
    def test_tp1_no_restriction_vs_unresolved_boundaries(self):
        self.assertIs(evaluate_restriction(TimeRestriction.none(), START), A.NO_DECLARED_RESTRICTION)
        for broken in (malformed("soon"), null(), unknown("upstream_unknown"), unsupported("{}"),
                       uninterpreted("$.until"), not_represented(), not_published(),
                       unavailable(), not_applicable()):
            for restriction in (bounded(known(START), broken), bounded(broken, known(END)),
                                bounded(missing(), broken), bounded(broken, missing())):
                with self.subTest(broken=broken.state.name):
                    self.assertIs(evaluate_restriction(restriction, START), A.RESTRICTION_UNRESOLVED)

    def test_tp2_both_bounds(self):
        r = bounded(known(START), known(END))
        for now, expected in [(START - US, A.NOT_YET_APPLICABLE), (START, A.APPLICABLE),
                              (END - US, A.APPLICABLE), (END, A.EXPIRED)]:
            self.assertIs(evaluate_restriction(r, now), expected)

    def test_end_only(self):
        r = bounded(missing(), known(END))
        self.assertIs(evaluate_restriction(r, END - US), A.APPLICABLE)
        self.assertIs(evaluate_restriction(r, END), A.EXPIRED)

    def test_tp8_start_only(self):
        r = bounded(known(START), missing())
        self.assertIs(evaluate_restriction(r, START - US), A.NOT_YET_APPLICABLE)
        self.assertIs(evaluate_restriction(r, START), A.APPLICABLE)
        self.assertIs(evaluate_restriction(r, START + timedelta(days=3650)), A.APPLICABLE)

    def test_both_missing_and_inverted_and_equal(self):
        self.assertIs(evaluate_restriction(bounded(missing(), missing()), START), A.NO_DECLARED_RESTRICTION)
        self.assertIs(evaluate_restriction(bounded(known(END), known(START)), START), A.RESTRICTION_UNRESOLVED)
        self.assertIs(evaluate_restriction(bounded(known(START), known(START)), START), A.RESTRICTION_UNRESOLVED)

    def test_recurring_and_unresolved_kinds(self):
        self.assertIs(evaluate_restriction(TimeRestriction.recurring("$.window"), START), A.SCHEDULE_UNEVALUATED)
        self.assertIs(evaluate_restriction(TimeRestriction.unresolved("$.until", "available_until_uninterpreted"), START),
                      A.RESTRICTION_UNRESOLVED)

    def test_raw_text_is_ignored(self):
        with_text = TimeRestriction.bounded(known(START), known(END), known("first week of December"))
        self.assertIs(evaluate_restriction(with_text, START), A.APPLICABLE)

    def test_now_in_other_timezone_is_same_instant(self):
        r = bounded(known(START), known(END))
        local = (START - US).astimezone(timezone(timedelta(hours=-8)))
        self.assertIs(evaluate_restriction(r, local), A.NOT_YET_APPLICABLE)

    def test_known_boundary_must_be_datetime(self):
        with self.assertRaises(TypeError):
            evaluate_restriction(bounded(known("2026-12-01"), missing()), START)

    def test_is_applicable(self):
        self.assertEqual({s for s in A if is_applicable(s)}, {A.APPLICABLE, A.NO_DECLARED_RESTRICTION})


class RequireNowTests(unittest.TestCase):
    def test_tp7(self):
        with self.assertRaises(ValueError): require_now(datetime(2026, 12, 1))
        with self.assertRaises(ValueError): require_now(START - US, not_before=START)
        self.assertEqual(require_now(START, not_before=START), START)
        with self.assertRaises(ValueError): evaluate_restriction(TimeRestriction.none(), datetime(2026, 12, 1))


if __name__ == "__main__":
    unittest.main()
