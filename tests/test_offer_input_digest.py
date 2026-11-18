"""Gate 1b U3b: input_digest over retained history (AM-8 §2)."""

import copy
import dataclasses
import enum
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, storage
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.detection import SnapshotFrame
from model_price_watcher.models import AdvertisedQuoteBasis, AdvertisedTokenQuote, SourceMetadata
from model_price_watcher.offers import interpret
from model_price_watcher.offers.canonical import PreTagged, digest, encode_tagged
from model_price_watcher.offers.interpret import canonical_frames, input_digest, input_tree
from model_price_watcher.providers import openrouter
from model_price_watcher.storage import ObservationRecord, SnapshotRecord

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)
URL = "https://fictional.example/models"


def source(count, **extra):
    return SourceMetadata(URL, dict({"contract": "fictional-v1", "total_count": Decimal(count)}, **extra))


def obs(snapshot_id, offering_id, at, inp="0.10", out=None, conditions=None, record=None, quote=None):
    return ObservationRecord(snapshot_id, offering_id, at,
                             None if inp is None else Decimal(inp), None if out is None else Decimal(out),
                             {} if conditions is None else conditions,
                             {"id": offering_id} if record is None else record, quote)


def frame(snapshot_id, at, *rows, provider="fictional", src=None):
    src = source(len(rows)) if src is None else src
    return SnapshotFrame(SnapshotRecord(snapshot_id, provider, at - timedelta(seconds=5), at, src), tuple(rows))


BASIS = AdvertisedQuoteBasis("quoted.stream", "provider_advertised_catalog", "USD", "per_million_tokens",
                             "token", "base", "fictional-policy-v1", "k1")
QUOTE = AdvertisedTokenQuote(BASIS, Decimal("1.5"), None)


def history():
    paid = obs(1, "example/model", T0, "0.10", None,
               record={"id": "example/model", "pricing": {"prompt": "0.0000001", "request": "0"}})
    free = obs(1, "example/model:free", T0, "0", "0", conditions={"request": Decimal("0")},
               record={"id": "example/model:free", "pricing": {"prompt": "0", "completion": Decimal("0")}})
    quoted = obs(7, "q/model", T0, "1.5", None, quote=QUOTE)
    return {
        "fictional": (frame(1, T0, paid, free), frame(2, T0 + DAY)),
        "other": (),
        "quoted.stream": (frame(7, T0, quoted, provider="quoted.stream"),),
    }


def with_record(record):
    return {"fictional": (frame(1, T0, obs(1, "m", T0, record=record)),)}


GOLDEN = "95cce5129feb49183d6e08b98227c3d36f865c7055849ea7f88372e6f7ed37bb"
EMPTY_SNAPSHOT_TEXT = (
    '["a",[["a",[["s","fictional"],["a",[["a",[["d","2e0"],["s","fictional"],'
    '["t","2026-11-02T11:59:55.000000Z"],["t","2026-11-02T12:00:00.000000Z"],'
    '["s","https://fictional.example/models"],'
    '["o",[["contract",["s","fictional-v1"]],["total_count",["d","0"]]]],["a",[]]]]]]]]]]')


class InputDigestGoldenTests(unittest.TestCase):
    def test_golden_digest(self):
        self.assertEqual(input_digest(history()), GOLDEN)

    def test_golden_text_of_one_empty_snapshot(self):
        frames = {"fictional": (frame(2, T0 + DAY),)}
        self.assertEqual(encode_tagged(input_tree(frames)), EMPTY_SNAPSHOT_TEXT)
        self.assertEqual(input_digest(frames), "2467b463176e449fd52f0a28aad48304cbde8cfa59acf83e216dd37c40bee400")

    def test_no_providers_and_empty_history(self):                              # PF-12
        self.assertEqual(encode_tagged(input_tree({})), '["a",[]]')
        self.assertEqual(encode_tagged(input_tree({"p": ()})), '["a",[["a",[["s","p"],["a",[]]]]]]')
        self.assertEqual(input_digest({"p": ()}), "1630f799f3cd52a997f5f9ad7fc5f28c49f36dedb39128812ea2ce72c09cbeff")
        self.assertNotEqual(input_digest({}), input_digest({"p": ()}))
        with_other, without = history(), history()
        del without["other"]
        self.assertNotEqual(input_digest(with_other), input_digest(without))

    def test_streamed_digest_equals_the_tree_definition(self):
        for frames in (history(), {}, {"p": ()}, {"a": (), "b": ()}, with_record({"k": [1, {"z": None}]})):
            self.assertEqual(input_digest(frames), digest("mpw-input-v1", input_tree(frames)))

    def test_digest_does_not_build_the_whole_tree(self):
        with mock.patch.object(interpret, "input_tree", side_effect=AssertionError("whole tree built")):
            self.assertEqual(interpret.input_digest(history()), GOLDEN)


class InputDigestSensitivityTests(unittest.TestCase):
    def changed(self, mutate):
        frames = history()
        mutate(frames)
        return input_digest(frames)

    def replace_row(self, frames, index, **changes):
        first, second = frames["fictional"]
        rows = list(first.observations)
        rows[index] = dataclasses.replace(rows[index], **changes)
        frames["fictional"] = (SnapshotFrame(first.snapshot, tuple(rows)), second)

    def replace_snapshot(self, frames, **changes):
        first, second = frames["fictional"]
        frames["fictional"] = (SnapshotFrame(dataclasses.replace(first.snapshot, **changes), first.observations), second)

    def test_pf2_hi3_empty_snapshot_appended(self):
        def append(frames):
            frames["fictional"] += (frame(3, T0 + 2 * DAY),)
        self.assertNotEqual(self.changed(append), GOLDEN)

    def test_pf3_normalized_column_changed_raw_unchanged(self):
        variants = {GOLDEN}
        for changes in (dict(input_per_million=Decimal("0.11")), dict(input_per_million=None),
                        dict(output_per_million=Decimal("0")), dict(conditions={"request": "0"}),
                        dict(observed_at=T0 - timedelta(microseconds=1))):
            variants.add(self.changed(lambda frames: self.replace_row(frames, 0, **changes)))
        self.assertEqual(len(variants), 6)

    def test_pf4_snapshot_envelope_changed(self):
        variants = {GOLDEN}
        for changes in (dict(source=source(2, note="x")), dict(source=SourceMetadata(URL + "?v=2", source(2).metadata)),
                        dict(source=source(3)), dict(started_at=T0 - timedelta(seconds=6))):
            variants.add(self.changed(lambda frames: self.replace_snapshot(frames, **changes)))
        self.assertEqual(len(variants), 5)

    def test_pf8_to_pf11_types_are_preserved(self):
        for left, right in [(0, "0"), (Decimal("0"), "0"), (False, "false"), (None, ""), ({}, []), (False, 0)]:
            with self.subTest(left=left, right=right):
                self.assertNotEqual(input_digest(with_record({"v": left})), input_digest(with_record({"v": right})))

    def test_integer_and_fraction_spellings_are_one_number(self):
        digests = {input_digest(with_record({"v": value}))
                   for value in (1, Decimal("1"), Decimal("1.0"), Decimal("1E+0"), Decimal("10E-1"))}
        self.assertEqual(len(digests), 1)

    def test_quote_is_covered(self):
        def quote(value):
            return lambda frames: frames.update({"quoted.stream": (frame(
                7, T0, obs(7, "q/model", T0, "1.5", None, quote=value), provider="quoted.stream"),)})
        variants = {GOLDEN, self.changed(quote(None)),
                    self.changed(quote(AdvertisedTokenQuote(BASIS, Decimal("1.5"), Decimal("0")))),
                    self.changed(quote(AdvertisedTokenQuote(BASIS, None, None))),
                    self.changed(quote(AdvertisedTokenQuote(dataclasses.replace(BASIS, conditions_key="k2"),
                                                           Decimal("1.5"), None)))}
        self.assertEqual(len(variants), 5)


class InputDigestOrderTests(unittest.TestCase):
    def test_pf13_provider_order(self):
        frames = history()
        permuted = {name: frames[name] for name in ("quoted.stream", "other", "fictional")}
        self.assertEqual(input_digest(permuted), GOLDEN)

    def test_frame_and_row_order(self):
        frames = history()
        first, second = frames["fictional"]
        frames["fictional"] = (second, SnapshotFrame(first.snapshot, tuple(reversed(first.observations))))
        self.assertEqual(input_digest(frames), GOLDEN)

    def test_same_instants_in_another_timezone(self):
        west = timezone(timedelta(hours=-8))
        def shift(f):
            s = f.snapshot
            return SnapshotFrame(
                dataclasses.replace(s, started_at=s.started_at.astimezone(west), completed_at=s.completed_at.astimezone(west)),
                tuple(dataclasses.replace(o, observed_at=o.observed_at.astimezone(west)) for o in f.observations))
        self.assertEqual(input_digest({name: tuple(shift(f) for f in fs) for name, fs in history().items()}), GOLDEN)

    def test_ambient_decimal_context(self):
        with localcontext() as context:
            context.prec = 1
            self.assertEqual(input_digest(history()), GOLDEN)

    def test_canonical_frames_is_storage_order(self):
        late, tie_low, tie_high, early = frame(5, T0 + DAY), frame(3, T0), frame(4, T0), frame(9, T0 - DAY)
        ordered = canonical_frames("fictional", (late, tie_high, early, tie_low))
        self.assertEqual([f.snapshot.id for f in ordered], [9, 3, 4, 5])
        rows = tuple(obs(1, name, T0) for name in ("b", "a", "Z", "é", "a:free"))
        (only,) = canonical_frames("fictional", (frame(1, T0, *rows),))
        self.assertEqual([o.offering_id for o in only.observations], ["Z", "a", "a:free", "b", "é"])
        self.assertEqual([o.offering_id for o in rows], ["b", "a", "Z", "é", "a:free"])
        self.assertEqual(canonical_frames("fictional", ()), ())

    def test_inputs_are_not_mutated(self):
        frames = history()
        before = copy.deepcopy(frames)
        input_digest(frames)
        input_tree(frames)
        self.assertEqual(frames, before)


class InputDigestRejectionTests(unittest.TestCase):
    def test_structural_faults(self):
        good = frame(1, T0, obs(1, "m", T0))
        naive = datetime(2026, 11, 1, 12, 0)
        for frames, error in [
                ({"fictional": (good, good)}, ValueError),                                   # duplicate snapshot id
                ({"other": (good,)}, ValueError),                                            # frame of another provider
                ({"fictional": (frame(1, T0, obs(2, "m", T0)),)}, ValueError),               # row of another snapshot
                ({"fictional": (frame(1, T0, obs(1, "m", T0), obs(1, "m", T0)),)}, ValueError),
                ({"fictional": (frame(1, T0, obs(1, "m", naive)),)}, ValueError),
                ({"fictional": (SnapshotFrame(SnapshotRecord(1, "fictional", naive, T0, source(0)), ()),)}, ValueError),
                ({"fictional": (good, SnapshotFrame(SnapshotRecord(2, "fictional", T0, naive, source(0)), ()))}, ValueError),
                ({" ": ()}, ValueError),
                ({"fictional": [good]}, TypeError),
                ({"fictional": (SnapshotFrame(good.snapshot, list(good.observations)),)}, TypeError),
                ({"fictional": ((good.snapshot, good.observations),)}, TypeError),
                ({5: ()}, TypeError),
                ([("fictional", (good,))], TypeError),
                ({"fictional": (SnapshotFrame(dataclasses.replace(good.snapshot, id=True), ()),)}, TypeError),
                ({"fictional": (frame(1, T0, src=SourceMetadata(URL, [("contract", "x")])),)}, TypeError)]:
            for function in (input_digest, input_tree):
                with self.subTest(frames=repr(frames)[:60], function=function.__name__), self.assertRaises(error):
                    function(frames)

    def test_value_faults(self):
        for changes in (dict(input_per_million=1), dict(output_per_million="0.1"), dict(input_per_million=0.1),
                        dict(source_record={"v": 1.5}), dict(source_record={"v": {"w": [0.5]}}),
                        dict(conditions={"v": 1.5}), dict(conditions=[]), dict(source_record=None),
                        dict(advertised_quote=BASIS),
                        dict(advertised_quote=AdvertisedTokenQuote(BASIS, 1.5, None)),
                        dict(advertised_quote=AdvertisedTokenQuote(dataclasses.replace(BASIS, tier=None), None, None))):
            frames = {"fictional": (frame(1, T0, dataclasses.replace(obs(1, "m", T0), **changes)),)}
            for function in (input_digest, input_tree):
                with self.subTest(changes=repr(changes)[:60], function=function.__name__), self.assertRaises(TypeError):
                    function(frames)
        with self.assertRaises(TypeError):
            input_digest({"fictional": (frame(1, T0, src=SourceMetadata(URL, {"total_count": 0.0})),)})

    def test_evidence_must_be_json_shaped(self):
        class Color(enum.Enum):
            RED = 1
        for bad in ((1, 2), (), PreTagged(("s", "0")), PreTagged(("d", "0")), T0, Color.RED, BASIS):
            for wrapped in (bad, [bad], {"k": bad}, {"k": [{"j": [bad]}]}):
                for field in ("source_record", "conditions"):
                    frames = {"fictional": (frame(1, T0, dataclasses.replace(obs(1, "m", T0), **{field: {"v": wrapped}})),)}
                    for function in (input_digest, input_tree):
                        with self.subTest(bad=repr(bad)[:40], field=field, function=function.__name__):
                            with self.assertRaises(TypeError):
                                function(frames)
                with self.subTest(bad=repr(bad)[:40], field="metadata"), self.assertRaises(TypeError):
                    input_digest({"fictional": (frame(1, T0, src=SourceMetadata(URL, {"v": wrapped})),)})
        for good in ([1, 2], "0", Decimal("0"), 0, True, None, {}, [], {"k": [None, {"j": "x"}]}):
            input_digest(with_record({"v": good}))


FIXTURES = Path(__file__).parent / "fixtures"


def read_frames(connection, *providers):
    return {name: tuple(SnapshotFrame(snapshot, rows) for snapshot, rows in storage.get_successful_history(connection, name))
            for name in providers}


class StoredHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

    def database(self, name):
        connection = storage.open_database(os.path.join(self.directory.name, name))
        self.addCleanup(connection.close)
        return connection

    def write_openrouter(self, connection, at, text):
        count = len(openrouter.parse_catalog(text, observed_at=at, source=SourceMetadata(
            acquisition.OPENROUTER_CATALOG_URL, {"acquisition_contract": "openrouter-models-v1"})).observations)
        src = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL,
                             {"acquisition_contract": "openrouter-models-v1", "total_count": count})
        parsed = openrouter.parse_catalog(text, observed_at=at, source=src)
        self.assertTrue(parsed.accepted)
        storage.write_snapshot(connection, provider="openrouter", started_at=at, completed_at=at, source=src,
                               observations=parsed.observations)

    def write_ci_v1(self, connection, at):
        src = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
        parsed = legacy.parse_catalog((FIXTURES / "cheaper_inference_public_catalog.json").read_text(encoding="utf-8"),
                                      observed_at=at, source=src)
        self.assertTrue(parsed.accepted)
        storage.write_snapshot(connection, provider=legacy.STREAM_ID, started_at=at, completed_at=at, source=src,
                               observations=parsed.observations)

    def fill(self, connection):
        catalog = (FIXTURES / "openrouter_catalog.json").read_text(encoding="utf-8")
        self.write_openrouter(connection, T0, catalog)
        self.write_openrouter(connection, T0 + DAY, catalog)
        self.write_ci_v1(connection, T0)

    def test_same_history_in_two_databases_has_one_digest(self):
        first, second = self.database("a.sqlite"), self.database("b.sqlite")
        self.fill(first)
        self.fill(second)
        names = ("openrouter", legacy.STREAM_ID)
        one = input_digest(read_frames(first, *names))
        self.assertEqual(one, input_digest(read_frames(first, *names)))
        self.assertEqual(one, input_digest(read_frames(second, *names)))
        self.assertEqual(one, digest("mpw-input-v1", input_tree(read_frames(first, *names))))

    def test_stored_quote_and_rows_are_covered(self):
        connection = self.database("a.sqlite")
        self.fill(connection)
        frames = read_frames(connection, "openrouter", legacy.STREAM_ID)
        self.assertEqual([len(f.observations) for f in frames["openrouter"]], [5, 5])
        (ci,) = frames[legacy.STREAM_ID]
        self.assertIsNotNone(ci.observations[0].advertised_quote)
        base = input_digest(frames)
        row = ci.observations[0]
        other_quote = dataclasses.replace(row.advertised_quote, output_usd_per_million=None)
        changed = dict(frames)
        changed[legacy.STREAM_ID] = (SnapshotFrame(ci.snapshot, (dataclasses.replace(row, advertised_quote=other_quote),)),)
        self.assertNotEqual(input_digest(changed), base)

    def test_hi3_empty_snapshot_appended_through_storage(self):
        connection = self.database("a.sqlite")
        self.fill(connection)
        before = input_digest(read_frames(connection, "openrouter"))
        self.write_openrouter(connection, T0 + 2 * DAY, '{"data": []}')
        frames = read_frames(connection, "openrouter")
        self.assertEqual([len(f.observations) for f in frames["openrouter"]], [5, 5, 0])
        self.assertNotEqual(input_digest(frames), before)

    def test_stored_decimal_count_equals_the_integer_spelling(self):
        connection = self.database("a.sqlite")
        self.fill(connection)
        frames = read_frames(connection, "openrouter")
        stored = frames["openrouter"][0].snapshot.source.metadata["total_count"]
        self.assertIs(type(stored), Decimal)
        as_int = {"openrouter": tuple(
            SnapshotFrame(dataclasses.replace(f.snapshot, source=SourceMetadata(
                f.snapshot.source.location, dict(f.snapshot.source.metadata, total_count=int(stored)))), f.observations)
            for f in frames["openrouter"])}
        self.assertEqual(input_digest(as_int), input_digest(frames))

    def test_requested_provider_with_no_history(self):                           # PF-12 through storage
        connection = self.database("a.sqlite")
        self.fill(connection)
        frames = read_frames(connection, "openrouter", "never.scanned")
        self.assertEqual(frames["never.scanned"], ())
        self.assertNotEqual(input_digest(frames), input_digest(read_frames(connection, "openrouter")))


if __name__ == "__main__":
    unittest.main()
