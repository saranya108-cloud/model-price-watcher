"""Gate 1b U1: value states (C.0, AM-9) and provenance records (C.1, C.13)."""

import dataclasses
import unittest
from datetime import datetime, timezone
from decimal import Decimal

from model_price_watcher.offers.canonical import encode_tagged, tag
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord,
    Value, ValueState, known, malformed, missing, not_applicable, not_published,
    not_represented, null, unavailable, uninterpreted, unknown, unsupported,
)

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)


class ValueTests(unittest.TestCase):
    def test_constructors_and_states(self):
        self.assertEqual(known(Decimal("0")).state, ValueState.KNOWN)
        self.assertTrue(known(Decimal("0")).is_known)
        self.assertEqual(known(Decimal("0")).require_known(), Decimal("0"))
        self.assertEqual(uninterpreted("$.pricing.request").field_class, FieldClass.TERMS_POSSIBLE)
        for value in (missing(), null(), not_represented(), unknown("quote_component_unknown")):
            with self.subTest(value=value):
                self.assertFalse(value.is_known)
                with self.assertRaises(ValueError):
                    value.require_known()

    def test_every_constructor_sets_its_state(self):
        cases = [
            (missing(), ValueState.MISSING), (null(), ValueState.NULL),
            (malformed("x"), ValueState.MALFORMED), (unsupported("x"), ValueState.UNSUPPORTED),
            (uninterpreted("$.a"), ValueState.UNINTERPRETED), (unknown("r"), ValueState.UNKNOWN),
            (not_represented(), ValueState.NOT_REPRESENTED), (not_published(), ValueState.NOT_PUBLISHED),
            (unavailable(), ValueState.UNAVAILABLE), (not_applicable(), ValueState.NOT_APPLICABLE),
        ]
        for value, state in cases:
            with self.subTest(state=state):
                self.assertEqual(value.state, state)
                self.assertIsNone(value.value)

    def test_missing_null_zero_are_distinct(self):
        distinct = {known(Decimal("0")), missing(), null(), not_represented(), malformed("not-money")}
        self.assertEqual(len(distinct), 5)

    def test_known_rejects_none_and_float(self):
        with self.assertRaises(ValueError):
            known(None)
        with self.assertRaises(TypeError):
            known(0.0)

    def test_known_rejects_mutable_values(self):
        for bad in ({"a": 1}, [1], (1, [2]), {1}):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    known(bad)
        self.assertEqual(known((1, "x")).value, (1, "x"))

    def test_known_rejects_naive_datetime(self):                              # review item 4
        with self.assertRaises(ValueError):
            known(datetime(2026, 12, 1))
        self.assertEqual(known(NOW).value, NOW)

    def test_state_field_rules(self):
        with self.assertRaises(ValueError):
            Value(ValueState.MISSING, Decimal("1"), None, None, None, None)
        with self.assertRaises(TypeError):
            malformed(5)
        with self.assertRaises(TypeError):
            uninterpreted("$.a", "TERMS_POSSIBLE")
        with self.assertRaises(ValueError):
            unknown("  ")
        with self.assertRaises(TypeError):
            Value("KNOWN", Decimal("1"), None, None, None, None)

    def test_conflict_is_reserved(self):
        with self.assertRaises(ValueError):
            Value(ValueState.CONFLICT, None, None, None, None, None)

    def test_canonical_form_of_known_zero(self):
        self.assertEqual(encode_tagged(tag(known(Decimal("0")))),
            '["r","Value",[["state",["e","KNOWN"]],["value",["d","0"]],["raw",["n"]],["pointer",["n"]],["field_class",["n"]],["reason",["n"]]]]')

    def test_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            missing().state = ValueState.NULL


class ProvenanceTests(unittest.TestCase):
    def test_feed_ref_requires_storage_key(self):
        with self.assertRaises(ValueError):
            EvidenceRef(EvidenceKind.FEED_OBSERVATION, None, "m", "openrouter", "u", None, "$.pricing.prompt", NOW)

    def test_feed_ref_requires_aware_observed_at(self):
        with self.assertRaises(ValueError):
            EvidenceRef(EvidenceKind.FEED_OBSERVATION, 1, "m", "openrouter", "u", None, "$", datetime(2026, 1, 1))

    def test_valid_feed_ref(self):
        ref = EvidenceRef(EvidenceKind.FEED_OBSERVATION, 1, "m", "openrouter", "u", None, "$.pricing", NOW)
        record = ProvenanceRecord((ref,), Origin(OriginKind.SOURCE_DECLARED, None),
                                  PolicyRef("mpw-offers-openrouter", 1), None, "r1", ())
        self.assertEqual(record.evidence, (ref,))

    def test_curated_not_implemented(self):
        with self.assertRaises(ValueError):
            EvidenceRef(EvidenceKind.CURATED, None, None, None, "u", None, "$", None)

    def test_origin_rules(self):
        Origin(OriginKind.SOURCE_DECLARED, None)
        Origin(OriginKind.DERIVED, "usd_per_token_to_per_million")
        with self.assertRaises(ValueError):
            Origin(OriginKind.DERIVED, None)
        with self.assertRaises(ValueError):
            Origin(OriginKind.SOURCE_DECLARED, "x")

    def test_provenance_collections_are_tuples(self):
        ref = EvidenceRef(EvidenceKind.FEED_OBSERVATION, 1, "m", "openrouter", "u", None, "$", NOW)
        with self.assertRaises(TypeError):
            ProvenanceRecord([ref], Origin(OriginKind.SOURCE_DECLARED, None), PolicyRef("p", 1), None, None, ())
        with self.assertRaises(TypeError):
            PolicyRef("p", True)


if __name__ == "__main__":
    unittest.main()
