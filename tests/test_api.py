"""Phase B units B1 and B2. B1: the envelope, the error answers, the database path, ``providers``,
``provider`` and the three commands with no supported source (interface spec sections 3, 4, 5 and 8;
ruling 94). B2: the offer row and ``price`` (sections 4 and 6)."""

import ast
import dataclasses
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from model_price_watcher import acquisition, api, storage
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.models import SourceMetadata
from model_price_watcher.offers.identity import offer_id
from model_price_watcher.offers.model import (
    IDENTITY_SCHEME, OfferKey, ProgramReferenceKind, TimeRestrictionKind, UnresolvedProgramFact,
)
from model_price_watcher.offers.values import ValueState
from model_price_watcher.providers import openrouter as openrouter_parser

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
T0_TEXT = "2026-11-01T12:00:00Z"
CI = "cheaper_inference.public.standard"
ENVELOPE_OK = {"api_version", "ok", "command", "generated_at", "data"}
ENVELOPE_ERROR = {"api_version", "ok", "command", "generated_at", "error"}
UNAVAILABLE = {"state": "unavailable", "last_successful_refresh": None, "snapshot_count": 0, "offers": None}
LOCATION = "https://openrouter.ai/api/v1/models?output_modalities=all"
PER_MILLION = {"kind": "token", "quantity": 1000000}
PAID, CHEAP, FREE = ("0.000002", "0.000006"), ("0.000001", "0.000006"), ("0", "0")


def catalog(models=(), **named):
    """An OpenRouter catalog. Each model is (prompt, completion) per token, as text, with an optional
    third item of further pricing keys. ``models`` takes ids that are not Python names."""
    return {"data": [{"id": name, "pricing": {"prompt": rates[0], "completion": rates[1], **dict(rates[2:3])}}
                     for name, rates in {**dict(models), **named}.items()]}


def rate(dimension, amount, state="known"):
    return {"dimension": dimension, "role": "list", "amount": amount, "amount_state": state, "currency": "USD",
            "unit": PER_MILLION}


def rates(prompt, completion):
    return [rate("input_tokens", prompt), rate("output_tokens", completion)]


def identity(name):
    return offer_id(OfferKey(IDENTITY_SCHEME, "openrouter", "openrouter.api", name, None))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ApiCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / "mpw.sqlite3"
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("MPW_DB", None)

    def openrouter(self, *steps, took=timedelta(0)):
        """Write one OpenRouter snapshot per (hours after T0, catalog) through the accepted parser. Each is
        observed at that time and completed ``took`` later."""
        connection = storage.open_database(self.path)
        try:
            for hours, made in steps:
                at = T0 + hours * HOUR
                source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL, {
                    "acquisition_contract": "openrouter-models-v1", "total_count": len(made["data"])})
                parsed = openrouter_parser.parse_catalog(json.dumps(made), observed_at=at, source=source)
                self.assertTrue(parsed.accepted, parsed.diagnostics)
                storage.write_snapshot(connection, provider="openrouter", started_at=at - took,
                                       completed_at=at + took, source=source, observations=parsed.observations)
        finally:
            connection.close()

    def cheaper_inference(self, *hours):
        """Write one Cheaper Inference v1 snapshot per hour after T0."""
        row = dict(id="kept", model_type="text", input_per_million="1", output_per_million="2",
                   discount_percent="0")
        source = SourceMetadata(legacy.SOURCE_URL, dict(legacy.V1_SOURCE_METADATA))
        connection = storage.open_database(self.path)
        try:
            for hour in hours:
                at = T0 + hour * HOUR
                parsed = legacy.parse_catalog(json.dumps({"models": [row]}), observed_at=at, source=source)
                self.assertTrue(parsed.accepted, parsed.diagnostics)
                storage.write_snapshot(connection, provider=legacy.STREAM_ID, started_at=at, completed_at=at,
                                       source=source, observations=parsed.observations)
        finally:
            connection.close()

    def entries(self, answer):
        self.assertTrue(answer["ok"], answer)
        return {entry["provider"]: {key: value for key, value in entry.items() if key != "provider"}
                for entry in answer["data"]["providers"]}


class EnvelopeTests(ApiCase):
    def test_a_good_answer_has_the_five_fields_and_json_types_only(self):
        answer = api.providers(self.path, now=T0)
        self.assertEqual(set(answer), ENVELOPE_OK)
        self.assertEqual((answer["api_version"], answer["ok"], answer["command"], answer["generated_at"]),
                         ("0.1", True, "providers", T0_TEXT))
        self.assertEqual(json.loads(json.dumps(answer)), answer)

    def test_an_error_has_error_and_no_data(self):
        answer = api.provider("nobody", self.path, now=T0)
        self.assertEqual(set(answer), ENVELOPE_ERROR)
        self.assertEqual((answer["api_version"], answer["ok"], answer["command"], answer["generated_at"]),
                         ("0.1", False, "provider", T0_TEXT))
        self.assertEqual(set(answer["error"]), {"code", "message", "retryable"})   # no remedy, no provider
        self.assertEqual((answer["error"]["code"], answer["error"]["retryable"]), ("invalid_argument", False))
        self.assertEqual(json.loads(json.dumps(answer)), answer)

    def test_the_command_is_the_name_of_the_function(self):
        made = {"providers": api.providers(self.path, now=T0),
                "provider": api.provider("openrouter", self.path, now=T0),
                "discounts": api.discounts(now=T0), "promos": api.promos(now=T0), "batch": api.batch(now=T0)}
        self.assertEqual({name: answer["command"] for name, answer in made.items()}, {name: name for name in made})

    def test_times_are_utc_with_z_and_a_fraction_only_when_it_is_not_zero(self):
        self.assertEqual(api.time_text(T0), T0_TEXT)
        self.assertEqual(api.time_text(T0.replace(microsecond=123456)), "2026-11-01T12:00:00.123456Z")
        self.assertEqual(api.time_text(T0.replace(microsecond=120000)), "2026-11-01T12:00:00.120000Z")
        east = timezone(timedelta(hours=5, minutes=30))
        self.assertEqual(api.time_text(datetime(2026, 11, 1, 17, 30, tzinfo=east)), T0_TEXT)
        self.assertEqual(api.batch(now=datetime(2026, 11, 1, 17, 30, tzinfo=east))["generated_at"], T0_TEXT)

    def test_without_now_the_system_clock_is_used(self):
        before = datetime.now(timezone.utc)
        text = api.batch()["generated_at"]
        after = datetime.now(timezone.utc)
        self.assertTrue(text.endswith("Z"))
        self.assertTrue(before <= datetime.fromisoformat(text.replace("Z", "+00:00")) <= after)

    def test_now_must_be_a_datetime_with_a_time_zone(self):
        for wrong in (datetime(2026, 11, 1, 12, 0), "2026-11-01T12:00:00Z", 0):
            with self.subTest(now=wrong):
                before = datetime.now(timezone.utc)
                answer = api.batch(now=wrong)
                self.assertEqual((answer["ok"], answer["error"]["code"]), (False, "invalid_argument"))
                self.assertTrue(answer["generated_at"].endswith("Z"))          # the system clock stands in
                made = datetime.fromisoformat(answer["generated_at"].replace("Z", "+00:00"))
                self.assertTrue(before <= made <= datetime.now(timezone.utc))

    def test_an_unexpected_failure_is_internal_error_without_a_traceback(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        with mock.patch.object(api, "read_offers", side_effect=RuntimeError("secret detail")):
            answer = api.providers(self.path, now=T0)
        self.assertEqual(set(answer), ENVELOPE_ERROR)
        self.assertEqual(answer["error"], {"code": "internal_error", "message": "unexpected RuntimeError",
                                           "retryable": False})
        self.assertNotIn("secret detail", json.dumps(answer))


class DatabasePathTests(ApiCase):
    def test_the_argument_comes_before_the_variable_and_the_variable_before_the_default(self):
        home = self.directory / "home"
        with mock.patch.object(Path, "home", return_value=home):
            self.assertEqual(api.database_path(), home / ".model-price-watcher" / "mpw.sqlite3")
            os.environ["MPW_DB"] = str(self.directory / "named.sqlite3")
            self.assertEqual(api.database_path(), self.directory / "named.sqlite3")
            self.assertEqual(api.database_path(self.path), self.path)
            self.assertEqual(api.database_path(str(self.path)), self.path)
            os.environ["MPW_DB"] = ""
            self.assertEqual(api.database_path(), home / ".model-price-watcher" / "mpw.sqlite3")

    def test_the_variable_names_the_database_a_query_reads(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        home = self.directory / "home"
        with mock.patch.object(Path, "home", return_value=home):
            self.assertEqual(self.entries(api.providers(now=T0))["openrouter"]["state"], "unavailable")
            os.environ["MPW_DB"] = str(self.path)
            self.assertEqual(self.entries(api.providers(now=T0))["openrouter"]["state"], "supported")
            self.assertEqual(self.entries(api.providers(self.directory / "other", now=T0))["openrouter"]["state"],
                             "unavailable")
        self.assertFalse(home.exists())


class NoDatabaseTests(ApiCase):
    def test_no_file_answers_unavailable_and_creates_nothing(self):
        self.assertEqual(self.entries(api.providers(self.path, now=T0)), {CI: UNAVAILABLE, "openrouter": UNAVAILABLE})
        self.assertEqual(api.provider("openrouter", self.path, now=T0)["data"],
                         {"provider": dict(UNAVAILABLE, provider="openrouter")})
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_a_folder_that_does_not_exist_is_no_database(self):
        answer = api.providers(self.directory / "missing" / "mpw.sqlite3", now=T0)
        self.assertEqual(self.entries(answer), {CI: UNAVAILABLE, "openrouter": UNAVAILABLE})
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_an_empty_file_is_left_empty(self):
        self.path.write_bytes(b"")
        self.assertEqual(self.entries(api.providers(self.path, now=T0)), {CI: UNAVAILABLE, "openrouter": UNAVAILABLE})
        self.assertEqual(self.path.read_bytes(), b"")
        self.assertEqual([item.name for item in self.directory.iterdir()], ["mpw.sqlite3"])

    def test_a_folder_in_the_place_of_the_file_is_no_database(self):
        self.path.mkdir()
        self.assertEqual(self.entries(api.providers(self.path, now=T0)), {CI: UNAVAILABLE, "openrouter": UNAVAILABLE})
        self.assertEqual(list(self.path.iterdir()), [])

    def test_the_file_is_first_opened_for_reading_only(self):
        storage.open_database(self.path).close()
        with mock.patch.object(api.sqlite3, "connect", wraps=api.sqlite3.connect) as connecting:
            api.providers(self.path, now=T0)
        (first, *_), options = connecting.call_args_list[0]
        self.assertTrue(first.startswith("file:") and first.endswith("?mode=ro"), first)
        self.assertEqual(options, {"uri": True})

    def test_an_initialized_database_without_snapshots_is_unavailable_and_unchanged(self):
        storage.open_database(self.path).close()
        before = digest(self.path)
        self.assertEqual(self.entries(api.providers(self.path, now=T0)), {CI: UNAVAILABLE, "openrouter": UNAVAILABLE})
        self.assertEqual(digest(self.path), before)

    def test_a_file_that_is_not_a_database_is_database_invalid(self):
        self.path.write_bytes(b"this is not a database, " * 64)
        before = digest(self.path)
        for answer in (api.providers(self.path, now=T0), api.provider(CI, self.path, now=T0)):
            self.assertEqual((answer["ok"], answer["error"]["code"], answer["error"]["retryable"]),
                             (False, "database_invalid", False))
        self.assertEqual(digest(self.path), before)

    def test_a_stored_row_the_storage_refuses_is_database_invalid(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        connection = storage.open_database(self.path)
        connection.execute("UPDATE snapshots SET completed_at = 'not a time'")
        connection.close()
        for answer in (api.providers(self.path, now=T0), api.provider("openrouter", self.path, now=T0)):
            self.assertEqual((answer["ok"], answer["error"]["code"], answer["error"]["retryable"]),
                             (False, "database_invalid", False))

    def test_a_schema_the_storage_refuses_is_database_invalid(self):
        connection = storage.open_database(self.path)
        connection.execute("CREATE TABLE extra (x)")
        connection.close()
        answer = api.providers(self.path, now=T0)
        self.assertEqual((answer["ok"], answer["error"]["code"]), (False, "database_invalid"))


class ProvidersTests(ApiCase):
    def test_openrouter_with_fresh_data_is_supported_with_its_counts(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"), b=("0", "0"), c=("0.000003", "0.000003"))),
                        (1, catalog(a=("0.000001", "0.000002"), b=("0", "0"))))
        answer = api.providers(self.path, now=T0 + 2 * HOUR)
        self.assertEqual(answer["data"], {"providers": [
            dict(UNAVAILABLE, provider=CI),
            {"provider": "openrouter", "state": "supported", "last_successful_refresh": "2026-11-01T13:00:00Z",
             "snapshot_count": 2, "offers": {"present": 2, "current": 2}}]})

    def test_the_providers_are_listed_in_one_fixed_order(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        self.cheaper_inference(0)
        self.assertEqual([entry["provider"] for entry in api.providers(self.path, now=T0)["data"]["providers"]],
                         [CI, "openrouter"])

    def test_data_is_supported_just_inside_24_hours_and_stale_from_24_hours(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"), b=("0", "0"))))
        inside = self.entries(api.providers(self.path, now=T0 + DAY - timedelta(microseconds=1)))["openrouter"]
        self.assertEqual((inside["state"], inside["offers"]), ("supported", {"present": 2, "current": 2}))
        for now in (T0 + DAY, T0 + DAY + HOUR, T0 + 40 * DAY):
            with self.subTest(now=now):
                stale = self.entries(api.providers(self.path, now=now))["openrouter"]
                self.assertEqual((stale["state"], stale["offers"], stale["last_successful_refresh"]),
                                 ("stale", {"present": 2, "current": 0}, T0_TEXT))

    def test_a_latest_snapshot_without_offers_is_supported_with_none_present(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))), (1, catalog()))
        entry = self.entries(api.providers(self.path, now=T0 + 3 * DAY))["openrouter"]
        self.assertEqual((entry["state"], entry["offers"], entry["snapshot_count"]),
                         ("supported", {"present": 0, "current": 0}, 2))

    def test_a_time_before_the_latest_snapshot_is_refused(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))), (5, catalog(a=("0.000001", "0.000002"))))
        for answer in (api.providers(self.path, now=T0 + 5 * HOUR - timedelta(microseconds=1)),
                       api.provider("openrouter", self.path, now=T0)):
            self.assertEqual(answer["error"], {"code": "time_before_data", "retryable": False,
                                               "message": "the time of the question is earlier than the latest "
                                                          "stored snapshot",
                                               "remedy": "check the computer's clock"})
        self.assertEqual(self.entries(api.providers(self.path, now=T0 + 5 * HOUR))["openrouter"]["state"], "supported")

    def test_the_last_refresh_is_the_completion_of_the_latest_snapshot(self):
        took = timedelta(minutes=10)
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))), (2, catalog(a=("0.000001", "0.000002"))), took=took)
        entry = self.entries(api.providers(self.path, now=T0 + 2 * HOUR + took))["openrouter"]
        self.assertEqual((entry["state"], entry["last_successful_refresh"]), ("supported", "2026-11-01T14:10:00Z"))
        for now in (T0 + 2 * HOUR, T0 + 2 * HOUR + took - timedelta(microseconds=1)):   # observed, not yet completed
            self.assertEqual(api.providers(self.path, now=now)["error"]["code"], "time_before_data")
        stale = self.entries(api.providers(self.path, now=T0 + 2 * HOUR + DAY))["openrouter"]   # 24 h from observed
        self.assertEqual((stale["state"], stale["last_successful_refresh"]), ("stale", "2026-11-01T14:10:00Z"))

    def test_a_query_takes_no_write_lock(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        writer = storage.open_database(self.path)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")                       # another process holds the write lock
        self.addCleanup(writer.rollback)
        self.assertEqual(self.entries(api.providers(self.path, now=T0))["openrouter"]["state"], "supported")

    def test_without_now_a_query_reads_at_the_system_clock(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))            # long before the test runs
        entry = self.entries(api.providers(self.path))["openrouter"]
        self.assertEqual((entry["state"], entry["offers"]), ("stale", {"present": 1, "current": 0}))

    def test_everything_is_read_in_one_read_transaction(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        seen, reading = [], api.read_offers

        def recording(connection, **named):
            seen.append(connection.in_transaction)
            return reading(connection, **named)

        with mock.patch.object(api, "read_offers", side_effect=recording):
            self.assertTrue(api.providers(self.path, now=T0)["ok"])
        self.assertEqual(seen, [True])

    def test_the_connection_is_closed_after_the_answer(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        opened, opening = [], storage.open_database

        def recording(path):
            opened.append(opening(path))
            return opened[-1]

        with mock.patch.object(storage, "open_database", side_effect=recording):
            good = api.providers(self.path, now=T0)
            refused = api.providers(self.path, now=T0 - HOUR)
        self.assertEqual((good["ok"], refused["error"]["code"], len(opened)), (True, "time_before_data", 2))
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")

    def test_cheaper_inference_is_evidence_only_and_its_history_is_not_interpreted(self):
        self.cheaper_inference(0, 2)
        self.openrouter((1, catalog(a=("0.000001", "0.000002"))))
        with mock.patch.object(api, "read_offers", wraps=api.read_offers) as reading:
            answer = api.providers(self.path, now=T0 + 3 * HOUR)
            alone = api.provider(CI, self.path, now=T0)        # earlier than its latest snapshot: not refused
        self.assertEqual(self.entries(answer)[CI], {"state": "evidence_only", "snapshot_count": 2, "offers": None,
                                                    "last_successful_refresh": "2026-11-01T14:00:00Z"})
        self.assertEqual(alone["data"]["provider"], dict(self.entries(answer)[CI], provider=CI))
        self.assertEqual([call.kwargs["providers"] for call in reading.call_args_list], [("openrouter",)])

    def test_provider_returns_the_entry_that_providers_lists(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        self.cheaper_inference(0)
        listed = api.providers(self.path, now=T0 + HOUR)["data"]["providers"]
        for entry in listed:
            with self.subTest(provider=entry["provider"]):
                self.assertEqual(api.provider(entry["provider"], self.path, now=T0 + HOUR)["data"], {"provider": entry})

    def test_an_unknown_provider_is_invalid_argument_and_opens_nothing(self):
        self.path.write_bytes(b"this is not a database, " * 64)
        for wrong in ("nobody", "OpenRouter", "", "openrouter ", None, 3, ("openrouter",)):
            with self.subTest(id=wrong):
                answer = api.provider(wrong, self.path, now=T0)
                self.assertEqual((answer["ok"], answer["error"]["code"]), (False, "invalid_argument"))
        self.assertIn("openrouter", api.provider("nobody", self.path, now=T0)["error"]["message"])

    def test_a_query_leaves_the_database_as_it_was(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"), b=("0", "0"))))
        self.cheaper_inference(0)
        before, names = digest(self.path), sorted(item.name for item in self.directory.iterdir())
        for now in (T0, T0 + HOUR, T0 + 2 * DAY):
            api.providers(self.path, now=now)
            api.provider("openrouter", self.path, now=now)
            api.provider(CI, self.path, now=now)
        self.assertEqual((digest(self.path), sorted(item.name for item in self.directory.iterdir())), (before, names))

    def test_the_answer_is_the_same_bytes_for_the_same_database_and_time(self):
        self.openrouter((0, catalog(b=("0", "0"), a=("0.000001", "0.000002"))))
        first, second = (json.dumps(api.providers(self.path, now=T0 + HOUR), sort_keys=True) for _ in range(2))
        self.assertEqual(first, second)


class NoSourceTests(ApiCase):
    def test_each_command_answers_no_source_for_every_provider(self):
        for name in ("discounts", "promos", "batch"):
            with self.subTest(command=name):
                answer = getattr(api, name)(now=T0)
                self.assertEqual(answer, {
                    "api_version": "0.1", "ok": True, "command": name, "generated_at": T0_TEXT,
                    "data": {"rows": [], "coverage": {
                        CI: {"state": "no_source", "last_successful_refresh": None},
                        "openrouter": {"state": "no_source", "last_successful_refresh": None}}}})

    def test_they_read_no_database_even_one_that_cannot_be_opened(self):
        self.path.write_bytes(b"this is not a database, " * 64)
        os.environ["MPW_DB"] = str(self.path)
        with mock.patch.object(api.storage, "open_database", side_effect=AssertionError("opened")), \
                mock.patch.object(api.sqlite3, "connect", side_effect=AssertionError("connected")):
            self.assertEqual([getattr(api, name)(now=T0)["ok"] for name in ("discounts", "promos", "batch")],
                             [True] * 3)

    def test_two_answers_share_no_part(self):
        first, second = api.batch(now=T0), api.batch(now=T0)
        first["data"]["coverage"]["openrouter"]["state"] = "changed"
        first["data"]["rows"].append("changed")
        self.assertEqual(second, api.batch(now=T0))
        self.assertEqual(second["data"]["rows"], [])


class PriceTests(ApiCase):
    def match(self, text, now, **named):
        answer = api.price(text, self.path, now=now, **named)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual((answer["command"], answer["data"]["kind"], answer["data"]["query"],
                          answer["data"]["suggestions"]), ("price", "match", text, None))
        return answer["data"]["offer"]

    def suggested(self, text, now=T0):
        answer = api.price(text, self.path, now=now)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual((answer["data"]["kind"], answer["data"]["query"], answer["data"]["offer"]),
                         ("suggestions", text, None))
        self.assertEqual(set(answer["data"]), {"kind", "query", "offer", "suggestions", "coverage"})
        return answer["data"]["suggestions"]

    def test_an_exact_id_gives_the_whole_row_of_a_paid_offering(self):
        self.openrouter((0, catalog(m=PAID)), (3, catalog(m=PAID)))
        answer = api.price("m", self.path, now=T0 + 4 * HOUR)
        self.assertEqual(answer, {
            "api_version": "0.1", "ok": True, "command": "price", "generated_at": "2026-11-01T16:00:00Z",
            "data": {
                "kind": "match", "query": "m", "suggestions": None,
                "coverage": {CI: {"state": "no_source", "last_successful_refresh": None},
                             "openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T15:00:00Z"}},
                "offer": {
                    "provider": "openrouter", "offering_id": "m", "offer_id": identity("m"),
                    "observed_at": "2026-11-01T15:00:00Z",
                    "source": {"snapshot_id": 2, "location": LOCATION},
                    "policy": {"id": "mpw-offers-openrouter", "version": 1},
                    "freshness": {"state": "fresh", "deadline": "2026-11-02T15:00:00Z"},
                    "status": {"current": True, "reasons": []},
                    "groups": [{"group_index": 0, "prices": rates("2", "6"), "free": None}],
                    "unresolved_programs": []}}})
        self.assertEqual(json.loads(json.dumps(answer)), answer)
        self.assertRegex(answer["data"]["offer"]["offer_id"], "^mpwo1:[0-9a-f]{64}$")

    def test_a_zero_price_is_never_shown_without_its_assurance_and_warnings(self):
        self.openrouter((0, catalog({"m:free": FREE}, p=("0", "0", ("image", "0.01")))))
        self.assertEqual(self.match("m:free", T0)["groups"], [{
            "group_index": 0, "prices": rates("0", "0"),
            "free": {"assurance": "verified", "warnings": [{"code": "usage_limit_unknown", "amount": None}],
                     "unresolved": ["$.usage_limits"], "free_since": T0_TEXT, "stated_end": None}}])
        self.assertEqual(self.match("p", T0)["groups"], [{
            "group_index": 0, "prices": rates("0", "0"),
            "free": {"assurance": "possible",
                     "warnings": [{"code": "additional_charges_unresolved", "amount": None},
                                  {"code": "usage_limit_unknown", "amount": None}],
                     "unresolved": ["$.uninterpreted[0]", "$.usage_limits"],
                     "free_since": T0_TEXT, "stated_end": None}}])

    def test_one_rate_at_zero_is_not_free(self):
        self.openrouter((0, catalog(m=("0", "0.000002"))))
        self.assertEqual(self.match("m", T0)["groups"],
                         [{"group_index": 0, "prices": rates("0", "2"), "free": None}])

    def test_amounts_are_per_million_tokens_in_plain_notation(self):
        self.openrouter((0, catalog(a=("0.0000000001", "0.00000015"), b=("1", "0.5"), c=("0.0000025", "0.00001"))))
        for name, expected in (("a", rates("0.0001", "0.15")), ("b", rates("1000000", "500000")),
                               ("c", rates("2.5", "10"))):
            with self.subTest(offering=name):
                self.assertEqual(self.match(name, T0)["groups"][0]["prices"], expected)
        for value, text in (("0", "0"), ("0.0", "0"), ("0E-7", "0"), ("-0", "0"), ("2.50", "2.5"), ("1E+1", "10"),
                            ("1E-7", "0.0000001"), ("100", "100"), ("0.15", "0.15"), ("12345.6789", "12345.6789")):
            with self.subTest(value=value):
                self.assertEqual(api.amount_text(Decimal(value)), text)

    def test_a_price_the_source_does_not_give_is_null_with_its_state(self):
        made = {"data": [{"id": "gone", "pricing": {"prompt": "0.000001"}},
                         {"id": "text", "pricing": {"prompt": "0.000001", "completion": "abc"}},
                         {"id": "null", "pricing": {"prompt": "0.000001", "completion": None}},
                         {"id": "bare"}]}
        self.openrouter((0, made))
        for name, state in (("gone", "missing"), ("text", "malformed"), ("null", "null")):
            with self.subTest(offering=name):
                self.assertEqual(self.match(name, T0)["groups"], [{
                    "group_index": 0, "free": None,
                    "prices": [rate("input_tokens", "1"), rate("output_tokens", None, state)]}])
        self.assertEqual(self.match("bare", T0)["groups"][0]["prices"],
                         [rate("input_tokens", None, "missing"), rate("output_tokens", None, "missing")])

    def test_free_since_is_the_start_of_the_free_run(self):
        self.openrouter(
            (0, catalog(kept=FREE, back=FREE, paid=FREE)),
            (12, catalog(kept=FREE, back=FREE, paid=FREE)),
            (24, catalog(kept=("0", "0", ("image", "0.01")), paid=PAID)),       # back is absent
            (48, catalog(kept=("0", "0", ("image", "0.01")), back=FREE, paid=FREE)))
        since = {name: self.match(name, T0 + 48 * HOUR)["groups"][0]["free"] for name in ("kept", "back", "paid")}
        self.assertEqual({name: block["free_since"] for name, block in since.items()},
                         {"kept": T0_TEXT,                                  # still free through a change of content
                          "back": "2026-11-03T12:00:00Z",                   # a new presence episode
                          "paid": "2026-11-03T12:00:00Z"})                  # free, paid, free again
        self.assertEqual({name: block["assurance"] for name, block in since.items()},
                         {"kept": "possible", "back": "verified", "paid": "verified"})

    def test_an_offering_that_is_not_in_the_latest_snapshot_shows_no_price(self):
        self.openrouter((0, catalog(gone=FREE, kept=PAID)), (1, catalog(gone=FREE, kept=PAID)), (5, catalog(kept=PAID)))
        row = self.match("gone", T0 + 6 * HOUR)
        self.assertEqual(row, {
            "provider": "openrouter", "offering_id": "gone", "offer_id": identity("gone"),
            "observed_at": "2026-11-01T13:00:00Z", "source": {"snapshot_id": 2, "location": LOCATION},
            "policy": {"id": "mpw-offers-openrouter", "version": 1},
            "freshness": None, "status": {"current": False, "reasons": ["absent_from_latest"]},
            "groups": None, "unresolved_programs": []})

    def test_stale_data_shows_no_price_and_says_so(self):
        self.openrouter((0, catalog(m=FREE, other=PAID)))
        fresh = api.price("m", self.path, now=T0 + DAY - timedelta(microseconds=1))["data"]
        self.assertEqual((fresh["offer"]["status"], fresh["coverage"]["openrouter"]),
                         ({"current": True, "reasons": []}, {"state": "supported", "last_successful_refresh": T0_TEXT}))
        self.assertIsNotNone(fresh["offer"]["groups"])
        for now in (T0 + DAY, T0 + 9 * DAY):
            with self.subTest(now=now):
                data = api.price("m", self.path, now=now)["data"]
                self.assertEqual((data["offer"]["groups"], data["offer"]["status"], data["offer"]["freshness"]),
                                 (None, {"current": False, "reasons": ["stale"]},
                                  {"state": "stale", "deadline": "2026-11-02T12:00:00Z"}))
                self.assertEqual(data["coverage"], {
                    CI: {"state": "no_source", "last_successful_refresh": None},
                    "openrouter": {"state": "stale", "last_successful_refresh": T0_TEXT, "remedy": "run mpw refresh"}})
                self.assertEqual(api.price("oth", self.path, now=now)["data"]["suggestions"],
                                 {"offering_ids": ["other"], "total": 1})
                self.assertEqual(api.price("oth", self.path, now=now)["data"]["coverage"], data["coverage"])

    def test_matching_keeps_case_and_suffixes(self):
        self.openrouter((0, catalog({"vendor/Model": PAID, "vendor/Model:free": FREE, "vendor/model": CHEAP})))
        self.assertEqual(self.match("vendor/Model", T0)["groups"][0]["prices"], rates("2", "6"))
        self.assertEqual(self.match("vendor/Model", T0)["offering_id"], "vendor/Model")
        self.assertEqual(self.match("vendor/model", T0)["groups"][0]["prices"], rates("1", "6"))
        self.assertEqual(self.match("vendor/Model:free", T0)["groups"][0]["free"]["assurance"], "verified")
        self.assertEqual(self.suggested("vendor/MODEL"), {"offering_ids": [], "total": 0})
        self.assertEqual(self.suggested("Model"),
                         {"offering_ids": ["vendor/Model", "vendor/Model:free"], "total": 2})
        self.assertEqual(self.suggested("odel:fre"), {"offering_ids": ["vendor/Model:free"], "total": 1})
        self.assertEqual(self.suggested(" vendor/Model"), {"offering_ids": [], "total": 0})   # the text is not trimmed

    def test_suggestions_are_distinct_ordered_and_at_most_twenty(self):
        names = {f"lab/llama-llama-{index:02d}": PAID for index in range(25)}
        self.openrouter((0, catalog(names, zebra=PAID)))
        found = self.suggested("llama")
        self.assertEqual(found, {"offering_ids": sorted(names)[:20], "total": 25})
        self.assertEqual(self.suggested("llama-2"),
                         {"offering_ids": [f"lab/llama-llama-{index}" for index in range(20, 25)], "total": 5})
        self.assertEqual(self.suggested("nothing like it"), {"offering_ids": [], "total": 0})

    def test_suggestions_are_offerings_of_the_latest_snapshot(self):
        self.openrouter((0, catalog(old_model=PAID, new_model=PAID)), (1, catalog(new_model=PAID)))
        self.assertEqual(self.suggested("model", T0 + HOUR), {"offering_ids": ["new_model"], "total": 1})
        self.assertEqual(self.match("old_model", T0 + HOUR)["status"]["reasons"], ["absent_from_latest"])

    def test_text_without_a_character_other_than_spaces_is_invalid(self):
        self.path.write_bytes(b"this is not a database, " * 64)
        for wrong in ("", " ", "    ", None, 3, b"m", ("m",)):
            with self.subTest(text=wrong):
                answer = api.price(wrong, self.path, now=T0)
                self.assertEqual((answer["ok"], answer["command"], answer["error"]["code"]),
                                 (False, "price", "invalid_argument"))

    def test_no_data_is_one_answer_and_creates_nothing(self):
        expected = {"code": "no_data", "message": "there is no OpenRouter data yet", "retryable": False,
                    "remedy": "run mpw refresh"}
        self.assertEqual(api.price("m", self.path, now=T0)["error"], expected)           # no file
        self.assertEqual(list(self.directory.iterdir()), [])
        self.path.write_bytes(b"")
        self.assertEqual(api.price("m", self.path, now=T0)["error"], expected)           # never initialized
        self.assertEqual(self.path.read_bytes(), b"")
        self.path.unlink()
        storage.open_database(self.path).close()
        self.assertEqual(api.price("m", self.path, now=T0)["error"], expected)           # no snapshot
        self.cheaper_inference(0)
        self.assertEqual(api.price("kept", self.path, now=T0)["error"], expected)        # no OpenRouter snapshot
        self.assertEqual(set(api.price("m", self.path, now=T0)), ENVELOPE_ERROR)

    def test_the_other_refusals(self):
        self.openrouter((5, catalog(m=PAID)))
        self.assertEqual(api.price("m", self.path, now=T0)["error"]["code"], "time_before_data")
        self.assertEqual(api.price("m", self.path, now="today")["error"]["code"], "invalid_argument")
        connection = storage.open_database(self.path)
        connection.execute("UPDATE snapshots SET completed_at = 'not a time'")
        connection.close()
        self.assertEqual(api.price("m", self.path, now=T0 + 5 * HOUR)["error"]["code"], "database_invalid")

    def test_an_unexpected_failure_is_internal_error(self):
        self.openrouter((0, catalog(m=PAID)))
        with mock.patch.object(api, "read_offers", side_effect=RuntimeError("secret detail")):
            answer = api.price("m", self.path, now=T0)
        self.assertEqual(answer["error"], {"code": "internal_error", "message": "unexpected RuntimeError",
                                           "retryable": False})

    def test_price_reads_openrouter_alone_in_one_read_transaction_and_changes_nothing(self):
        self.openrouter((0, catalog(m=PAID, f=FREE)))
        self.cheaper_inference(0)
        before, names = digest(self.path), sorted(item.name for item in self.directory.iterdir())
        seen, reading, opened, opening = [], api.read_offers, [], storage.open_database

        def recording(connection, **named):
            seen.append((connection.in_transaction, named["providers"]))
            return reading(connection, **named)

        def keeping(path):
            opened.append(opening(path))
            return opened[-1]

        writer = storage.open_database(self.path)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")                       # another process holds the write lock
        self.addCleanup(writer.rollback)
        with mock.patch.object(api, "read_offers", side_effect=recording), \
                mock.patch.object(storage, "open_database", side_effect=keeping):
            for text in ("m", "f", "zzz", "kept"):
                self.assertTrue(api.price(text, self.path, now=T0 + HOUR)["ok"])
            self.assertEqual(api.price("m", self.path, now=T0 - HOUR)["error"]["code"], "time_before_data")
        self.assertEqual(seen, [(True, ("openrouter",))] * 4)
        self.assertEqual(len(opened), 5)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        self.assertEqual((digest(self.path), sorted(item.name for item in self.directory.iterdir())), (before, names))

    def test_the_same_database_and_time_give_the_same_bytes(self):
        self.openrouter((0, catalog(b=FREE, a=PAID, c=CHEAP)), (1, catalog(c=PAID, a=PAID, b=FREE)))
        for text in ("a", "b", "", "zzz"):
            first, second = (json.dumps(api.price(text, self.path, now=T0 + 2 * HOUR), sort_keys=True)
                             for _ in range(2))
            self.assertEqual(first, second)

    def test_unresolved_programs_are_those_of_the_latest_occurrence(self):
        self.openrouter((0, catalog(m=PAID, other=PAID)), (1, catalog(m=CHEAP, other=CHEAP)))
        reading = api.read_offers

        def with_programs(connection, **named):
            report = reading(connection, **named)
            ids = {offer.offer_key.exact_provider_catalog_id: offer.offer_id for offer in report.offers}
            facts = (UnresolvedProgramFact(ids["m"], 0, "old-campaign", ProgramReferenceKind.CAMPAIGN),
                     UnresolvedProgramFact(ids["m"], 1, "launch-promo", ProgramReferenceKind.PROMOTION),
                     UnresolvedProgramFact(ids["m"], 1, "partner-rate", ProgramReferenceKind.PRICE_PROGRAM),
                     UnresolvedProgramFact(ids["other"], 0, "elsewhere", ProgramReferenceKind.PROMOTION),
                     UnresolvedProgramFact(ids["other"], 1, "elsewhere", ProgramReferenceKind.PROMOTION))
            return dataclasses.replace(report, unresolved_programs=tuple(sorted(
                facts, key=lambda fact: (fact.offer_id, fact.occurrence_index, fact.reference))))

        with mock.patch.object(api, "read_offers", side_effect=with_programs):
            row = self.match("m", T0 + HOUR)
        self.assertEqual(row["unresolved_programs"], [{"reference": "launch-promo", "kind": "promotion"},
                                                      {"reference": "partner-rate", "kind": "price_program"}])
        self.assertEqual(row["groups"][0]["prices"], rates("1", "6"))      # the price is still shown


    def test_a_free_assessment_belongs_to_its_own_price_group(self):
        self.openrouter((0, catalog(m=FREE)))
        reading = api.read_offers

        def moved(connection, **named):
            report = reading(connection, **named)
            (assessment,) = report.free_assessments
            elsewhere = SimpleNamespace(offer_id=assessment.offer_id, occurrence_index=0, group_index=1,
                                        assurance=assessment.assurance, warnings=(), unresolved=())
            parts = {field.name: getattr(report, field.name) for field in dataclasses.fields(report)}
            return SimpleNamespace(**dict(parts, free_assessments=(elsewhere,)), offers=report.offers)

        self.assertEqual(self.match("m", T0)["groups"][0]["free"]["assurance"], "verified")
        with mock.patch.object(api, "read_offers", side_effect=moved):
            self.assertEqual(self.match("m", T0)["groups"], [{"group_index": 0, "prices": rates("0", "0"),
                                                               "free": None}])


class RowPartsTests(unittest.TestCase):
    """Parts of the row that no OpenRouter row reaches today, tried on stand-ins with the fields read."""

    @staticmethod
    def value(held, state=ValueState.KNOWN):
        return SimpleNamespace(value=held, state=state)

    def component(self, kind="image", other=None, amount=None, currency=None, unit=None):
        missing = self.value(None, ValueState.MISSING)
        return SimpleNamespace(dimension=SimpleNamespace(kind=SimpleNamespace(value=kind), other=other),
                               commercial_role=SimpleNamespace(value="effective"),
                               amount=amount or missing, currency=currency or missing, unit=unit or missing)

    def test_a_component_keeps_every_state_and_names_another_dimension(self):
        unit = self.value(SimpleNamespace(kind="image", quantity=1))
        self.assertEqual(api._price(self.component(amount=self.value(Decimal("0.0400")), currency=self.value("EUR"),
                                                   unit=unit)),
                         {"dimension": "image", "role": "effective", "amount": "0.04", "amount_state": "known",
                          "currency": "EUR", "unit": {"kind": "image", "quantity": 1}})
        self.assertEqual(api._price(self.component("other", "seat", amount=self.value("n/a", ValueState.MALFORMED))),
                         {"dimension": "other", "dimension_other": "seat", "role": "effective", "amount": None,
                          "amount_state": "malformed", "currency": None, "unit": None})

    def group(self, kind, end=None):
        return SimpleNamespace(applicability=SimpleNamespace(
            time_restriction=SimpleNamespace(kind=kind, end=end)))

    def free(self, group, warnings=()):
        offer = SimpleNamespace(offer_id="x", occurrences=[SimpleNamespace(presence_episode=0, first_observed_at=T0)])
        view = SimpleNamespace(free_since=lambda offer, index: T0, assessments={("x", 0, 1): SimpleNamespace(
            assurance=SimpleNamespace(value="qualified"), unresolved=("$.b", "$.a"), warnings=warnings)})
        self.assertIsNone(api._free(view, offer, 0, 0, group))                # another group: no assessment
        self.assertIsNone(api._free(view, offer, 1, 1, group))                # another occurrence
        return api._free(view, offer, 0, 1, group)

    def test_a_stated_end_is_shown_only_for_a_bounded_restriction_with_a_known_end(self):
        end = datetime(2026, 12, 24, 18, 0, tzinfo=timezone(timedelta(hours=1)))
        bounded, none = TimeRestrictionKind.BOUNDED, TimeRestrictionKind.NO_DECLARED_RESTRICTION
        self.assertEqual(self.free(self.group(bounded, self.value(end)))["stated_end"], "2026-12-24T17:00:00Z")
        for group in (self.group(bounded, self.value(None, ValueState.MISSING)),
                      self.group(bounded, self.value(end, ValueState.MALFORMED)),
                      self.group(none, None), self.group(TimeRestrictionKind.RECURRING, None),
                      self.group(TimeRestrictionKind.RESTRICTION_UNRESOLVED, self.value(end))):
            with self.subTest(kind=group.applicability.time_restriction.kind):
                self.assertIsNone(self.free(group)["stated_end"])

    def row(self, current, reasons, freshness, locations=("old", "new")):
        named = lambda text: SimpleNamespace(value=text)
        groups = [SimpleNamespace(components=[self.component("input_tokens", amount=self.value(Decimal("3")))],
                                  applicability=self.group(TimeRestrictionKind.NO_DECLARED_RESTRICTION).applicability),
                  SimpleNamespace(components=[self.component("input_tokens", amount=self.value(Decimal("0"))),
                                              self.component("request", amount=self.value(Decimal("0")))],
                                  applicability=self.group(TimeRestrictionKind.NO_DECLARED_RESTRICTION).applicability)]
        evidence = [SimpleNamespace(snapshot_id=5, source_location=locations[0]),
                    SimpleNamespace(snapshot_id=7, source_location=locations[1]),
                    SimpleNamespace(snapshot_id=7, source_location=locations[1])]
        earlier = SimpleNamespace(presence_episode=0, first_observed_at=T0)
        latest = SimpleNamespace(presence_episode=1, first_snapshot_id=5, last_snapshot_id=7,
                                 first_observed_at=T0 + HOUR, last_observed_at=T0 + 2 * HOUR, evidence=evidence,
                                 state=SimpleNamespace(price_groups=groups))
        offer = SimpleNamespace(offer_id="x", occurrences=[earlier, latest],
                                offer_key=SimpleNamespace(exact_provider_catalog_id="Vendor/X:free"))
        assessment = SimpleNamespace(assurance=named("qualified"), unresolved=(), warnings=())
        view = SimpleNamespace(
            evaluations={"x": SimpleNamespace(freshness=freshness, status=SimpleNamespace(
                current=current, all_reasons=[named(reason) for reason in reasons]))},
            policies={5: SimpleNamespace(policy_id="older", version=1),
                      7: SimpleNamespace(policy_id="newer", version=3)},
            assessments={("x", 1, 1): assessment, ("x", 0, 0): assessment},
            free_since=lambda offer, index: offer.occurrences[index].first_observed_at,
            report=SimpleNamespace(unresolved_programs=()))
        return api._offer_row(view, offer)

    def test_a_row_is_about_the_latest_occurrence_and_every_group_of_it(self):
        row = self.row(True, (), SimpleNamespace(state=SimpleNamespace(value="unverifiable"), deadline=None))
        self.assertEqual({key: value for key, value in row.items() if key != "groups"}, {
            "provider": "openrouter", "offering_id": "Vendor/X:free", "offer_id": "x",
            "observed_at": "2026-11-01T14:00:00Z", "source": {"snapshot_id": 7, "location": "new"},
            "policy": {"id": "newer", "version": 3}, "freshness": {"state": "unverifiable", "deadline": None},
            "status": {"current": True, "reasons": []}, "unresolved_programs": []})
        self.assertEqual([(group["group_index"], len(group["prices"]), group["free"] and group["free"]["free_since"])
                          for group in row["groups"]], [(0, 1, None), (1, 2, "2026-11-01T13:00:00Z")])

    def test_a_row_that_is_not_current_gives_every_reason_and_no_group(self):
        row = self.row(False, ("stale", "expired"), SimpleNamespace(state=SimpleNamespace(value="stale"),
                                                                    deadline=T0 + DAY))
        self.assertEqual((row["groups"], row["status"], row["freshness"]),
                         (None, {"current": False, "reasons": ["stale", "expired"]},
                          {"state": "stale", "deadline": "2026-11-02T12:00:00Z"}))

    def test_two_source_locations_for_one_snapshot_are_not_guessed_between(self):
        view = SimpleNamespace(evaluations={"x": None}, policies={}, assessments={}, report=None)
        occurrence = SimpleNamespace(last_snapshot_id=7, evidence=[
            SimpleNamespace(snapshot_id=7, source_location="one"),
            SimpleNamespace(snapshot_id=7, source_location="two")])
        with self.assertRaises(ValueError):
            api._offer_row(view, SimpleNamespace(offer_id="x", occurrences=[occurrence]))

    def test_a_known_charge_keeps_its_amount_and_the_lists_keep_their_order(self):
        warnings = (SimpleNamespace(code=SimpleNamespace(value="known_additional_charge"), amount=Decimal("0.0100")),
                    SimpleNamespace(code=SimpleNamespace(value="temporary_free"), amount=None))
        block = self.free(self.group(TimeRestrictionKind.NO_DECLARED_RESTRICTION), warnings)
        self.assertEqual(block, {"assurance": "qualified", "unresolved": ["$.b", "$.a"], "free_since": T0_TEXT,
                                 "stated_end": None,
                                 "warnings": [{"code": "known_additional_charge", "amount": "0.01"},
                                              {"code": "temporary_free", "amount": None}]})
        self.assertIs(type(block["unresolved"]), list)


class BoundaryTests(unittest.TestCase):
    SOURCE = Path(api.__file__)

    def imports(self):
        found = set()
        for node in ast.walk(ast.parse(self.SOURCE.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                found.update(f"{node.module}:{alias.name}" for alias in node.names)
        return found

    def test_the_module_imports_what_the_units_need_and_nothing_else(self):
        self.assertEqual(self.imports(), {
            "__future__:annotations", "os", "sqlite3", "contextlib:contextmanager", "datetime:datetime",
            "datetime:timezone", "decimal:Decimal", "pathlib:Path",
            "model_price_watcher:storage",
            "model_price_watcher.offers.interpret:read_offers",
            "model_price_watcher.offers.model:FreshnessState", "model_price_watcher.offers.model:Presence",
            "model_price_watcher.offers.model:TimeRestrictionKind",
            "model_price_watcher.offers.values:ValueState",
            "model_price_watcher.providers.cheaper_inference:STREAM_ID"})

    def test_no_network_module_and_no_write_to_storage(self):
        tree = ast.parse(self.SOURCE.read_text(encoding="utf-8"))
        names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)} \
            | {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"write_snapshot", "scan_openrouter", "run_scan", "HttpsTransport", "transport",
                                  "acquisition", "commit", "executescript"})

    def test_the_known_providers_are_the_two_stored_streams(self):
        self.assertEqual(api.KNOWN_PROVIDERS, (legacy.STREAM_ID, "openrouter"))
        self.assertEqual(api.KNOWN_PROVIDERS, tuple(sorted(api.KNOWN_PROVIDERS)))
        self.assertEqual(api.API_VERSION, "0.1")


if __name__ == "__main__":
    unittest.main()
