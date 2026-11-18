"""Gate 1b U2: applicability and freshness primitives (F.1–F.4, AM-15; TP-1 to TP-11)."""

import inspect
import unittest
from datetime import datetime, timedelta, timezone

from model_price_watcher.offers.model import (
    ApplicabilityState, CapSource, FreshnessBasisKind, FreshnessCategory, FreshnessState, TimeRestriction,
)
from model_price_watcher.offers.temporal import (
    assess_freshness, evaluate_restriction, is_applicable, require_now,
)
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


OBS = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
C, K, S, F = FreshnessCategory, FreshnessBasisKind, CapSource, FreshnessState


class FreshnessTests(unittest.TestCase):
    def test_tp3_feed_deadline(self):
        deadline = OBS + timedelta(hours=24)
        fresh = assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), deadline - US)
        self.assertEqual((fresh.state, fresh.deadline, fresh.cap_source), (F.FRESH, deadline, S.LIMIT))
        self.assertIs(assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), deadline).state, F.STALE)

    def test_tp5_feed_is_never_capped(self):
        early = known(OBS + timedelta(hours=1))
        a = assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), OBS + timedelta(hours=2),
                             published_expiry=early, published_change_date=early)
        self.assertEqual((a.state, a.deadline, a.cap_source), (F.FRESH, OBS + timedelta(hours=24), S.LIMIT))

    def test_tp5_curated_caps(self):
        expiry, change = known(OBS + timedelta(hours=6)), known(OBS + timedelta(hours=3))
        tb = assess_freshness(C.CURATED_TIME_BOUND, K.VERIFIED, known(OBS), OBS,
                              published_expiry=expiry, published_change_date=change)
        self.assertEqual((tb.deadline, tb.cap_source), (OBS + timedelta(hours=6), S.PUBLISHED_EXPIRY))
        for category in (C.CURATED_STABLE, C.FREE_TIER_LIMITS):
            a = assess_freshness(category, K.VERIFIED, known(OBS), OBS,
                                 published_expiry=expiry, published_change_date=change)
            self.assertEqual((a.deadline, a.cap_source), (OBS + timedelta(hours=3), S.PUBLISHED_CHANGE_DATE))
            plain = assess_freshness(category, K.VERIFIED, known(OBS), OBS)
            self.assertEqual((plain.deadline, plain.cap_source), (OBS + timedelta(days=7), S.LIMIT))

    def test_cap_tie_prefers_limit_then_expiry(self):
        same = known(OBS + timedelta(days=7))
        a = assess_freshness(C.CURATED_STABLE, K.VERIFIED, known(OBS), OBS,
                             published_expiry=same, published_change_date=same)
        self.assertIs(a.cap_source, S.LIMIT)
        both = known(OBS + timedelta(days=1))
        b = assess_freshness(C.CURATED_STABLE, K.VERIFIED, known(OBS), OBS,
                             published_expiry=both, published_change_date=both)
        self.assertIs(b.cap_source, S.PUBLISHED_EXPIRY)

    def test_tp6_deadline_does_not_move_with_now(self):
        first = assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), OBS + timedelta(hours=1))
        later = assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), OBS + timedelta(hours=30))
        self.assertEqual(first.deadline, later.deadline)
        self.assertEqual((first.state, later.state), (F.FRESH, F.STALE))

    def test_unverifiable_basis(self):
        for basis in (missing(), null(), unknown("no_observation_time"), malformed("x")):
            a = assess_freshness(C.LIVE_FEED, K.OBSERVED, basis, OBS)
            self.assertEqual((a.state, a.deadline, a.cap_source), (F.UNVERIFIABLE, None, None))

    def test_unreadable_cap_is_unverifiable_only_where_used(self):
        bad = malformed("someday")
        self.assertIs(assess_freshness(C.CURATED_TIME_BOUND, K.VERIFIED, known(OBS), OBS,
                                       published_expiry=bad).state, F.UNVERIFIABLE)
        self.assertIs(assess_freshness(C.CURATED_TIME_BOUND, K.VERIFIED, known(OBS), OBS,
                                       published_change_date=bad).state, F.FRESH)
        self.assertIs(assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), OBS,
                                       published_expiry=bad).state, F.FRESH)
        self.assertIs(assess_freshness(C.CURATED_STABLE, K.VERIFIED, known(OBS), OBS,
                                       published_expiry=missing()).state, F.FRESH)

    def test_cap_before_basis_is_stale_not_error(self):
        a = assess_freshness(C.CURATED_STABLE, K.VERIFIED, known(OBS), OBS,
                             published_expiry=known(OBS - timedelta(days=1)))
        self.assertEqual((a.state, a.cap_source), (F.STALE, S.PUBLISHED_EXPIRY))

    def test_overflowing_basis_is_unverifiable(self):
        late = known(datetime(9999, 12, 31, 12, 0, tzinfo=timezone.utc))
        self.assertIs(assess_freshness(C.LIVE_FEED, K.OBSERVED, late, OBS).state, F.UNVERIFIABLE)

    def test_basis_kind_rules(self):
        for category, kind in [(C.LIVE_FEED, K.VERIFIED), (C.CURATED_TIME_BOUND, K.OBSERVED),
                               (C.CURATED_STABLE, K.OBSERVED)]:
            with self.assertRaises(ValueError):
                assess_freshness(category, kind, known(OBS), OBS)
        for kind in K:
            assess_freshness(C.FREE_TIER_LIMITS, kind, known(OBS), OBS)

    def test_naive_now_rejected(self):
        with self.assertRaises(ValueError):
            assess_freshness(C.LIVE_FEED, K.OBSERVED, known(OBS), datetime(2026, 11, 17))

    def test_freshness_ignores_applicability_inputs(self):          # F.1 independence
        self.assertEqual([p.name for p in inspect.signature(assess_freshness).parameters.values()],
                         ["category", "basis_kind", "basis_time", "now", "published_expiry", "published_change_date"])


if __name__ == "__main__":
    unittest.main()
