"""Gate 1b U6d: observed price changes and deal candidates (Revision 2 §C.12, §E.7, §E.8; AM-16; OI-2, FD-17)."""

import ast
import inspect
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from model_price_watcher.offers import changes, changes_ci_v1
from model_price_watcher.offers.changes import context_text, deal_candidate, observed_changes
from model_price_watcher.offers.compare import GroupSubject, qualify_savings, uniform_rules
from model_price_watcher.offers.free import FreeRules, assess_free
from model_price_watcher.offers.identity import build_offer_state, offer_id, uninterpreted_field
from model_price_watcher.offers.interpret import evaluate_offer
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingScope, BillingUnit, ChangeAggregate, ChangeDirection, CloseReason,
    CommercialRole, ComparisonCondition, Condition, DealCandidate, DealFree, DealSaving, Dimension, DimensionChange,
    DimensionKind, Eligibility, FreeAssurance, FreeDealReason, LegacyClearReason, LegacyEvent, ModelRef,
    ObservedPriceChange, Offer, OfferKey, PercentageStatus, Presence, PriceComponent, PriceGroup, ProgramReference,
    ProgramReferenceKind, SavingsOutcome, SavingsQualifier, StateOccurrence, TimeRestriction, UsageLimit,
    aggregate_direction,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, malformed,
    missing, not_represented, null,
)

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
LIST, EFFECTIVE, CLAIM = CommercialRole.LIST, CommercialRole.EFFECTIVE, CommercialRole.REFERENCE_CLAIM
IN = Dimension(DimensionKind.INPUT_TOKENS, None)
OUT = Dimension(DimensionKind.OUTPUT_TOKENS, None)
REQUEST = Dimension(DimensionKind.REQUEST, None)
PER_MILLION = known(BillingUnit("token", 1000000))
PER_THOUSAND = known(BillingUnit("token", 1000))
USD = known("USD")
POLICY = PolicyRef("mpw-test-changes", 1)
KEY = OfferKey(IDENTITY_SCHEME, "s", "s.api", "m", None)
OFFER_ID = offer_id(KEY)
OTHER_KEY = OfferKey(IDENTITY_SCHEME, "s", "s.api", "other", None)
D, A, P = ChangeDirection, ChangeAggregate, PercentageStatus
CHANGED, ABSENT, RESET, UNREADABLE, OPEN = (CloseReason.CONTENT_CHANGED, CloseReason.ABSENT,
                                            CloseReason.TIME_ORDER_RESET, CloseReason.UNINTERPRETABLE,
                                            CloseReason.OPEN)
FREE_RULES = FreeRules((IN, OUT), BillingScope("test_complete_scope", "$.pricing", True), (), (), ())
SAVINGS_RULES = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS),
                              ("execution_mode", "service_tier"), ())


def ref(snapshot_id=1, observed_at=T0, catalog="m"):
    return EvidenceRef(EvidenceKind.FEED_OBSERVATION, snapshot_id, catalog, "test", "https://example.test/c", None,
                       "$", observed_at)


def provenance(snapshot_id=1):
    return ProvenanceRecord((ref(snapshot_id),), Origin(OriginKind.SOURCE_DECLARED, None), POLICY, None, "t.rule", ())


def comp(dimension, amount, role=LIST, *, currency=USD, unit=PER_MILLION, seen=1):
    """A component; ``amount`` is a Value, or text for a KNOWN Decimal."""
    value = known(Decimal(amount)) if type(amount) is str else amount
    return PriceComponent(dimension, role, value, currency, unit, provenance(seen))


def applies(mode=None, tier=None, time=None, region=None):
    values = [not_represented() if item is None else known(item) for item in (mode, tier, region)]
    return Applicability(values[0], values[1], not_represented(), not_represented(), values[2],
                         not_represented(), time or TimeRestriction.none())


def group(input_amount="2", output_amount="6", *extra, mode=None, tier=None, time=None, region=None):
    """A price group with input and output list rates; ``None`` leaves a rate out."""
    components = [comp(IN, input_amount)] if input_amount is not None else []
    if output_amount is not None:
        components.append(comp(OUT, output_amount))
    return PriceGroup(applies(mode, tier, time, region), tuple(components) + extra)


def state(*groups, key=KEY, **content):
    return build_offer_state(offer_id(key), price_groups=groups or (group(),), **content)


def history(*states, reasons=None, key=KEY, times=None, presence=Presence.PRESENT, seen=1):
    """An offer whose occurrences hold ``states`` in order, an hour apart. Each occurrence is seen in
    ``seen`` snapshots, a minute apart, numbered 10, 11… for the first occurrence, 20, 21… for the
    second, and so on. ``reasons`` close every occurrence but the last (default CONTENT_CHANGED)."""
    identity = offer_id(key)
    reasons = list(reasons or [CHANGED] * (len(states) - 1))
    reasons.append(OPEN if presence is Presence.PRESENT else ABSENT)
    times = times or [T0 + index * HOUR for index in range(len(states))]
    occurrences, episode = [], 0
    for index, item in enumerate(states):
        evidence = tuple(ref(10 * (index + 1) + number, times[index] + number * MINUTE,
                             key.exact_provider_catalog_id) for number in range(seen))
        occurrences.append(StateOccurrence(identity, index, item, item.content_digest, evidence[0].snapshot_id,
                                           evidence[0].observed_at, evidence[-1].snapshot_id,
                                           evidence[-1].observed_at, episode, reasons[index], evidence))
        if reasons[index] in (ABSENT, UNREADABLE):
            episode += 1
    model = ModelRef(key.seller_id, key.commercial_channel_id, key.exact_provider_catalog_id, missing())
    return Offer(key, identity, model, tuple(occurrences), presence)


def modes(made):
    """The execution mode of each price group of a state, in stored order; None where it is not represented."""
    return [item.applicability.execution_mode.value for item in made.price_groups]


def only(made):
    (found,) = observed_changes(made)
    return found


def facts(change):
    return [(item.dimension, item.previous, item.current, item.direction, item.percentage, item.percentage_status)
            for item in change.dimension_changes]


def limit(seen=1):
    return UsageLimit("requests", known(Decimal("1000")), known("day"), provenance(seen))


def program(seen=1):
    return ProgramReference("spring", ProgramReferenceKind.PROMOTION, True, provenance(seen))


def field(name="$.pricing.image", retained="0"):
    return uninterpreted_field(name, retained, FieldClass.TERMS_POSSIBLE)


class ContextTextTests(unittest.TestCase):
    def test_provenance_never_enters(self):
        first = state(group("2", "6", comp(REQUEST, "1", seen=1)), usage_limits=(limit(1),),
                      program_references=(program(1),))
        second = state(group("2", "6", comp(REQUEST, "1", seen=9)), usage_limits=(limit(9),),
                       program_references=(program(9),))
        self.assertNotEqual(first.usage_limits, second.usage_limits)
        self.assertNotEqual(first.program_references, second.program_references)
        self.assertEqual(context_text(first), context_text(second))

    def test_rate_amounts_are_left_out_and_nothing_else(self):
        base = state(group("2", "6"))
        self.assertEqual(context_text(base), context_text(state(group("1", "7"))))
        self.assertEqual(context_text(base), context_text(state(group(missing(), "0"))))
        different = [
            state(group("2", None)),
            state(group("2", "6", comp(REQUEST, "1"))),
            state(PriceGroup(applies(), (comp(IN, "2", currency=known("EUR")), comp(OUT, "6")))),
            state(PriceGroup(applies(), (comp(IN, "2", unit=PER_THOUSAND), comp(OUT, "6")))),
            state(PriceGroup(applies(), (comp(IN, "2", EFFECTIVE), comp(OUT, "6")))),
            state(group("2", "6", mode="batch")),
            state(group("2", "6", time=TimeRestriction.bounded(missing(), known(T0 + 24 * HOUR), missing()))),
            state(group("2", "6"), conditions=(Condition("tier", known("a")),)),
            state(group("2", "6"), eligibility=(Eligibility(known("students"), ()),)),
            state(group("2", "6"), usage_limits=(limit(),)),
            state(group("2", "6"), program_references=(program(),)),
            state(group("2", "6"), uninterpreted=(field(),)),
            state(group("2", "6"), uninterpreted=(field(retained="1"),)),
        ]
        texts = [context_text(item) for item in different]
        self.assertNotIn(context_text(base), texts)
        self.assertEqual(len(set(texts)), len(texts))

    def test_an_amount_that_is_not_a_rate_stays_in(self):
        claim = lambda amount: state(group("2", "6", comp(IN, amount, CLAIM)))
        self.assertNotEqual(context_text(claim("9")), context_text(claim("8")))
        shadowed = lambda amount: state(group(amount, "6", comp(IN, "1", EFFECTIVE)))
        self.assertNotEqual(context_text(shadowed("2")), context_text(shadowed("3")))
        effective = lambda amount: state(group("2", "6", comp(IN, amount, EFFECTIVE)))
        self.assertEqual(context_text(effective("1")), context_text(effective("0.5")))

    def test_the_argument_is_a_state(self):
        for bad in (None, "state", history(state())):
            with self.assertRaises(TypeError):
                context_text(bad)


class ObservedChangeTests(unittest.TestCase):
    def test_oi2_a_decrease_joins_two_occurrences_of_one_offer(self):
        made = history(state(group("2", "6")), state(group("1", "6")))
        change = only(made)
        self.assertEqual(change, ObservedPriceChange(
            OFFER_ID, 0, 1, 10, 20, T0 + HOUR,
            (DimensionChange(IN, Decimal("2"), Decimal("1"), D.DECREASE, Decimal("50"), P.EXACT),
             DimensionChange(OUT, Decimal("6"), Decimal("6"), D.UNCHANGED, Decimal("0"), P.EXACT)),
            A.DECREASE, False, None, 0, 0))
        self.assertEqual(change.label, "observed price change")
        self.assertEqual({item.offer_id for item in made.occurrences}, {OFFER_ID})

    def test_a_change_joins_the_last_snapshot_of_one_occurrence_to_the_first_of_the_next(self):
        change = only(history(state(group("2", "6")), state(group("1", "6")), seen=3))
        self.assertEqual((change.from_snapshot_id, change.to_snapshot_id, change.observed_at), (12, 20, T0 + HOUR))
        late = [T0, T0 + 2 * MINUTE]
        self.assertEqual(observed_changes(history(state(group("2", "6")), state(group("1", "6")), seen=3, times=late)),
                         ())

    def test_directions_and_percentages_come_from_the_accepted_comparison(self):
        change = only(history(state(group("3", "0")), state(group("2", "1"))))
        self.assertEqual(facts(change), [
            (IN, Decimal("3"), Decimal("2"), D.DECREASE, Decimal("33.33333333333333333333333333333333"), P.ROUNDED),
            (OUT, Decimal("0"), Decimal("1"), D.INCREASE, None, P.ZERO_BASE)])
        self.assertIs(change.aggregate, A.MIXED)
        to_zero = only(history(state(group("2", "6")), state(group("0", "6"))))
        self.assertEqual(facts(to_zero)[0], (IN, Decimal("2"), Decimal("0"), D.DECREASE, Decimal("100"), P.EXACT))
        self.assertIs(only(history(state(group("2", "6")), state(group("2", "7")))).aggregate, A.INCREASE)

    def test_every_aggregate_is_reached(self):
        amounts = (missing(), "0", "1", "2")
        seen = set()
        for first_in in amounts:
            for first_out in amounts:
                for second_in in amounts:
                    for second_out in amounts:
                        before, after = state(group(first_in, first_out)), state(group(second_in, second_out))
                        if before.content_digest == after.content_digest:
                            continue
                        change = only(history(before, after))
                        expected = []
                        for old, new in ((first_in, second_in), (first_out, second_out)):
                            if type(old) is not str or type(new) is not str:
                                expected.append(D.UNKNOWN)
                            else:
                                expected.append(D.UNCHANGED if old == new else D.DECREASE if new < old
                                                else D.INCREASE)
                        self.assertEqual([item.direction for item in change.dimension_changes], expected)
                        self.assertIs(change.aggregate, aggregate_direction(tuple(expected)))
                        self.assertIs(change.context_changed, False)
                        seen.add(change.aggregate)
        self.assertEqual(seen, set(ChangeAggregate) - {A.UNCHANGED})

    def test_a_content_change_without_a_rate_change_is_no_price_change(self):
        for after in (state(group("2", "6"), uninterpreted=(field(),)),
                      state(group("2", "6", mode="batch")),
                      state(group("2", "6", comp(IN, "9", CLAIM))),
                      state(group("2", "6"), conditions=(Condition("tier", known("a")),))):
            self.assertEqual(observed_changes(history(state(group("2", "6")), after)), ())
        claims = history(state(group("2", "6", comp(REQUEST, "9", CLAIM))),
                         state(group("2", "6", comp(REQUEST, "8", CLAIM))))
        self.assertEqual(observed_changes(claims), ())

    def test_a_rate_change_beside_another_change_has_a_changed_context(self):
        for after in (state(group("1", "6"), uninterpreted=(field(),)),
                      state(group("1", "6", mode="batch")),
                      state(group("1", "6", comp(IN, "9", CLAIM))),
                      state(group("1", "6"), usage_limits=(limit(),))):
            change = only(history(state(group("2", "6")), after))
            self.assertEqual((change.aggregate, change.context_changed), (A.DECREASE, True))
        same = only(history(state(group("2", "6"), usage_limits=(limit(1),), program_references=(program(1),)),
                            state(group("1", "6"), usage_limits=(limit(2),), program_references=(program(2),))))
        self.assertEqual((same.aggregate, same.context_changed), (A.DECREASE, False))

    def test_an_amount_that_is_not_known_gives_an_unknown_direction(self):
        lost = only(history(state(group("2", "6")), state(group(malformed("x"), "5"))))
        self.assertEqual(facts(lost), [(IN, Decimal("2"), None, D.UNKNOWN, None, P.UNKNOWN_PRICE),
                                       (OUT, Decimal("6"), Decimal("5"), D.DECREASE,
                                        Decimal("16.66666666666666666666666666666667"), P.ROUNDED)])
        self.assertEqual((lost.aggregate, lost.context_changed), (A.PARTIAL, False))
        states = only(history(state(group(missing(), None)), state(group(null(), None))))
        self.assertEqual(facts(states), [(IN, None, None, D.UNKNOWN, None, P.UNKNOWN_PRICE)])
        self.assertIs(states.aggregate, A.NONCOMPARABLE)

    def test_a_rate_that_appears_or_disappears_is_unknown(self):
        gone = only(history(state(group("2", "6")), state(group("2", None))))
        self.assertEqual(facts(gone), [(IN, Decimal("2"), Decimal("2"), D.UNCHANGED, Decimal("0"), P.EXACT),
                                       (OUT, Decimal("6"), None, D.UNKNOWN, None, P.UNKNOWN_PRICE)])
        self.assertEqual((gone.aggregate, gone.context_changed), (A.PARTIAL, True))
        new = only(history(state(group("2", None)), state(group("1", None, comp(REQUEST, "0")))))
        self.assertEqual([item.dimension for item in new.dimension_changes], [IN, REQUEST])
        self.assertEqual([item.direction for item in new.dimension_changes], [D.DECREASE, D.UNKNOWN])
        self.assertEqual(facts(new)[1], (REQUEST, None, Decimal("0"), D.UNKNOWN, None, P.UNKNOWN_PRICE))

    def test_dimensions_are_the_rates_of_either_state_in_dimension_order(self):
        named = lambda name: Dimension(DimensionKind.OTHER, name)
        before = state(group("2", "6", comp(named("b"), "1"), comp(REQUEST, "1"), comp(named("a"), "1")))
        after = state(group("1", "6", comp(named("b"), "1"), comp(REQUEST, "1"), comp(named("a"), "1")))
        self.assertEqual([item.dimension for item in only(history(before, after)).dimension_changes],
                         [IN, OUT, REQUEST, named("a"), named("b")])
        claimed = only(history(state(group("2", "6", comp(REQUEST, "9", CLAIM))),
                               state(group("1", "6", comp(REQUEST, "9", CLAIM)))))
        self.assertEqual([item.dimension for item in claimed.dimension_changes], [IN, OUT])
        self.assertEqual((claimed.aggregate, claimed.context_changed), (A.DECREASE, False))

    def test_amounts_in_different_billing_are_never_compared(self):
        def one(currency=USD, unit=PER_MILLION, amount="1"):
            return state(PriceGroup(applies(), (comp(IN, amount, currency=currency, unit=unit),)))

        for after in (one(known("EUR")), one(unit=PER_THOUSAND), one(missing()), one(unit=missing())):
            change = only(history(one(amount="2"), after))
            self.assertEqual(facts(change), [(IN, None, None, D.UNKNOWN, None, P.UNKNOWN_PRICE)])
            self.assertEqual((change.aggregate, change.context_changed), (A.NONCOMPARABLE, True))
        unknown = only(history(one(missing(), amount="2"), one(missing())))
        self.assertEqual(facts(unknown), [(IN, None, None, D.UNKNOWN, None, P.UNKNOWN_PRICE)])
        self.assertIs(unknown.context_changed, False)
        self.assertEqual(len(observed_changes(history(one(), one(known("EUR"))))), 1)

    def test_the_rate_is_the_effective_component_where_there_is_one(self):
        both = lambda listed, effective: state(group(listed, "6", comp(IN, effective, EFFECTIVE)))
        change = only(history(both("2", "1.5"), both("2", "1")))
        self.assertEqual(facts(change)[0][:4], (IN, Decimal("1.5"), Decimal("1"), D.DECREASE))
        self.assertIs(change.context_changed, False)
        self.assertEqual(observed_changes(history(both("2", "1"), both("3", "1"))), ())
        moved = only(history(both("2", "1.5"), both("3", "1")))
        self.assertEqual((moved.aggregate, moved.context_changed), (A.DECREASE, True))
        added = only(history(state(group("2", "6")), both("2", "1")))
        self.assertEqual(facts(added)[0][:4], (IN, Decimal("2"), Decimal("1"), D.DECREASE))
        self.assertIs(added.context_changed, True)

    def test_only_adjacent_occurrences_of_one_episode_in_time_order(self):
        high, low = state(group("2", "6")), state(group("1", "6"))
        for reason in (ABSENT, UNREADABLE, RESET):
            self.assertEqual(observed_changes(history(high, low, reasons=[reason])), (), reason)
        for times in ([T0, T0], [T0 + HOUR, T0]):
            self.assertEqual(observed_changes(history(high, low, times=times)), ())
        made = history(high, low, high, low, state(group("0.5", "6")), reasons=[CHANGED, ABSENT, RESET, CHANGED])
        self.assertEqual([(item.from_occurrence, item.to_occurrence, item.from_snapshot_id, item.to_snapshot_id,
                           item.observed_at, item.aggregate) for item in observed_changes(made)],
                         [(0, 1, 10, 20, T0 + HOUR, A.DECREASE), (3, 4, 40, 50, T0 + 4 * HOUR, A.DECREASE)])
        gone = history(high, low, presence=Presence.ABSENT_FROM_LATEST)
        self.assertEqual(len(observed_changes(gone)), 1)
        self.assertEqual(observed_changes(history(high)), ())

    def test_price_groups_are_paired_by_their_applicability(self):
        before = state(group("2", "6", mode="realtime"), group("1", "3", mode="batch"))
        self.assertEqual(modes(before), ["batch", "realtime"])
        batch_only = only(history(before, state(group("2", "6", mode="realtime"), group("0.5", "3", mode="batch"))))
        self.assertEqual((batch_only.from_group, batch_only.to_group, batch_only.aggregate,
                          batch_only.context_changed), (0, 0, A.DECREASE, False))
        self.assertEqual(facts(batch_only)[0][:4], (IN, Decimal("1"), Decimal("0.5"), D.DECREASE))
        both = observed_changes(history(before, state(group("3", "6", mode="realtime"),
                                                      group("0.5", "3", mode="batch"))))
        self.assertEqual([(item.from_group, item.to_group, item.aggregate, item.context_changed) for item in both],
                         [(0, 0, A.DECREASE, False), (1, 1, A.INCREASE, False)])
        self.assertEqual({(item.from_occurrence, item.to_occurrence, item.from_snapshot_id, item.to_snapshot_id,
                           item.observed_at) for item in both}, {(0, 1, 10, 20, T0 + HOUR)})
        same = state(group("2", "6", mode="realtime"), group("1", "3", mode="batch"), uninterpreted=(field(),))
        self.assertEqual(observed_changes(history(before, same)), ())

    def test_a_group_whose_index_moves_is_still_paired(self):
        before = state(group("2", "6", mode="realtime"), group("1", "3", mode="priority"))
        after = state(group("1", "6", mode="realtime"), group("1", "3", mode="priority"),
                      group("0.5", "3", mode="batch"))
        self.assertEqual((modes(before), modes(after)), (["priority", "realtime"], ["batch", "priority", "realtime"]))
        found = observed_changes(history(before, after))
        self.assertEqual([(item.from_group, item.to_group, item.aggregate, item.context_changed) for item in found],
                         [(1, 2, A.DECREASE, True), (None, 0, A.NONCOMPARABLE, True)])
        self.assertEqual(facts(found[1]), [(IN, None, Decimal("0.5"), D.UNKNOWN, None, P.UNKNOWN_PRICE),
                                           (OUT, None, Decimal("3"), D.UNKNOWN, None, P.UNKNOWN_PRICE)])

    def test_a_group_without_a_counterpart_is_reported_as_not_comparable(self):
        one, two = state(group("2", "6")), state(group("2", "6"), group("0.5", malformed("x"), mode="batch"))
        self.assertEqual(modes(two), ["batch", None])
        came = only(history(one, two))
        self.assertEqual((came.from_group, came.to_group, came.aggregate, came.context_changed),
                         (None, 0, A.NONCOMPARABLE, True))
        self.assertEqual(facts(came), [(IN, None, Decimal("0.5"), D.UNKNOWN, None, P.UNKNOWN_PRICE),
                                       (OUT, None, None, D.UNKNOWN, None, P.UNKNOWN_PRICE)])
        gone = only(history(two, one))
        self.assertEqual((gone.from_group, gone.to_group, gone.aggregate, gone.context_changed),
                         (0, None, A.NONCOMPARABLE, True))
        self.assertEqual(facts(gone), [(IN, Decimal("0.5"), None, D.UNKNOWN, None, P.UNKNOWN_PRICE),
                                       (OUT, None, None, D.UNKNOWN, None, P.UNKNOWN_PRICE)])
        terms = observed_changes(history(state(group("2", "6", mode="realtime"), group("1", "3", mode="batch")),
                                         state(group("2", "6", mode="realtime"), group("1", "3", mode="flex"))))
        self.assertEqual([(item.from_group, item.to_group, item.aggregate, item.context_changed) for item in terms],
                         [(0, None, A.NONCOMPARABLE, True), (None, 0, A.NONCOMPARABLE, True)])
        claims = PriceGroup(applies("batch"), (comp(IN, "9", CLAIM),))
        self.assertEqual(observed_changes(history(one, state(group("2", "6"), claims))), ())
        self.assertEqual(observed_changes(history(state(group("2", "6"), claims), one)), ())

    def test_one_group_on_each_side_is_a_pair_whatever_its_applicability(self):
        change = only(history(state(group("2", "6", mode="realtime")), state(group("1", "6", mode="batch"))))
        self.assertEqual((change.from_group, change.to_group, change.aggregate, change.context_changed),
                         (0, 0, A.DECREASE, True))

    def test_a_known_amount_of_the_wrong_kind_is_an_error_anywhere(self):
        good = state(group("2", "6"))
        for bad, error in ((known("2"), TypeError), (known(2), TypeError), (known(Decimal("-1")), ValueError)):
            for role in (LIST, EFFECTIVE, CLAIM):
                broken = state(group("2", "6", comp(REQUEST, bad, role)))
                for states, reasons in (((broken, good), None), ((good, broken), None),
                                        ((good, broken), [ABSENT]), ((broken,), None)):
                    with self.assertRaises(error, msg=(bad, role)):
                        observed_changes(history(*states, reasons=reasons))
        for bad in (None, "offer", good):
            with self.assertRaises(TypeError):
                observed_changes(bad)

    def test_the_group_fields_of_a_change_record(self):
        made = only(history(state(group("2", "6")), state(group("1", "6"))))
        down, same = made.dimension_changes
        gone = (DimensionChange(IN, Decimal("2"), None, D.UNKNOWN, None, P.UNKNOWN_PRICE),)
        came = (DimensionChange(IN, None, Decimal("2"), D.UNKNOWN, None, P.UNKNOWN_PRICE),)

        def build(from_group, to_group, changes=(down, same), aggregate=A.DECREASE, context=False, legacy=None):
            return ObservedPriceChange(OFFER_ID, 0, 1, 10, 20, T0 + HOUR, changes, aggregate, context, legacy,
                                       from_group, to_group)

        self.assertEqual(build(0, 0), made)
        self.assertEqual((build(3, 1).from_group, build(3, 1).to_group), (3, 1))
        self.assertIsNone(build(0, None, gone, A.NONCOMPARABLE, True).to_group)
        self.assertIsNone(build(None, 0, came, A.NONCOMPARABLE, True).from_group)
        neither = (DimensionChange(IN, None, None, D.UNKNOWN, None, P.UNKNOWN_PRICE),)
        self.assertEqual(build(0, None, neither, A.NONCOMPARABLE, True).dimension_changes, neither)
        for bad in (lambda: build(None, None, neither, A.NONCOMPARABLE, True), lambda: build(-1, 0),
                    lambda: build(0, -1), lambda: build(0, None, came, A.NONCOMPARABLE, True),
                    lambda: build(None, 0, gone, A.NONCOMPARABLE, True),
                    lambda: build(0, None, gone, A.NONCOMPARABLE, False),
                    lambda: build(None, 0, came, A.NONCOMPARABLE, False),
                    lambda: build(0, None, gone, A.NONCOMPARABLE, True, LegacyEvent(20, None)),
                    lambda: build(None, 0, came, A.NONCOMPARABLE, True, LegacyEvent(20, None))):
            with self.assertRaises(ValueError):
                bad()
        for bad in ((True, 0), (0, False), ("0", 0), (0, Decimal("0"))):
            with self.assertRaises(TypeError, msg=bad):
                build(*bad)

    def test_a_change_carries_no_rule_and_no_classification(self):
        change = only(history(state(group("2", "6")), state(group("1", "6"))))
        names = set(vars(change))
        self.assertFalse({name for name in names if "rule" in name or "classif" in name or "saving" in name})
        self.assertIsNone(change.legacy)


def fresh(made):
    return evaluate_offer(made, made.occurrences[-1].last_observed_at + HOUR)


def candidate_of(made, *, evaluation=None, assessments=(), qualifications=(), given=None):
    return deal_candidate(made, evaluation or fresh(made), assessments=tuple(assessments),
                          qualifications=tuple(qualifications),
                          changes=observed_changes(made) if given is None else tuple(given))


def batch_qualification(made, *, occurrence=None, candidate="batch", reference=None):
    index = len(made.occurrences) - 1 if occurrence is None else occurrence
    groups = made.occurrences[index].state.price_groups
    mode = lambda item: item.applicability.execution_mode
    pick = lambda wanted: [number for number, item in enumerate(groups)
                           if (mode(item).value if wanted else None) == wanted][0]
    now = made.occurrences[-1].last_observed_at + HOUR
    return qualify_savings(SavingsQualifier.BATCH_SAVINGS, GroupSubject(made, index, pick(candidate), SAVINGS_RULES),
                           GroupSubject(made, index, pick(reference or "realtime"), SAVINGS_RULES), now=now)


def two_modes(batch_input="1", realtime_input="2", key=KEY):
    return state(group(realtime_input, "6", mode="realtime", tier="standard"),
                 group(batch_input, "6", mode="batch", tier="standard"), key=key)


class DealCandidateTests(unittest.TestCase):
    def test_fd17_free_maps_by_assurance(self):
        verified = history(state(group("0", "0")))
        (assessment,) = assess_free(verified, 0, FREE_RULES)
        self.assertIs(assessment.assurance, FreeAssurance.VERIFIED)
        self.assertEqual(candidate_of(verified, assessments=[assessment]),
                         DealCandidate(OFFER_ID, 0, (), (DealFree(0, FreeDealReason.FREE_VERIFIED),), ()))
        qualified = history(state(group("0", "0"), usage_limits=(limit(),)))
        (assessment,) = assess_free(qualified, 0, FREE_RULES)
        self.assertIs(assessment.assurance, FreeAssurance.QUALIFIED)
        self.assertEqual(candidate_of(qualified, assessments=[assessment]).free,
                         (DealFree(0, FreeDealReason.FREE_QUALIFIED),))
        possible = history(state(group("0", "0"), uninterpreted=(field(),)))
        (assessment,) = assess_free(possible, 0, FREE_RULES)
        self.assertIs(assessment.assurance, FreeAssurance.POSSIBLE)
        self.assertIsNone(candidate_of(possible, assessments=[assessment]))

    def test_a_free_group_that_is_not_discoverable_now_gives_nothing(self):
        ended = TimeRestriction.bounded(missing(), known(T0 + HOUR / 2), missing())
        made = history(state(group("0", "0", time=ended), group("2", "6", mode="batch")))
        assessments = assess_free(made, 0, FREE_RULES)
        self.assertEqual(len(assessments), 1)
        self.assertIs(fresh(made).status.current, True)
        self.assertIsNone(candidate_of(made, assessments=assessments))

    def test_an_offer_that_is_not_current_is_never_a_candidate(self):
        made = history(state(group("2", "0")), state(group("0", "0")))
        assessments = assess_free(made, 1, FREE_RULES)
        self.assertEqual(candidate_of(made, assessments=assessments),
                         DealCandidate(OFFER_ID, 1, (), (DealFree(0, FreeDealReason.FREE_VERIFIED),), (0,)))
        stale = evaluate_offer(made, T0 + 60 * 24 * HOUR)
        self.assertIs(stale.status.current, False)
        self.assertIsNone(candidate_of(made, evaluation=stale, assessments=assessments))
        gone = history(state(group("2", "0")), state(group("0", "0")), presence=Presence.ABSENT_FROM_LATEST)
        self.assertIsNone(candidate_of(gone, assessments=assess_free(gone, 1, FREE_RULES)))

    def test_an_assessment_of_an_earlier_occurrence_gives_nothing(self):
        made = history(state(group("0", "0")), state(group("2", "6")))
        self.assertIsNone(candidate_of(made, assessments=assess_free(made, 0, FREE_RULES)))

    def test_a_qualified_saving_makes_a_candidate(self):
        made = history(two_modes())
        result = batch_qualification(made)
        self.assertIs(result.outcome, SavingsOutcome.QUALIFIED)
        self.assertEqual(candidate_of(made, qualifications=[result]), DealCandidate(
            OFFER_ID, 0, (DealSaving(SavingsQualifier.BATCH_SAVINGS, result.candidate, result.reference,
                                     SavingsOutcome.QUALIFIED),), (), ()))

    def test_a_saving_qualified_with_conditions_makes_a_candidate(self):
        regions = state(group("2", "6", mode="realtime", tier="standard", region="us"),
                        group("1", "6", mode="batch", tier="standard", region="eu"))
        made = history(regions)
        rules = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS),
                              ("execution_mode", "service_tier"), (ComparisonCondition.REGION_DIFFERS,))
        result = qualify_savings(SavingsQualifier.BATCH_SAVINGS, GroupSubject(made, 0, 0, rules),
                                 GroupSubject(made, 0, 1, rules), now=T0 + HOUR)
        self.assertEqual([item.applicability.execution_mode.value for item in regions.price_groups],
                         ["batch", "realtime"])
        self.assertIs(result.outcome, SavingsOutcome.QUALIFIED_WITH_CONDITIONS)
        self.assertEqual(candidate_of(made, qualifications=[result]).savings, (DealSaving(
            SavingsQualifier.BATCH_SAVINGS, result.candidate, result.reference,
            SavingsOutcome.QUALIFIED_WITH_CONDITIONS),))

    def test_a_saving_that_does_not_qualify_gives_nothing(self):
        higher = history(two_modes("3"))
        self.assertIs(batch_qualification(higher).outcome, SavingsOutcome.NOT_QUALIFIED)
        self.assertIsNone(candidate_of(higher, qualifications=[batch_qualification(higher)]))
        unresolved = history(state(*two_modes().price_groups, uninterpreted=(field(),)))
        self.assertIs(batch_qualification(unresolved).outcome, SavingsOutcome.INSUFFICIENT_EVIDENCE)
        self.assertIsNone(candidate_of(unresolved, qualifications=[batch_qualification(unresolved)]))
        earlier = history(two_modes(), two_modes("1.5"))
        old = batch_qualification(earlier, occurrence=0)
        self.assertEqual(candidate_of(earlier, qualifications=[old], given=()), None)

    def test_a_saving_about_an_earlier_occurrence_gives_nothing(self):
        short = history(two_modes())
        result = batch_qualification(short)
        self.assertIs(result.outcome, SavingsOutcome.QUALIFIED)
        longer = history(two_modes(), state(group("2", "6")))
        self.assertEqual(result.candidate.offer_id, longer.offer_id)
        self.assertIsNone(candidate_of(longer, qualifications=[result]))

    def test_savings_are_kept_in_order_and_once(self):
        made = history(two_modes())
        first = batch_qualification(made)
        second = batch_qualification(made, candidate="realtime", reference="batch")
        self.assertIs(second.outcome, SavingsOutcome.NOT_QUALIFIED)
        other = history(two_modes("0.5", key=OTHER_KEY), key=OTHER_KEY)
        now = made.occurrences[-1].last_observed_at + HOUR
        cross = qualify_savings(SavingsQualifier.BATCH_SAVINGS, GroupSubject(made, 0, first.candidate.group_index,
                                                                             SAVINGS_RULES),
                                GroupSubject(other, 0, 1, SAVINGS_RULES), now=now)
        self.assertIs(cross.outcome, SavingsOutcome.INSUFFICIENT_EVIDENCE)
        self.assertEqual(len(candidate_of(made, qualifications=[second, cross, first]).savings), 1)
        with self.assertRaises(ValueError):
            candidate_of(made, qualifications=[first, first])

    def test_several_savings_come_out_in_their_canonical_order(self):
        made = history(state(group("2", "6", mode="realtime", tier="standard"),
                             group("2", "6", comp(IN, "1", EFFECTIVE), comp(OUT, "5", EFFECTIVE), mode="batch",
                                   tier="standard")))
        rules = uniform_rules((DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS),
                              ("execution_mode", "service_tier"), (ComparisonCondition.ROLE_DIFFERS,))
        groups = made.occurrences[0].state.price_groups
        self.assertEqual([item.applicability.execution_mode.value for item in groups], ["batch", "realtime"])
        batch, realtime = GroupSubject(made, 0, 0, rules), GroupSubject(made, 0, 1, rules)
        discount = qualify_savings(SavingsQualifier.DISCOUNT_SAVINGS, batch, batch, now=T0 + HOUR)
        cheaper = qualify_savings(SavingsQualifier.BATCH_SAVINGS, batch, realtime, now=T0 + HOUR)
        none = qualify_savings(SavingsQualifier.DISCOUNT_SAVINGS, realtime, realtime, now=T0 + HOUR)
        self.assertEqual([item.outcome for item in (discount, cheaper, none)],
                         [SavingsOutcome.QUALIFIED, SavingsOutcome.QUALIFIED_WITH_CONDITIONS,
                          SavingsOutcome.INSUFFICIENT_EVIDENCE])
        expected = (DealSaving(SavingsQualifier.DISCOUNT_SAVINGS, discount.candidate, discount.reference,
                               SavingsOutcome.QUALIFIED),
                    DealSaving(SavingsQualifier.BATCH_SAVINGS, cheaper.candidate, cheaper.reference,
                               SavingsOutcome.QUALIFIED_WITH_CONDITIONS))
        for order in ([discount, cheaper, none], [cheaper, none, discount], [none, cheaper, discount]):
            self.assertEqual(candidate_of(made, qualifications=order).savings, expected)

    def test_an_observed_decrease_into_the_latest_occurrence(self):
        made = history(state(group("2", "6")), state(group("1", "6")))
        self.assertEqual(candidate_of(made), DealCandidate(OFFER_ID, 1, (), (), (0,)))
        for after in (state(group("3", "6")), state(group("1", "7")), state(group("1", malformed("x"))),
                      state(group("1", "6"), uninterpreted=(field(),))):
            self.assertIsNone(candidate_of(history(state(group("2", "6")), after)))
        later = history(state(group("2", "6")), state(group("1", "6")),
                        state(group("1", "6"), uninterpreted=(field(),)))
        self.assertEqual(len(observed_changes(later)), 1)
        self.assertIsNone(candidate_of(later))

    def test_a_legacy_decrease_counts_only_while_it_is_current(self):
        made = history(state(group("2", "6")), state(group("1", "6")))
        (change,) = observed_changes(made)
        legacy = lambda cleared: ObservedPriceChange(
            change.offer_id, 0, 1, 10, 20, change.observed_at, change.dimension_changes, change.aggregate, False,
            LegacyEvent(20, cleared), 0, 0)
        self.assertEqual(candidate_of(made, given=[legacy(None)]).observed_decreases, (0,))
        for cleared in LegacyClearReason:
            self.assertIsNone(candidate_of(made, given=[legacy(cleared)]), cleared)

    def test_one_entry_holds_every_reason(self):
        before = state(group("2", "0", mode="realtime", tier="standard"))
        after = state(group("0", "0", mode="realtime", tier="standard"),
                      group("0", "0", mode="batch", tier="standard"))
        made = history(before, after)
        assessments = assess_free(made, 1, FREE_RULES)
        self.assertEqual(len(assessments), 2)
        made_one = history(state(group("2", "0")), state(group("0", "0")))
        found = candidate_of(made_one, assessments=assess_free(made_one, 1, FREE_RULES))
        self.assertEqual((found.free, found.observed_decreases),
                         ((DealFree(0, FreeDealReason.FREE_VERIFIED),), (0,)))
        both = candidate_of(made, assessments=reversed(assessments))
        self.assertEqual(both.free, (DealFree(0, FreeDealReason.FREE_VERIFIED),
                                     DealFree(1, FreeDealReason.FREE_VERIFIED)))
        self.assertEqual(both.observed_decreases, ())

    def test_a_decrease_counts_for_its_own_price_group(self):
        before = state(group("2", "6", mode="realtime"), group("1", "3", mode="batch"))
        after = state(group("1", "5", mode="realtime"), group("0.5", "3", mode="batch"))
        self.assertEqual(candidate_of(history(before, after)), DealCandidate(OFFER_ID, 1, (), (), (0, 1)))
        mixed = state(group("1", "7", mode="realtime"), group("0.5", "3", mode="batch"))
        self.assertEqual(candidate_of(history(before, mixed)).observed_decreases, (0,))
        made = history(before, after)
        self.assertEqual(candidate_of(made, given=reversed(observed_changes(made))).observed_decreases, (0, 1))
        moved = history(state(group("2", "6", mode="realtime"), group("1", "3", mode="priority")),
                        state(group("1", "6", mode="realtime"), group("1", "3", mode="priority"),
                              group("0.5", "3", mode="batch")))
        self.assertIsNone(candidate_of(moved))

    def test_a_decrease_of_a_group_that_does_not_apply_now_gives_nothing(self):
        ended = TimeRestriction.bounded(missing(), known(T0 + HOUR + HOUR / 2), missing())
        before = state(group("2", "6"), group("1", "3", time=ended))
        after = state(group("2", "6"), group("0.5", "3", time=ended))
        made = history(before, after)
        (change,) = observed_changes(made)
        timed = [index for index, item in enumerate(after.price_groups)
                 if item.applicability.time_restriction == ended]
        self.assertEqual((change.to_group, change.aggregate, change.context_changed), (timed[0], A.DECREASE, False))
        early = evaluate_offer(made, T0 + HOUR + HOUR / 4)
        self.assertEqual(candidate_of(made, evaluation=early).observed_decreases, (timed[0],))
        self.assertIs(fresh(made).status.current, True)
        self.assertIsNone(candidate_of(made))
        other = history(before, state(group("1", "6"), group("1", "3", time=ended)))
        (change,) = observed_changes(other)
        self.assertEqual((change.to_group, change.aggregate, change.context_changed), (1 - timed[0], A.DECREASE, False))
        self.assertEqual(candidate_of(other).observed_decreases, (1 - timed[0],))
        self.assertEqual(candidate_of(other, evaluation=evaluate_offer(other, T0 + HOUR + HOUR / 4)).observed_decreases,
                         (1 - timed[0],))

    def test_arguments_must_be_about_the_offer(self):
        made = history(state(group("2", "0")), state(group("0", "0")))
        other = history(state(group("2", "0"), key=OTHER_KEY), state(group("0", "0"), key=OTHER_KEY), key=OTHER_KEY)
        gone = history(state(group("2", "0")), state(group("0", "0")), presence=Presence.ABSENT_FROM_LATEST)
        modes, other_modes = history(two_modes()), history(two_modes(key=OTHER_KEY), key=OTHER_KEY)
        (change,) = observed_changes(made)
        beyond = ObservedPriceChange(OFFER_ID, 1, 2, 20, 30, change.observed_at, change.dimension_changes,
                                     change.aggregate, False, None, 0, 0)
        regroup = lambda first, second: ObservedPriceChange(
            OFFER_ID, 0, 1, 10, 20, change.observed_at, change.dimension_changes, change.aggregate, False, None,
            first, second)
        wider = history(state(group("2", "0")), state(group("0", "0"), group("0", "0", mode="batch")))
        for build in (lambda: candidate_of(made, evaluation=fresh(other)),
                      lambda: candidate_of(made, evaluation=fresh(gone)),
                      lambda: candidate_of(made, assessments=assess_free(other, 1, FREE_RULES)),
                      lambda: candidate_of(modes, qualifications=[batch_qualification(other_modes)]),
                      lambda: candidate_of(made, given=observed_changes(other)),
                      lambda: candidate_of(made, given=[beyond]),
                      lambda: candidate_of(made, given=[change, change]),
                      lambda: candidate_of(made, given=[regroup(0, 0), regroup(1, 0)]),
                      lambda: candidate_of(made, given=[regroup(0, 0), regroup(0, 1)]),
                      lambda: candidate_of(made, given=[regroup(0, 1)]),
                      lambda: candidate_of(made, evaluation=fresh(wider)),
                      lambda: candidate_of(made, assessments=assess_free(made, 1, FREE_RULES) * 2)):
            with self.assertRaises(ValueError):
                build()
        stale, stale_modes = evaluate_offer(made, T0 + 60 * 24 * HOUR), evaluate_offer(modes, T0 + 60 * 24 * HOUR)
        self.assertIsNone(candidate_of(made, evaluation=stale, given=[change]))
        self.assertIsNone(candidate_of(made, evaluation=evaluate_offer(wider, T0 + 60 * 24 * HOUR)))
        stale_wider = evaluate_offer(wider, T0 + 60 * 24 * HOUR)
        for build in (lambda: candidate_of(made, evaluation=stale, given=[change, change]),
                      lambda: candidate_of(made, evaluation=stale, given=[regroup(0, 1)]),
                      lambda: candidate_of(made, evaluation=stale, given=[regroup(0, 0), regroup(1, 0)]),
                      lambda: candidate_of(wider, evaluation=stale_wider, given=[regroup(0, 0), regroup(0, 1)]),
                      lambda: candidate_of(made, evaluation=stale, given=[beyond]),
                      lambda: candidate_of(made, evaluation=stale, given=observed_changes(other)),
                      lambda: candidate_of(made, evaluation=stale, assessments=assess_free(other, 1, FREE_RULES)),
                      lambda: candidate_of(modes, evaluation=stale_modes,
                                           qualifications=[batch_qualification(other_modes)])):
            with self.assertRaises(ValueError):
                build()

    def test_types_are_checked(self):
        made = history(state(group("2", "0")), state(group("0", "0")))
        good = dict(assessments=(), qualifications=(), changes=())
        for bad in (dict(assessments=[]), dict(assessments=("a",)), dict(qualifications=None),
                    dict(qualifications=("q",)), dict(changes=[]), dict(changes=("c",))):
            with self.assertRaises(TypeError, msg=bad):
                deal_candidate(made, fresh(made), **{**good, **bad})
        with self.assertRaises(TypeError):
            deal_candidate("offer", fresh(made), **good)
        with self.assertRaises(TypeError):
            deal_candidate(made, "evaluation", **good)
        self.assertIsNone(deal_candidate(made, fresh(made), **good))

    def test_classifications_are_not_an_input(self):
        self.assertEqual(list(inspect.signature(deal_candidate).parameters),
                         ["offer", "evaluation", "assessments", "qualifications", "changes"])


class ModuleTests(unittest.TestCase):
    def test_the_module_is_pure(self):
        source = Path(changes.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        self.assertFalse([node for node in ast.walk(tree) if isinstance(node, ast.Try)])
        calls = {node.func.id for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"isinstance", "float", "print", "open"})
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        names |= {node.arg for node in ast.walk(tree) if isinstance(node, ast.arg)}
        self.assertNotIn("now", names)
        imports = [index for index, node in enumerate(tree.body) if isinstance(node, (ast.Import, ast.ImportFrom))]
        self.assertEqual(imports, list(range(imports[0], imports[0] + len(imports))))
        self.assertTrue(source.endswith("\n") and not source.endswith("\n\n"))
        self.assertFalse([line for line in source.splitlines() if len(line) > 120])

    def test_the_legacy_projection_uses_the_same_context(self):
        source = Path(changes_ci_v1.__file__).read_text(encoding="utf-8")
        self.assertNotIn("_context", source)
        self.assertEqual(source.count("context_text("), 2)
        self.assertIs(changes_ci_v1.context_text, context_text)


if __name__ == "__main__":
    unittest.main()
