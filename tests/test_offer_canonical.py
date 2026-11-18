"""Gate 1b U1: the mpw-canon-v1 tagged canonical encoder (AM-8 §1)."""

import enum
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from model_price_watcher import storage
from model_price_watcher.offers.canonical import (
    DIGEST_PREFIXES, PreTagged, canonical_number, canonical_timestamp, digest, encode_tagged, tag,
)


class CanonicalNumberTests(unittest.TestCase):
    def test_table(self):
        for text, expected in [("0", "0"), ("0.00", "0"), ("-0", "0"), ("1", "1e0"),
                               ("100", "1e2"), ("1E+2", "1e2"), ("1.50", "1.5e0"),
                               ("0.000001", "1e-6"), ("-2.5", "-2.5e0"),
                               ("123456789.123", "1.23456789123e8")]:
            with self.subTest(text=text):
                self.assertEqual(canonical_number(Decimal(text)), expected)
        self.assertEqual(canonical_number(1000000), "1e6")

    def test_agrees_with_storage(self):
        for text in ["0", "0.10", "15", "2.50", "1E-9", "123456789.123"]:
            with self.subTest(text=text):
                self.assertEqual(canonical_number(Decimal(text)), storage._format_numeric(Decimal(text)))

    def test_rejects_non_finite_float_and_bool(self):
        for bad in (Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises(ValueError):
                canonical_number(bad)
        for bad in (1.0, True):
            with self.assertRaises(TypeError):
                canonical_number(bad)


class CanonicalTimestampTests(unittest.TestCase):
    def test_utc_and_conversion(self):
        utc = datetime(2026, 12, 1, 0, 0, 0, 5, tzinfo=timezone.utc)
        self.assertEqual(canonical_timestamp(utc), "2026-12-01T00:00:00.000005Z")
        plus2 = datetime(2026, 12, 1, 2, 0, 0, 5, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(canonical_timestamp(plus2), "2026-12-01T00:00:00.000005Z")
        self.assertEqual(canonical_timestamp(utc), storage._encode_timestamp(utc))

    def test_rejects_naive(self):
        with self.assertRaises(ValueError):
            canonical_timestamp(datetime(2026, 12, 1))

    def test_rejects_year_outside_range_after_utc_conversion(self):
        early = datetime(1, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=1)))
        with self.assertRaises(ValueError):
            canonical_timestamp(early)


class TagTests(unittest.TestCase):
    def test_golden_text_and_digest(self):
        value = {"b": [1, "1", True, None, {}, []], "a": Decimal("0.10"), "é": "x"}
        text = encode_tagged(tag(value))
        self.assertEqual(text, '["o",[["a",["d","1e-1"]],["b",["a",[["d","1e0"],["s","1"],["b",true],["n"],["o",[]],["a",[]]]]],["\\u00e9",["s","x"]]]]')
        self.assertEqual(digest("mpw-content-v1", tag(value)),
                         "7272257714d49c5415d230af55117b85cc1ea6757bd5f124e12171c54b368fe6")

    def test_distinguished_pairs(self):  # PF-8 to PF-11 at encoder level
        for left, right in [(0, "0"), (False, "false"), (None, ""), ({}, [])]:
            with self.subTest(left=left, right=right):
                self.assertNotEqual(encode_tagged(tag(left)), encode_tagged(tag(right)))

    def test_integer_and_fraction_not_distinguished(self):
        self.assertEqual(tag(1), tag(Decimal("1.0")))

    def test_bool_is_not_a_number(self):
        self.assertEqual(tag(True), ("b", True))
        self.assertEqual(tag(False), ("b", False))

    def test_rejects_unsupported(self):
        for bad in (1.5, b"x", {1: "a"}, {"a": 1.5}, {1, 2}, [1.0]):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    tag(bad)

    def test_enum_dataclass_and_pretagged(self):
        class Color(enum.Enum):
            RED = "r"

        @dataclass(frozen=True)
        class Pair:
            left: int
            right: str

        self.assertEqual(tag(Color.RED), ("e", "RED"))
        self.assertEqual(tag(Pair(1, "x")), ("r", "Pair", (("left", ("d", "1e0")), ("right", ("s", "x")))))
        self.assertEqual(tag(PreTagged(("s", "0"))), ("s", "0"))

    def test_pretagged_accepts_every_tree_tag_produces(self):           # review item 2
        @dataclass(frozen=True)
        class Pair:
            left: int
            right: str

        class Color(enum.Enum):
            RED = "r"

        value = [None, True, "s", Decimal("0.10"), 0, datetime(2026, 1, 1, tzinfo=timezone.utc),
                 Color.RED, {"b": 1, "a": []}, Pair(1, "x"), ()]
        self.assertEqual(PreTagged(tag(value)).tree, tag(value))

    def test_pretagged_rejects_malformed_trees(self):
        for bad in (
            ("d", 1.5), ("d", "1.5"), ("d", "x"), ["s", "x"], ("a", [("n",)]), ("s", 1),
            ("b", 1), ("n", None), ("q", "x"), ("t", "2026-01-01"), ("e", ""),
            ("o", (("b", ("n",)), ("a", ("n",)))), ("o", (("a", ("n",)), ("a", ("n",)))),
            ("r", "Pair", [("left", ("n",))]), ("a", (("s", "x"), 1.0)), (), "s", None,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    PreTagged(bad)

    def test_rejects_mutable_dataclass(self):
        @dataclass
        class Loose:
            x: int

        with self.assertRaises(TypeError):
            tag(Loose(1))

    def test_result_is_detached_from_input(self):
        source = {"k": [1, 2]}
        tree = tag(source)
        source["k"].append(3)
        self.assertEqual(tree, tag({"k": [1, 2]}))

    def test_digest_rejects_unknown_prefix(self):
        with self.assertRaises(ValueError):
            digest("mpw-other-v1", tag(None))

    def test_digest_prefixes(self):
        self.assertEqual(DIGEST_PREFIXES, frozenset({
            "mpw-input-v1", "mpw-content-v1", "mpw-semantic-v1", "mpw-evaluation-v1",
            "mpw-identity-v1", "mpw-manifest-v1"}))


if __name__ == "__main__":
    unittest.main()
