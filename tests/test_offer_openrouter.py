"""Gate 1b U4: the OpenRouter v1 policy (G.1; AM-3 §1–§2, AM-9, AM-10 §1, AM-11; PR-1, IS-1, IS-2, IS-4,
IS-8, IS-12, IS-13)."""

import dataclasses
import json
import os
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, storage
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedQuoteBasis, AdvertisedTokenQuote, SourceMetadata
from model_price_watcher.offers.canonical import digest, encode_tagged
from model_price_watcher.offers.identity import content_tree, offer_id
from model_price_watcher.offers.interpret import interpret_frames, production_policies, read_offers
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, Applicability, BillingUnit, CloseReason, CommercialRole, DimensionKind, NotCurrentReason,
    ObservationOutcome, OfferKey, Presence, SnapshotInconsistencyReason, SnapshotOutcome,
)
from model_price_watcher.offers.policies import openrouter as policy
from model_price_watcher.offers.reduce import reduce_history
from model_price_watcher.offers.registry import (
    OPENROUTER_ACQUISITION_CONTRACT, POLICY_MANIFEST, PolicyPosture, declaration_for,
)
from model_price_watcher.offers.values import (
    EvidenceKind, EvidenceRef, FieldClass, Origin, OriginKind, PolicyRef, ProvenanceRecord, known, malformed,
    missing, null,
)
from model_price_watcher.providers import openrouter as parser
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
OO, SO = ObservationOutcome, SnapshotOutcome
FIXTURE = Path(__file__).parent / "fixtures" / "openrouter_catalog.json"


def source(count):
    return SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                          {"acquisition_contract": "openrouter-models-v1", "total_count": count})


def frame(n, records, *, count=None, at=None, observed_at=None):
    """Snapshot ``n``, completed ``n`` days after T0, holding ``records`` as the accepted parser reads them."""
    at = T0 + n * DAY if at is None else at
    observed_at = at if observed_at is None else observed_at
    made = source(len(records) if count is None else count)
    parsed = parser.parse_catalog(json.dumps({"data": list(records)}), observed_at=observed_at, source=made)
    assert parsed.accepted, parsed.diagnostics
    rows = tuple(ObservationRecord(n, o.offering_id, observed_at, o.input_usd_per_million, o.output_usd_per_million,
                                   o.unsupported_pricing, o.raw_offering, None) for o in parsed.observations)
    return SnapshotFrame(SnapshotRecord(n, "openrouter", at - timedelta(seconds=5), at, made), rows)


def fixture_frame(n=1):
    return frame(n, json.loads(FIXTURE.read_text(encoding="utf-8"))["data"])


def changed(made, offering_id, **changes):
    """``made`` with one row's fields replaced."""
    rows = tuple(dataclasses.replace(row, **changes) if row.offering_id == offering_id else row
                 for row in made.observations)
    assert rows != made.observations
    return SnapshotFrame(made.snapshot, rows)


def one(record, **changes):
    """The policy's result for a one-row snapshot of ``record``, with the row's fields replaced."""
    made = frame(1, [record])
    row = dataclasses.replace(made.observations[0], **changes)
    return policy.interpret_row(made.snapshot, row)


def reduce(*frames):
    return reduce_history(POLICY_MANIFEST, {policy.POLICY: policy.interpret_row}, "openrouter", tuple(frames))


def by_id(reduction):
    return {offer.offer_key.exact_provider_catalog_id: offer for offer in reduction.offers}


def amounts(emitted_or_state):
    state = getattr(emitted_or_state, "state", emitted_or_state)
    (group,) = state.price_groups
    return {component.dimension.kind: component.amount for component in group.components}


IN, OUT = DimensionKind.INPUT_TOKENS, DimensionKind.OUTPUT_TOKENS
MODEL = {"id": "m", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}


# ---------------------------------------------------------------------------
# The type-preserving writer and comparison (AM-11 §1, §5)

class JsonTextTests(unittest.TestCase):
    def test_golden_text(self):
        value = {"b": [1, Decimal("0.50"), "0.50", True, None, {"z": 0, "a": Decimal("-0E+3")}], "a": "é\"\n",
                 "c": Decimal("1.2E+30"), "d": -7, "e": Decimal("0.0000012345678901234567890123456789")}
        self.assertEqual(policy.json_text(value),
                         '{"a":"\\u00e9\\"\\n","b":[1e0,5e-1,"0.50",true,null,{"a":0,"z":0}],"c":1.2e30,"d":-7e0,'
                         '"e":1.2345678901234567890123456789e-6}')
        self.assertEqual(policy.json_text({}), "{}")
        self.assertEqual(policy.json_text([]), "[]")
        self.assertEqual(policy.json_text(()), "[]")

    def test_text_reads_back_with_every_type_kept(self):
        rng = random.Random(4)

        def value(depth):
            roll = rng.random()
            if depth and roll < 0.2:
                return [value(depth - 1) for _ in range(rng.randint(0, 3))]
            if depth and roll < 0.4:
                return {rng.choice(["a", "b", "é", "", "x y", '"']): value(depth - 1) for _ in range(rng.randint(0, 3))}
            return rng.choice([None, True, False, 0, 1, -3, 10 ** 30, "0", "1", "", "true", "null", Decimal("0"),
                               Decimal("1.50"), Decimal("-2E-9"), Decimal("7E+40"), Decimal("0.000")])
        for _ in range(300):
            original = value(3)
            read = json.loads(policy.json_text(original), parse_float=Decimal)
            self.assertTrue(policy.same_json(original, read), (original, read))

    def test_ambient_decimal_context_does_not_matter(self):
        value = {"p": Decimal("0.0000012345678901234567890123456789"), "q": 10 ** 40}
        expected = policy.json_text(value)
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(policy.json_text(value), expected)
            self.assertTrue(policy.same_json(value, json.loads(expected, parse_float=Decimal)))

    def test_values_that_are_not_json_raise(self):
        for bad in (b"x", {1: "a"}, {"a": {2: 1}}, [object()], {"a": 1.5}, {1, 2}, T0):
            with self.assertRaises(TypeError): policy.json_text(bad)
        for bad in (Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises(ValueError): policy.json_text([bad])


class SameJsonTests(unittest.TestCase):
    def test_is12_numbers_compare_by_decimal_value(self):
        for first, second in ((Decimal("0"), 0), (Decimal("0E+6"), 0), (1, Decimal("1.000")), (10 ** 30, Decimal("1E+30")),
                              (Decimal("-0"), 0)):
            self.assertTrue(policy.same_json(first, second), (first, second))
            self.assertTrue(policy.same_json(second, first), (first, second))
        self.assertFalse(policy.same_json(1, Decimal("1.0001")))

    def test_is13_categories_never_mix(self):
        values = [0, "0", False, None, {}, [], 1, "1", True, "", "true", "null", {"a": 0}, [0]]
        for i, first in enumerate(values):
            for j, second in enumerate(values):
                self.assertEqual(policy.same_json(first, second), i == j, (first, second))
        for other in ((1,), b"a", T0):                                           # not a JSON category at all
            self.assertFalse(policy.same_json(other, other), other)

    def test_objects_need_the_same_keys_and_arrays_the_same_order(self):
        self.assertTrue(policy.same_json({"a": [1, {"b": "x"}], "c": None}, {"c": None, "a": [Decimal("1"), {"b": "x"}]}))
        self.assertFalse(policy.same_json({"a": 1}, {"a": 1, "b": None}))
        self.assertFalse(policy.same_json({"a": 1, "b": None}, {"a": 1}))
        self.assertFalse(policy.same_json({"a": 1}, {"b": 1}))
        self.assertFalse(policy.same_json([1, 2], [2, 1]))
        self.assertFalse(policy.same_json([1], [1, 1]))
        self.assertFalse(policy.same_json([1, 1], [1]))
        self.assertFalse(policy.same_json({"a": {"b": [1, "2"]}}, {"a": {"b": [1, 2]}}))

    def test_ambient_decimal_context_does_not_matter(self):
        with localcontext() as context:
            context.prec = 1
            self.assertFalse(policy.same_json(Decimal("1.0001"), Decimal("1.0002")))
            self.assertTrue(policy.same_json(Decimal("1.00010"), Decimal("1.0001")))


if __name__ == "__main__":
    unittest.main()
