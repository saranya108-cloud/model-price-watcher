"""Gate 1b U5: observed price change records (C.12, E.8; AM-12 §3)."""

import dataclasses
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from model_price_watcher import advertised_detection, detection
from model_price_watcher.offers.canonical import encode_tagged, tag
from model_price_watcher.offers.model import (
    OBSERVED_PRICE_CHANGE_LABEL, ChangeAggregate, ChangeDirection, Dimension, DimensionChange, DimensionKind,
    LegacyClearReason, LegacyEvent, ObservedPriceChange, PercentageStatus, aggregate_direction,
)

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
L = LegacyClearReason
IN, OUT = Dimension(DimensionKind.INPUT_TOKENS, None), Dimension(DimensionKind.OUTPUT_TOKENS, None)


def change(**replaced):
    fields = dict(offer_id="mpwo1:" + "a" * 64, from_occurrence=0, to_occurrence=1, from_snapshot_id=1,
                  to_snapshot_id=2, observed_at=T0, aggregate=ChangeAggregate.DECREASE, context_changed=False,
                  legacy=LegacyEvent(2, None), from_group=0, to_group=0, dimension_changes=(
                      DimensionChange(IN, Decimal("1"), Decimal("0.5"), ChangeDirection.DECREASE, Decimal("50"),
                                      PercentageStatus.EXACT),
                      DimensionChange(OUT, Decimal("2"), Decimal("2"), ChangeDirection.UNCHANGED, Decimal("0"),
                                      PercentageStatus.EXACT)))
    fields.update(replaced)
    return ObservedPriceChange(**fields)


class RecordTests(unittest.TestCase):
    def test_enums_carry_the_accepted_detection_names(self):
        self.assertEqual([m.name for m in ChangeDirection], [m.name for m in detection.ComponentDirection])
        self.assertEqual([m.name for m in ChangeAggregate], [m.name for m in detection.AggregateDirection])
        self.assertEqual([m.name for m in PercentageStatus], [m.name for m in detection.PercentageStatus])
        self.assertEqual([m.name for m in L], ["ABSENCE", "BASIS_CHANGED", "QUOTE_UNSUPPORTED", "TIME_ORDER_RESET",
                                               "UNKNOWN_COMPONENT", "INCREASE", "MIXED", "DECREASE"])
        resets = {m.name for m in advertised_detection.AdvertisedResetReason}
        self.assertEqual({m.name for m in L} - resets, {"INCREASE", "MIXED", "DECREASE"})
        self.assertEqual(resets - {m.name for m in L}, {"FIRST_OBSERVATION", "RETURN_AFTER_ABSENCE"})

    def test_aggregate_follows_the_accepted_table(self):
        D, A = ChangeDirection, ChangeAggregate
        for directions, expected in [((D.DECREASE, D.UNCHANGED), A.DECREASE), ((D.DECREASE, D.DECREASE), A.DECREASE),
                                     ((D.INCREASE, D.UNCHANGED), A.INCREASE), ((D.DECREASE, D.INCREASE), A.MIXED),
                                     ((D.UNCHANGED, D.UNCHANGED), A.UNCHANGED), ((D.UNKNOWN, D.DECREASE), A.PARTIAL),
                                     ((D.UNKNOWN, D.UNKNOWN), A.NONCOMPARABLE), ((D.UNKNOWN,), A.NONCOMPARABLE),
                                     ((D.INCREASE,), A.INCREASE), ((D.UNKNOWN, D.INCREASE, D.DECREASE), A.PARTIAL)]:
            self.assertIs(aggregate_direction(directions), expected, directions)
            self.assertIs(aggregate_direction(tuple(reversed(directions))), expected, directions)
        with self.assertRaises(ValueError): aggregate_direction(())
        with self.assertRaises(TypeError): aggregate_direction([D.DECREASE])
        with self.assertRaises(TypeError): aggregate_direction(("DECREASE",))

    def test_a_change_is_a_plain_record(self):
        made = change()
        self.assertEqual(made.label, "observed price change")
        self.assertEqual(OBSERVED_PRICE_CHANGE_LABEL, "observed price change")
        self.assertNotIn("label", [field.name for field in dataclasses.fields(made)])
        self.assertEqual([field.name for field in dataclasses.fields(made)],
                         ["offer_id", "from_occurrence", "to_occurrence", "from_snapshot_id", "to_snapshot_id",
                          "observed_at", "dimension_changes", "aggregate", "context_changed", "legacy",
                          "from_group", "to_group"])
        self.assertIsNone(change(legacy=None).legacy)
        with self.assertRaises(dataclasses.FrozenInstanceError): made.aggregate = ChangeAggregate.MIXED

    def test_change_rules(self):
        first, second = change().dimension_changes
        up = DimensionChange(OUT, Decimal("2"), Decimal("3"), ChangeDirection.INCREASE, Decimal("50"),
                             PercentageStatus.EXACT)
        for bad in [dict(to_occurrence=2), dict(from_occurrence=1), dict(from_occurrence=-1, to_occurrence=0),
                    dict(to_snapshot_id=1), dict(dimension_changes=()), dict(dimension_changes=(first, first)),
                    dict(aggregate=ChangeAggregate.MIXED), dict(dimension_changes=(first, up)),
                    dict(observed_at=datetime(2026, 11, 1))]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(ValueError): change(**bad)
        for bad in [dict(offer_id=5), dict(from_occurrence="0"), dict(from_occurrence=False), dict(to_occurrence=True),
                    dict(from_snapshot_id=Decimal("1")), dict(to_snapshot_id=True), dict(observed_at="now"),
                    dict(dimension_changes=[first, second]), dict(dimension_changes=(first, "x")),
                    dict(aggregate="DECREASE"), dict(context_changed=0), dict(legacy=(2, None))]:
            with self.subTest(bad=repr(bad)[:60]), self.assertRaises(TypeError): change(**bad)
        self.assertIs(change(dimension_changes=(first, up), aggregate=ChangeAggregate.MIXED).aggregate,
                      ChangeAggregate.MIXED)

    def test_dimension_change_and_legacy_event_rules(self):
        good = dict(dimension=IN, previous=Decimal("1"), current=Decimal("0.5"), direction=ChangeDirection.DECREASE,
                    percentage=Decimal("50"), percentage_status=PercentageStatus.EXACT)
        DimensionChange(**good)
        DimensionChange(**dict(good, previous=None, direction=ChangeDirection.UNKNOWN, percentage=None,
                               percentage_status=PercentageStatus.UNKNOWN_PRICE))
        for bad in [dict(previous=None), dict(current=None), dict(direction=ChangeDirection.UNKNOWN)]:
            with self.subTest(bad=repr(bad)), self.assertRaises(ValueError): DimensionChange(**dict(good, **bad))
        for bad in [dict(dimension="input"), dict(previous=1), dict(current="0.5"), dict(previous=Decimal("NaN")),
                    dict(percentage=50), dict(percentage=Decimal("Infinity")), dict(direction="DECREASE"),
                    dict(percentage_status="EXACT")]:
            with self.subTest(bad=repr(bad)), self.assertRaises(TypeError): DimensionChange(**dict(good, **bad))
        self.assertEqual(LegacyEvent(3, L.ABSENCE), LegacyEvent(3, L.ABSENCE))
        for bad in [("3", None), (True, None), (3, "ABSENCE"), (None, None)]:
            with self.subTest(bad=bad), self.assertRaises(TypeError): LegacyEvent(*bad)

    def test_golden_tagged_text(self):
        self.assertEqual(encode_tagged(tag(change(legacy=LegacyEvent(4, L.INCREASE)))), CHANGE_TEXT)
        self.assertIn('["legacy",["n"]]', encode_tagged(tag(change(legacy=None))))


CHANGE_TEXT = (
    '["r","ObservedPriceChange",[["offer_id",["s","mpwo1:' + "a" * 64 + '"]],["from_occurrence",["d","0"]],'
    '["to_occurrence",["d","1e0"]],["from_snapshot_id",["d","1e0"]],["to_snapshot_id",["d","2e0"]],'
    '["observed_at",["t","2026-11-01T12:00:00.000000Z"]],["dimension_changes",["a",['
    '["r","DimensionChange",[["dimension",["r","Dimension",[["kind",["e","INPUT_TOKENS"]],["other",["n"]]]]],'
    '["previous",["d","1e0"]],["current",["d","5e-1"]],["direction",["e","DECREASE"]],["percentage",["d","5e1"]],'
    '["percentage_status",["e","EXACT"]]]],'
    '["r","DimensionChange",[["dimension",["r","Dimension",[["kind",["e","OUTPUT_TOKENS"]],["other",["n"]]]]],'
    '["previous",["d","2e0"]],["current",["d","2e0"]],["direction",["e","UNCHANGED"]],["percentage",["d","0"]],'
    '["percentage_status",["e","EXACT"]]]]]]],["aggregate",["e","DECREASE"]],["context_changed",["b",false]],'
    '["legacy",["r","LegacyEvent",[["active_through_snapshot_id",["d","4e0"]],["cleared_by",["e","INCREASE"]]]]],'
    '["from_group",["d","0"]],["to_group",["d","0"]]]]')


if __name__ == "__main__":
    unittest.main()
