"""Phase B units B1 to B4. B1: the envelope, the error answers, the database path, ``providers``,
``provider`` and the three commands with no supported source (interface spec sections 3, 4, 5 and 8;
ruling 94). B2: the offer row and ``price`` (sections 4 and 6). B3: ``free`` and the free runs that
ended (sections 4 and 7.1). B4: ``deals`` (sections 4 and 7.2)."""

import ast
import dataclasses
import hashlib
import itertools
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
from model_price_watcher.offers import interpret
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
EXTRA = ("0", "0", ("image", "0.01"))                      # zero rates and a further pricing key: possibly free
UNKNOWN_LIMIT = {"code": "usage_limit_unknown", "amount": None}
PAID_EXTRA = ("0.000002", "0.000006", ("image", "0.01"))   # paid, with the same further pricing key
NOTHING_HELD_BACK = {"candidates": 0, "decrease_not_recent": 0, "free_usage_limit_unknown": 0}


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

    def openrouter(self, *steps, took=timedelta(0), miscount=0):
        """Write one OpenRouter snapshot per (hours after T0, catalog) through the accepted parser. Each is
        observed at that time, started ``took`` earlier and completed ``took`` later. ``miscount`` is added
        to the stated total count: a snapshot whose count is wrong cannot be interpreted."""
        connection = storage.open_database(self.path)
        try:
            for hours, made in steps:
                at = T0 + hours * HOUR
                source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL, {
                    "acquisition_contract": "openrouter-models-v1", "total_count": len(made["data"]) + miscount})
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

    def every_query(self, now=T0):
        return {"providers": api.providers(self.path, now=now),
                "provider": api.provider("openrouter", self.path, now=now),
                "price": api.price("a", self.path, now=now), "free": api.free(self.path, now=now),
                "deals": api.deals(self.path, now=now)}

    def test_a_query_opens_the_file_once_for_reading_only_and_never_through_the_opener_that_initializes(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        with mock.patch.object(api.sqlite3, "connect", wraps=api.sqlite3.connect) as connecting, \
                mock.patch.object(storage, "open_database", side_effect=AssertionError("the opener that initializes")):
            answers = self.every_query()
        self.assertEqual([answer["ok"] for answer in answers.values()], [True] * 5)
        files = [call for call in connecting.call_args_list if call.args[0] != ":memory:"]
        self.assertEqual(len(files), 5)                           # one connection for each query
        for call in files:
            self.assertTrue(call.args[0].startswith("file:") and call.args[0].endswith("?mode=ro"), call.args[0])
            self.assertEqual(call.kwargs, {"uri": True, "isolation_level": None})

    def test_queries_release_the_snapshot_before_interpreting(self):
        self.openrouter((0, catalog(a=PAID)))
        self.cheaper_inference(0)
        reading, evaluate = interpret.get_successful_history, interpret.interpret_frames
        connections, states = [], []

        def history(connection, provider):
            connections.append(connection)
            states.append(connection.in_transaction)
            return reading(connection, provider)

        def interpreting(frames, *, now):
            states.append(connections[-1].in_transaction)
            return evaluate(frames, now=now)

        os.environ["MPW_WATCHLIST"] = str(self.directory / "watchlist.json")
        with mock.patch.object(interpret, "get_successful_history", side_effect=history), \
                mock.patch.object(interpret, "interpret_frames", side_effect=interpreting):
            answers = self.every_query()
            answers["empty"] = api.watchlist_check(self.path, now=T0)
            self.assertTrue(api.watchlist_add("a", self.path, now=T0)["ok"])
            answers["watched"] = api.watchlist_check(self.path, now=T0)
            answers["filtered"] = api.deals(self.path, now=T0, watchlist_only=True)
        for answer in answers.values():
            self.assertTrue(answer["ok"], answer)
        self.assertEqual(states, [True, False] * len(answers))

    def test_nothing_can_be_written_through_the_connection_of_a_query(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        before, refused, reading = digest(self.path), [], api.read_offers

        def writing(connection, **named):
            for statement in ("CREATE TABLE extra (x)", "DELETE FROM snapshots", "PRAGMA user_version = 7"):
                try:
                    connection.execute(statement)
                except sqlite3.OperationalError as failure:
                    refused.append(str(failure))
            return reading(connection, **named)

        with mock.patch.object(api, "read_offers", side_effect=writing):
            answers = self.every_query()
        self.assertEqual([answer["ok"] for answer in answers.values()], [True] * 5)
        self.assertEqual(refused, ["attempt to write a readonly database"] * 15)
        self.assertEqual(digest(self.path), before)

    def test_a_file_that_goes_away_or_is_emptied_after_the_first_look_is_not_created_or_initialized(self):
        """The race the integrity check of December 13, 2026 found: between seeing the file and opening it,
        another process removes it or puts an empty file in its place."""
        connecting = api.sqlite3.connect
        for emptied in (False, True):
            with self.subTest(emptied=emptied):
                self.path.unlink(missing_ok=True)
                self.openrouter((0, catalog(a=("0.000001", "0.000002"))))

                def changed_first(*given, **named):
                    if given[0] != ":memory:":
                        self.path.unlink()
                        if emptied:
                            self.path.write_bytes(b"")
                    return connecting(*given, **named)

                with mock.patch.object(api.sqlite3, "connect", side_effect=changed_first):
                    answers = self.every_query()
                    self.assertEqual([answers[name]["error"]["code"] for name in ("price", "free", "deals")],
                                     ["no_data"] * 3)
                    self.assertEqual(self.entries(answers["providers"]), {CI: UNAVAILABLE, "openrouter": UNAVAILABLE})
                    self.assertEqual(answers["provider"]["data"]["provider"]["state"], "unavailable")
                if emptied:
                    self.assertEqual(self.path.read_bytes(), b"")
                    self.path.unlink()
                self.assertEqual(list(self.directory.iterdir()), [])

    def test_a_schema_version_that_is_not_the_supported_one_is_database_invalid_and_unchanged(self):
        for version in (1, 3, 99):
            with self.subTest(version=version):
                self.path.unlink(missing_ok=True)
                self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
                connection = sqlite3.connect(self.path)
                connection.execute(f"PRAGMA user_version = {version}")
                connection.close()
                before = digest(self.path)
                self.assertEqual([answer["error"]["code"] for answer in self.every_query().values()],
                                 ["database_invalid"] * 5)
                self.assertEqual(digest(self.path), before)

    def test_the_first_schema_is_refused_whatever_version_the_file_states(self):
        for version in (1, 3):
            with self.subTest(version=version):
                self.path.unlink(missing_ok=True)
                connection = sqlite3.connect(self.path)
                for statement in storage._SCHEMA_STATEMENTS:           # the schema of version 1
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {version}")
                connection.close()
                before = digest(self.path)
                self.assertEqual([answer["error"]["code"] for answer in self.every_query().values()],
                                 ["database_invalid"] * 5)
                self.assertEqual(digest(self.path), before)

    def test_the_connection_is_closed_when_there_is_no_database_to_read(self):
        made, connecting = [], api.sqlite3.connect

        def keeping(*given, **named):
            made.append((given[0], connecting(*given, **named)))
            return made[-1][1]

        self.path.write_bytes(b"")                                           # never initialized
        with mock.patch.object(api.sqlite3, "connect", side_effect=keeping):
            self.assertEqual(self.every_query()["price"]["error"]["code"], "no_data")
        self.path.write_bytes(b"this is not a database, " * 64)              # cannot be opened
        with mock.patch.object(api.sqlite3, "connect", side_effect=keeping):
            self.assertEqual(self.every_query()["price"]["error"]["code"], "database_invalid")
        self.path.unlink()
        connection = storage.open_database(self.path)
        connection.execute("CREATE TABLE extra (x)")                         # a schema the storage refuses
        connection.close()
        with mock.patch.object(api.sqlite3, "connect", side_effect=keeping):
            self.assertEqual(self.every_query()["price"]["error"]["code"], "database_invalid")
        files = [connection for name, connection in made if name != ":memory:"]
        self.assertEqual(len(files), 15)
        for connection in files:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")

    def test_the_schema_is_checked_as_the_storage_checks_it_with_foreign_keys_on(self):
        self.openrouter((0, catalog(a=("0.000001", "0.000002"))))
        seen, reading, checking = [], api.read_offers, storage._verify_schema

        def recording(connection, **named):
            seen.append((connection.execute("PRAGMA foreign_keys").fetchone()[0], connection.row_factory))
            return reading(connection, **named)

        with mock.patch.object(api, "read_offers", side_effect=recording), \
                mock.patch.object(storage, "_verify_schema", wraps=checking) as checked:
            self.assertTrue(api.providers(self.path, now=T0)["ok"])
        self.assertEqual(seen, [(1, sqlite3.Row)])
        self.assertEqual([call.args[1] for call in checked.call_args_list], [storage.SCHEMA_VERSION])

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

    def test_later_provider_metadata_survives_a_refresh_during_interpretation(self):
        self.openrouter((0, catalog(a=PAID)))
        self.cheaper_inference(0)
        os.environ["MPW_WATCHLIST"] = str(self.directory / "watchlist.json")
        now, evaluate = T0 + 3 * HOUR, interpret.interpret_frames
        # Exercise a provider after OpenRouter without adding a fictional provider.
        with mock.patch.object(api, "KNOWN_PROVIDERS", ("openrouter", CI)):
            for hour, query in enumerate((api.providers, api.watchlist_check), start=1):
                with self.subTest(query=query.__name__):
                    before = query(self.path, now=now)
                    self.assertTrue(before["ok"], before)

                    def overlapping(frames, *, now):
                        self.cheaper_inference(hour)
                        return evaluate(frames, now=now)

                    with mock.patch.object(interpret, "interpret_frames", side_effect=overlapping):
                        self.assertEqual(query(self.path, now=now), before)
                    after = query(self.path, now=now)
                    self.assertTrue(after["ok"], after)
                    entry = self.entries(after)[CI] if query is api.providers else after["data"]["coverage"][CI]
                    self.assertEqual(entry["last_successful_refresh"], f"2026-11-01T{12 + hour}:00:00Z")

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
        opened, opening = [], api._open_existing

        def recording(path):
            opened.append(opening(path))
            return opened[-1]

        with mock.patch.object(api, "_open_existing", side_effect=recording):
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
        seen, reading, opened, opening = [], api.read_offers, [], api._open_existing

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
                mock.patch.object(api, "_open_existing", side_effect=keeping):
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


class FreeTests(ApiCase):
    def data(self, now, **named):
        answer = api.free(self.path, now=now, **named)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["command"], "free")
        self.assertEqual(set(answer["data"]), {"rows", "ended", "not_listed", "coverage"})
        return answer["data"]

    def ended(self, now):
        return [{key: value for key, value in row.items() if key not in ("provider", "offer_id")}
                for row in self.data(now)["ended"]]

    def listed(self, now):
        return [row["offering_id"] for row in self.data(now)["rows"]]

    def test_the_whole_answer(self):
        self.openrouter((0, catalog(kept=FREE, went=FREE, paid=PAID)), (2, catalog(kept=FREE, went=CHEAP, paid=PAID)))
        answer = api.free(self.path, now=T0 + 3 * HOUR)
        self.assertEqual(answer, {
            "api_version": "0.1", "ok": True, "command": "free", "generated_at": "2026-11-01T15:00:00Z",
            "data": {
                "rows": [{
                    "provider": "openrouter", "offering_id": "kept", "offer_id": identity("kept"),
                    "observed_at": "2026-11-01T14:00:00Z",
                    "source": {"snapshot_id": 2, "location": LOCATION},
                    "policy": {"id": "mpw-offers-openrouter", "version": 1},
                    "freshness": {"state": "fresh", "deadline": "2026-11-02T14:00:00Z"},
                    "status": {"current": True, "reasons": []},
                    "groups": [{"group_index": 0, "prices": rates("0", "0"),
                                "free": {"assurance": "verified", "warnings": [UNKNOWN_LIMIT],
                                         "unresolved": ["$.usage_limits"], "free_since": T0_TEXT,
                                         "stated_end": None}}],
                    "unresolved_programs": []}],
                "ended": [{
                    "provider": "openrouter", "offering_id": "went", "offer_id": identity("went"),
                    "reason": "no_longer_free", "free_since": T0_TEXT,
                    "last_free_at": T0_TEXT, "last_free_snapshot_id": 1,
                    "ended_at": "2026-11-01T14:00:00Z", "ended_snapshot_id": 2}],
                "not_listed": {"not_applicable_now": 0},
                "coverage": {CI: {"state": "no_source", "last_successful_refresh": None},
                             "openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T14:00:00Z"}}}})
        self.assertEqual(json.loads(json.dumps(answer)), answer)

    def test_every_free_offer_is_listed_at_any_assurance_with_every_warning_in_its_row(self):
        self.openrouter((0, catalog({"z:free": FREE}, maybe=EXTRA, half=("0", "0.000002"), paid=PAID, a=FREE)))
        data = self.data(T0)
        self.assertEqual([row["offering_id"] for row in data["rows"]], ["a", "maybe", "z:free"])
        blocks = {row["offering_id"]: row["groups"][0]["free"] for row in data["rows"]}
        self.assertEqual(blocks["a"], {"assurance": "verified", "warnings": [UNKNOWN_LIMIT],
                                       "unresolved": ["$.usage_limits"], "free_since": T0_TEXT, "stated_end": None})
        self.assertEqual(blocks["maybe"], {
            "assurance": "possible",
            "warnings": [{"code": "additional_charges_unresolved", "amount": None}, UNKNOWN_LIMIT],
            "unresolved": ["$.uninterpreted[0]", "$.usage_limits"], "free_since": T0_TEXT, "stated_end": None})
        self.assertEqual((data["ended"], data["not_listed"]), ([], {"not_applicable_now": 0}))
        for row in data["rows"]:
            self.assertEqual(row, api.price(row["offering_id"], self.path, now=T0)["data"]["offer"])

    def test_a_row_is_the_row_price_gives(self):
        self.openrouter((0, catalog(m=FREE)), (5, catalog(m=EXTRA)), (9, catalog(m=EXTRA)))
        now = T0 + 10 * HOUR
        (row,) = self.data(now)["rows"]
        self.assertEqual(row, api.price("m", self.path, now=now)["data"]["offer"])
        self.assertEqual((row["observed_at"], row["source"]["snapshot_id"], row["groups"][0]["free"]["free_since"]),
                         ("2026-11-01T21:00:00Z", 3, T0_TEXT))

    def test_a_run_that_ended_says_how_and_when(self):
        self.openrouter((0, catalog(costs=FREE, gone=FREE, lost=FREE, kept=PAID)),
                        (1, catalog(costs=FREE, gone=FREE, lost=FREE, kept=PAID)),
                        (2, catalog(costs=PAID, lost=FREE, kept=PAID)),                    # gone is absent
                        (3, catalog(costs=PAID, lost=FREE, kept=PAID)))
        self.openrouter((4, catalog(costs=PAID, lost=FREE, kept=PAID)), miscount=1)        # cannot be interpreted
        self.assertEqual(self.ended(T0 + 5 * HOUR), [
            {"offering_id": "costs", "reason": "no_longer_free", "free_since": T0_TEXT,
             "last_free_at": "2026-11-01T13:00:00Z", "last_free_snapshot_id": 2,
             "ended_at": "2026-11-01T14:00:00Z", "ended_snapshot_id": 3},
            {"offering_id": "gone", "reason": "absent", "free_since": T0_TEXT,
             "last_free_at": "2026-11-01T13:00:00Z", "last_free_snapshot_id": 2,
             "ended_at": "2026-11-01T14:00:00Z", "ended_snapshot_id": 3},
            {"offering_id": "lost", "reason": "not_readable", "free_since": T0_TEXT,
             "last_free_at": "2026-11-01T15:00:00Z", "last_free_snapshot_id": 4,
             "ended_at": "2026-11-01T16:00:00Z", "ended_snapshot_id": 5}])
        self.assertEqual(self.listed(T0 + 5 * HOUR), [])

    def test_an_ended_row_carries_the_offer_and_no_price(self):
        self.openrouter((0, catalog(m=FREE)), (1, catalog(m=PAID)))
        (row,) = self.data(T0 + HOUR)["ended"]
        self.assertEqual(list(row), ["provider", "offering_id", "offer_id", "reason", "free_since", "last_free_at",
                                     "last_free_snapshot_id", "ended_at", "ended_snapshot_id"])
        self.assertEqual((row["provider"], row["offer_id"]), ("openrouter", identity("m")))

    def test_free_then_absent_then_free_again_is_an_ended_run_and_a_new_one(self):
        self.openrouter((0, catalog(m=FREE, kept=PAID)), (1, catalog(kept=PAID)), (2, catalog(kept=PAID)),
                        (6, catalog(m=FREE, kept=PAID)))
        now = T0 + 7 * HOUR
        self.assertEqual(self.ended(now), [
            {"offering_id": "m", "reason": "absent", "free_since": T0_TEXT, "last_free_at": T0_TEXT,
             "last_free_snapshot_id": 1, "ended_at": "2026-11-01T13:00:00Z", "ended_snapshot_id": 2}])
        (row,) = self.data(now)["rows"]
        self.assertEqual((row["offering_id"], row["groups"][0]["free"]["free_since"]), ("m", "2026-11-01T18:00:00Z"))

    def test_free_then_paid_then_absent_ended_when_it_was_first_seen_paid(self):
        self.openrouter((0, catalog(m=FREE, kept=PAID)), (1, catalog(m=PAID, kept=PAID)),
                        (2, catalog(m=PAID, kept=PAID)), (3, catalog(kept=PAID)))
        self.assertEqual(self.ended(T0 + 4 * HOUR), [
            {"offering_id": "m", "reason": "no_longer_free", "free_since": T0_TEXT, "last_free_at": T0_TEXT,
             "last_free_snapshot_id": 1, "ended_at": "2026-11-01T13:00:00Z", "ended_snapshot_id": 2}])
        self.assertEqual(self.listed(T0 + 4 * HOUR), [])

    def test_a_run_goes_on_through_a_change_of_content_that_is_still_free(self):
        self.openrouter((0, catalog(m=FREE)), (1, catalog(m=EXTRA)), (2, catalog(m=FREE)), (3, catalog(m=FREE)))
        self.assertEqual((self.ended(T0 + 3 * HOUR), self.listed(T0 + 3 * HOUR)), ([], ["m"]))
        self.openrouter((4, catalog(m=PAID)))
        self.assertEqual(self.ended(T0 + 4 * HOUR), [
            {"offering_id": "m", "reason": "no_longer_free", "free_since": T0_TEXT,
             "last_free_at": "2026-11-01T15:00:00Z", "last_free_snapshot_id": 4,
             "ended_at": "2026-11-01T16:00:00Z", "ended_snapshot_id": 5}])

    def test_one_offer_can_have_more_than_one_ended_run_in_snapshot_order(self):
        self.openrouter((0, catalog(b=FREE, a=FREE)), (1, catalog(b=PAID, a=FREE)), (2, catalog(b=FREE, a=FREE)),
                        (3, catalog(a=FREE)), (4, catalog(b=FREE, a=PAID)), (5, catalog(b=CHEAP, a=PAID)))
        self.assertEqual([(row["offering_id"], row["reason"], row["free_since"][11:13], row["last_free_snapshot_id"],
                           row["ended_snapshot_id"]) for row in self.ended(T0 + 5 * HOUR)],
                         [("a", "no_longer_free", "12", 4, 5), ("b", "no_longer_free", "12", 1, 2),
                          ("b", "absent", "14", 3, 4), ("b", "no_longer_free", "16", 5, 6)])
        self.assertEqual(self.listed(T0 + 5 * HOUR), [])

    def test_the_ended_runs_of_one_offer_are_ordered_by_snapshot_id_as_the_spec_says(self):
        for hours, made in ((15, catalog(m=PAID)), (10, catalog(m=FREE)), (5, catalog(m=PAID)), (0, catalog(m=FREE))):
            self.openrouter((hours, made))                       # stored latest first: ids run against time
        self.assertEqual([(row["ended_snapshot_id"], row["ended_at"], row["last_free_snapshot_id"])
                          for row in self.ended(T0 + 15 * HOUR)],
                         [(1, "2026-11-02T03:00:00Z", 2), (3, "2026-11-01T17:00:00Z", 4)])

    def test_a_snapshot_that_cannot_be_interpreted_ends_every_run_at_that_snapshot(self):
        self.openrouter((0, catalog(m=FREE, n=EXTRA, kept=PAID)))
        self.openrouter((3, catalog(m=FREE, n=EXTRA, kept=PAID)), miscount=2)
        data = self.data(T0 + 4 * HOUR)
        self.assertEqual([(row["offering_id"], row["reason"], row["last_free_snapshot_id"], row["ended_at"],
                           row["ended_snapshot_id"]) for row in data["ended"]],
                         [("m", "not_readable", 1, "2026-11-01T15:00:00Z", 2),
                          ("n", "not_readable", 1, "2026-11-01T15:00:00Z", 2)])
        self.assertEqual((data["rows"], data["coverage"]["openrouter"]),
                         ([], {"state": "supported", "last_successful_refresh": "2026-11-01T15:00:00Z"}))
        self.openrouter((5, catalog(m=FREE, n=PAID, kept=PAID)))                 # read again: m starts a new run
        data = self.data(T0 + 6 * HOUR)
        self.assertEqual([row["offering_id"] for row in data["ended"]], ["m", "n"])
        self.assertEqual([(row["offering_id"], row["groups"][0]["free"]["free_since"]) for row in data["rows"]],
                         [("m", "2026-11-01T17:00:00Z")])

    def test_a_stored_row_that_cannot_be_interpreted_ends_the_run_of_its_own_offer(self):
        self.openrouter((0, catalog(m=FREE, other=FREE)), (1, catalog(m=FREE, other=FREE)),
                        (2, catalog(m=FREE, other=FREE)))
        connection = sqlite3.connect(self.path)
        connection.execute("UPDATE observations SET input_per_million = '5e-1' "
                           "WHERE snapshot_id = 2 AND offering_id = 'm'")           # no longer what the source says
        connection.commit()
        connection.close()
        self.assertEqual(self.ended(T0 + 2 * HOUR), [
            {"offering_id": "m", "reason": "not_readable", "free_since": T0_TEXT, "last_free_at": T0_TEXT,
             "last_free_snapshot_id": 1, "ended_at": "2026-11-01T13:00:00Z", "ended_snapshot_id": 2}])
        self.assertEqual([(row["offering_id"], row["groups"][0]["free"]["free_since"])
                          for row in self.data(T0 + 2 * HOUR)["rows"]],
                         [("m", "2026-11-01T14:00:00Z"), ("other", T0_TEXT)])

    def test_a_reset_of_time_order_does_not_end_a_run_that_is_still_free(self):
        self.openrouter((0, catalog(still=FREE, costs=FREE)))
        self.openrouter((2, catalog(still=FREE, costs=PAID)), took=3 * HOUR)       # started before the first ended
        now = T0 + 5 * HOUR
        self.assertEqual(self.ended(now), [
            {"offering_id": "costs", "reason": "no_longer_free", "free_since": T0_TEXT, "last_free_at": T0_TEXT,
             "last_free_snapshot_id": 1, "ended_at": "2026-11-01T14:00:00Z", "ended_snapshot_id": 2}])
        (row,) = self.data(now)["rows"]
        self.assertEqual((row["offering_id"], row["groups"][0]["free"]["free_since"]), ("still", T0_TEXT))
        connection = storage.open_database(self.path)
        try:
            report = api.read_offers(connection, providers=("openrouter",), now=now)
        finally:
            connection.close()
        self.assertEqual({offer.offer_key.exact_provider_catalog_id: [item.close_reason.value
                                                                      for item in offer.occurrences]
                          for offer in report.offers},
                         {"still": ["time_order_reset", "open"], "costs": ["time_order_reset", "open"]})

    def test_an_absence_ends_at_the_completion_of_the_first_snapshot_without_the_offer(self):
        self.openrouter((0, catalog(m=FREE, kept=PAID)))
        self.openrouter((10, catalog(kept=PAID)), took=2 * HOUR)                    # observed 22:00, completed 00:00
        self.openrouter((20, catalog(kept=PAID)))
        self.assertEqual(self.ended(T0 + 20 * HOUR), [
            {"offering_id": "m", "reason": "absent", "free_since": T0_TEXT, "last_free_at": T0_TEXT,
             "last_free_snapshot_id": 1, "ended_at": "2026-11-02T00:00:00Z", "ended_snapshot_id": 2}])

    def test_an_ended_run_is_listed_for_thirty_days(self):
        self.openrouter((0, catalog(costs=FREE, gone=FREE, kept=PAID)), (1, catalog(costs=PAID, kept=PAID)),
                        (30 * 24 - 2, catalog(costs=PAID, kept=PAID)))
        ended_at = T0 + HOUR
        for now, expected in ((ended_at + 30 * DAY - timedelta(minutes=1), ["costs", "gone"]),
                              (ended_at + 30 * DAY - timedelta(microseconds=1), ["costs", "gone"]),
                              (ended_at + 30 * DAY, []),
                              (ended_at + 30 * DAY + HOUR, [])):
            with self.subTest(now=now):
                data = self.data(now)
                self.assertEqual([row["offering_id"] for row in data["ended"]], expected)
                self.assertEqual(data["coverage"]["openrouter"]["state"], "supported")

    def test_each_run_is_dated_by_its_own_end(self):
        self.openrouter((0, catalog(old=FREE, new=FREE, kept=PAID)), (1, catalog(new=FREE, kept=PAID)),
                        (30 * 24, catalog(kept=PAID)))
        self.assertEqual([(row["offering_id"], row["ended_snapshot_id"]) for row in self.ended(T0 + 30 * DAY)],
                         [("new", 3), ("old", 2)])
        self.assertEqual([(row["offering_id"], row["ended_snapshot_id"])
                          for row in self.ended(T0 + 30 * DAY + HOUR)], [("new", 3)])

    def test_stale_data_gives_empty_lists_and_says_so(self):
        self.openrouter((0, catalog(m=FREE, went=FREE, kept=PAID)), (1, catalog(m=FREE, kept=PAID)))
        fresh = self.data(T0 + HOUR + DAY - timedelta(microseconds=1))
        self.assertEqual(([row["offering_id"] for row in fresh["rows"]],
                          [row["offering_id"] for row in fresh["ended"]], fresh["coverage"]["openrouter"]),
                         (["m"], ["went"], {"state": "supported", "last_successful_refresh": "2026-11-01T13:00:00Z"}))
        for now in (T0 + HOUR + DAY, T0 + 9 * DAY):
            with self.subTest(now=now):
                self.assertEqual(self.data(now), {
                    "rows": [], "ended": [], "not_listed": {"not_applicable_now": 0},
                    "coverage": {CI: {"state": "no_source", "last_successful_refresh": None},
                                 "openrouter": {"state": "stale", "last_successful_refresh": "2026-11-01T13:00:00Z",
                                                "remedy": "run mpw refresh"}}})

    def test_no_free_offer_is_an_answer_with_empty_lists(self):
        self.openrouter((0, catalog(m=PAID, half=("0", "0.000002"))))
        data = self.data(T0)
        self.assertEqual((data["rows"], data["ended"], data["not_listed"]), ([], [], {"not_applicable_now": 0}))

    def test_no_data_is_one_answer_and_creates_nothing(self):
        expected = {"code": "no_data", "message": "there is no OpenRouter data yet", "retryable": False,
                    "remedy": "run mpw refresh"}
        self.assertEqual(api.free(self.path, now=T0)["error"], expected)                 # no file
        self.assertEqual(list(self.directory.iterdir()), [])
        self.path.write_bytes(b"")
        self.assertEqual(api.free(self.path, now=T0)["error"], expected)                 # never initialized
        self.assertEqual(self.path.read_bytes(), b"")
        self.path.unlink()
        storage.open_database(self.path).close()
        self.assertEqual(api.free(self.path, now=T0)["error"], expected)                 # no snapshot
        self.cheaper_inference(0)
        answer = api.free(self.path, now=T0)                                             # no OpenRouter snapshot
        self.assertEqual((answer["error"], set(answer), answer["command"]), (expected, ENVELOPE_ERROR, "free"))

    def test_the_other_refusals(self):
        self.openrouter((5, catalog(m=FREE)))
        self.assertEqual(api.free(self.path, now=T0)["error"]["code"], "time_before_data")
        self.assertEqual(api.free(self.path, now="today")["error"]["code"], "invalid_argument")
        with mock.patch.object(api, "read_offers", side_effect=RuntimeError("secret detail")):
            self.assertEqual(api.free(self.path, now=T0 + 5 * HOUR)["error"],
                             {"code": "internal_error", "message": "unexpected RuntimeError", "retryable": False})
        connection = storage.open_database(self.path)
        connection.execute("UPDATE snapshots SET completed_at = 'not a time'")
        connection.close()
        self.assertEqual(api.free(self.path, now=T0 + 5 * HOUR)["error"]["code"], "database_invalid")
        self.path.write_bytes(b"this is not a database, " * 64)
        self.assertEqual(api.free(self.path, now=T0)["error"]["code"], "database_invalid")

    def test_the_database_comes_from_the_argument_then_the_variable(self):
        self.openrouter((0, catalog(m=FREE)))
        os.environ["MPW_DB"] = str(self.path)
        self.assertEqual([row["offering_id"] for row in api.free(now=T0)["data"]["rows"]], ["m"])
        self.assertEqual(api.free(self.directory / "other", now=T0)["error"]["code"], "no_data")

    def test_free_reads_openrouter_alone_in_one_read_transaction_and_changes_nothing(self):
        self.openrouter((0, catalog(m=FREE, went=FREE)), (1, catalog(m=FREE)))
        self.cheaper_inference(0)
        before, names = digest(self.path), sorted(item.name for item in self.directory.iterdir())
        seen, reading, opened, opening = [], api.read_offers, [], api._open_existing
        listing, listed = storage.get_successful_snapshots, []

        def recording(connection, **named):
            seen.append((connection.in_transaction, named["providers"]))
            return reading(connection, **named)

        def keeping(path):
            opened.append(opening(path))
            return opened[-1]

        def snapshots(connection, provider):
            listed.append((connection.in_transaction, provider))
            return listing(connection, provider)

        writer = storage.open_database(self.path)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")                       # another process holds the write lock
        self.addCleanup(writer.rollback)
        with mock.patch.object(api, "read_offers", side_effect=recording), \
                mock.patch.object(api, "_open_existing", side_effect=keeping), \
                mock.patch.object(storage, "get_successful_snapshots", side_effect=snapshots):
            data = self.data(T0 + 2 * HOUR)
            self.assertEqual(api.free(self.path, now=T0 - HOUR)["error"]["code"], "time_before_data")
        self.assertEqual(([row["offering_id"] for row in data["rows"]],
                          [row["offering_id"] for row in data["ended"]]), (["m"], ["went"]))
        self.assertEqual((seen, listed), ([(True, ("openrouter",))], [(True, "openrouter")] * 2))
        self.assertEqual(len(opened), 2)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        self.assertEqual((digest(self.path), sorted(item.name for item in self.directory.iterdir())), (before, names))

    def test_the_same_database_and_time_give_the_same_bytes(self):
        self.openrouter((0, catalog(b=FREE, a=FREE, c=EXTRA)), (1, catalog(c=PAID, a=FREE)),
                        (2, catalog(a=FREE, b=FREE)))
        first, second = (json.dumps(api.free(self.path, now=T0 + 3 * HOUR), sort_keys=True) for _ in range(2))
        self.assertEqual(first, second)
        self.assertIn('"ended": [{', first)

    def test_an_offer_is_listed_when_one_of_its_free_groups_applies_and_counted_when_none_does(self):
        self.openrouter((0, catalog(applies=FREE, waits=FREE, both=FREE, old=FREE, paid=PAID)),
                        (2, catalog(applies=FREE, waits=FREE, both=FREE, paid=PAID)))
        reading = api.read_offers

        def restricted(connection, **named):
            report = reading(connection, **named)
            ids = {offer.offer_key.exact_provider_catalog_id: offer.offer_id for offer in report.offers}
            made = []
            for item in report.free_discoveries:
                waiting = SimpleNamespace(offer_id=item.offer_id, freshness=item.freshness, current_discoverable=False)
                if item.offer_id == ids["waits"]:
                    made.extend([waiting, waiting])                 # two free groups, neither applies now
                elif item.offer_id == ids["both"]:
                    made.extend([waiting, item])                    # two free groups, the second applies now
                else:
                    made.append(item)
            parts = {field.name: getattr(report, field.name) for field in dataclasses.fields(report)}
            return SimpleNamespace(**dict(parts, free_discoveries=tuple(made)), offers=report.offers)

        now = T0 + 2 * HOUR
        self.assertEqual((self.listed(now), self.data(now)["not_listed"]),
                         (["applies", "both", "waits"], {"not_applicable_now": 0}))
        with mock.patch.object(api, "read_offers", side_effect=restricted):
            data = self.data(now)
            self.assertEqual(([row["offering_id"] for row in data["rows"]], data["not_listed"]),
                             (["applies", "both"], {"not_applicable_now": 1}))
            self.assertEqual([row["offering_id"] for row in data["ended"]], ["old"])
            stale = self.data(now + DAY)
            self.assertEqual((stale["rows"], stale["not_listed"]), ([], {"not_applicable_now": 0}))

    # The point the spec left to be confirmed by test (section 7.1): for the endings absent and
    # not_readable, the first stored snapshot after a run's last one is the snapshot that closed it.
    # Every history of four snapshots is tried, for 256 offers at once, with one snapshot that cannot be
    # interpreted or one reset of time order at each place, against a model that knows only the history.

    LETTERS = {"F": FREE, "G": EXTRA, "P": PAID}                # A: not in the catalog
    ENDINGS = {"P": "no_longer_free", "A": "absent", "U": "not_readable"}

    def history(self, unreadable=None, reset=None):
        """Four snapshots of every four-letter history. Returns the observation and completion times."""
        names = ["".join(letters) for letters in itertools.product("FGPA", repeat=4)]
        observed, completed = [], []
        for place in range(4):
            hours = 10 * place + (20 if reset is not None and place > reset else 0)
            took = 11 * HOUR if place == reset else timedelta(0)
            made = catalog({name: self.LETTERS[name[place]] for name in names if name[place] != "A"}, kept=PAID)
            self.openrouter((hours, made), took=took, miscount=1 if place == unreadable else 0)
            observed.append(T0 + hours * HOUR)
            completed.append(T0 + hours * HOUR + took)
        return names, observed, completed

    def model(self, name, unreadable, observed, completed):
        """The ended rows and the start of the open run, from the letters alone."""
        seen = "".join("U" if place == unreadable else letter for place, letter in enumerate(name))
        ended, open_since, place = [], None, 0
        while place < 4:
            if seen[place] not in "FG":
                place += 1
                continue
            last = place
            while last + 1 < 4 and seen[last + 1] in "FG":
                last += 1
            if last + 1 == 4:
                open_since = api.time_text(observed[place])
            else:
                after = seen[last + 1]
                ended.append({"offering_id": name, "reason": self.ENDINGS[after],
                              "free_since": api.time_text(observed[place]),
                              "last_free_at": api.time_text(observed[last]), "last_free_snapshot_id": last + 1,
                              "ended_at": api.time_text(observed[last + 1] if after == "P" else completed[last + 1]),
                              "ended_snapshot_id": last + 2})
            place = last + 1
        return ended, open_since

    def test_every_history_of_four_snapshots_ends_where_the_model_says(self):
        cases = [{}] + [{"unreadable": place} for place in range(4)] + [{"reset": place} for place in range(1, 4)]
        for case in cases:
            with self.subTest(**case):
                self.path.unlink(missing_ok=True)
                names, observed, completed = self.history(**case)
                ended, since = [], {}
                for name in sorted(names):
                    rows, open_since = self.model(name, case.get("unreadable"), observed, completed)
                    ended.extend(rows)
                    if open_since is not None:
                        since[name] = open_since
                data = self.data(completed[-1] + HOUR)
                self.assertEqual([{key: value for key, value in row.items() if key not in ("provider", "offer_id")}
                                  for row in data["ended"]], ended)
                self.assertEqual({row["offering_id"]: row["groups"][0]["free"]["free_since"]
                                  for row in data["rows"]}, since)
                self.assertTrue(ended and (since or case.get("unreadable") == 3))


class FreePartsTests(unittest.TestCase):
    """Parts of ``free`` that no stored history reaches, tried on stand-ins with the fields read."""

    @staticmethod
    def offer(*occurrences):
        """Occurrences as (presence episode, close reason, free or not), observed an hour apart."""
        made = [SimpleNamespace(presence_episode=episode, close_reason=reason,
                                first_observed_at=T0 + 2 * index * HOUR, last_observed_at=T0 + (2 * index + 1) * HOUR,
                                first_snapshot_id=10 * index + 1, last_snapshot_id=10 * index + 2)
                for index, (episode, reason, _) in enumerate(occurrences)]
        offer = SimpleNamespace(offer_id="x", occurrences=made,
                                offer_key=SimpleNamespace(exact_provider_catalog_id="Vendor/X:free"))
        free = {("x", index) for index, (_, _, is_free) in enumerate(occurrences) if is_free} | {("y", 0), ("y", 1)}
        return offer, free

    def view(self, free, following=()):
        return SimpleNamespace(free_occurrences=free, following={
            before: SimpleNamespace(id=after, completed_at=at) for before, after, at in following})

    def test_a_run_is_consecutive_free_occurrences_of_one_presence_episode(self):
        changed, reset, absent, unreadable, still = (
            api.CloseReason.CONTENT_CHANGED, api.CloseReason.TIME_ORDER_RESET, api.CloseReason.ABSENT,
            api.CloseReason.UNINTERPRETABLE, api.CloseReason.OPEN)
        for occurrences, runs in (
                ([(0, still, True)], [(0, 0)]),
                ([(0, still, False)], []),
                ([(0, changed, True), (0, reset, True), (0, still, True)], [(0, 2)]),
                ([(0, changed, True), (0, changed, False), (0, still, True)], [(0, 0), (2, 2)]),
                ([(0, absent, True), (1, still, True)], [(0, 0), (1, 1)]),
                ([(0, unreadable, True), (1, changed, True), (1, absent, True), (2, still, False)], [(0, 0), (1, 2)]),
                ([(0, changed, False), (0, changed, True), (0, reset, True), (0, absent, False), (1, still, True)],
                 [(1, 2), (4, 4)])):
            with self.subTest(occurrences=occurrences):
                offer, free = self.offer(*occurrences)
                self.assertEqual(api._free_runs(self.view(free), offer), runs)

    def test_each_way_of_closing_has_its_reason_and_its_time(self):
        changed, reset, absent, unreadable, still = (
            api.CloseReason.CONTENT_CHANGED, api.CloseReason.TIME_ORDER_RESET, api.CloseReason.ABSENT,
            api.CloseReason.UNINTERPRETABLE, api.CloseReason.OPEN)
        offer, free = self.offer((0, changed, True), (0, reset, True), (0, absent, False),      # occurrences 0 to 2
                                 (1, unreadable, True), (2, absent, True), (3, still, True))    # occurrences 3 to 5
        view = self.view(free, [(32, 33, T0 + 50 * HOUR), (42, 77, T0 + 60 * HOUR), (12, 13, T0 + 99 * HOUR)])
        rows = api._ended(view, offer, T0 + 61 * HOUR)
        self.assertEqual([{key: value for key, value in row.items() if key not in ("provider", "offering_id",
                                                                                    "offer_id")} for row in rows], [
            {"reason": "no_longer_free", "free_since": T0_TEXT, "last_free_at": "2026-11-01T15:00:00Z",
             "last_free_snapshot_id": 12, "ended_at": "2026-11-01T16:00:00Z", "ended_snapshot_id": 21},
            {"reason": "not_readable", "free_since": "2026-11-01T18:00:00Z", "last_free_at": "2026-11-01T19:00:00Z",
             "last_free_snapshot_id": 32, "ended_at": "2026-11-03T14:00:00Z", "ended_snapshot_id": 33},
            {"reason": "absent", "free_since": "2026-11-01T20:00:00Z", "last_free_at": "2026-11-01T21:00:00Z",
             "last_free_snapshot_id": 42, "ended_at": "2026-11-04T00:00:00Z", "ended_snapshot_id": 77}])
        self.assertEqual({(row["provider"], row["offering_id"], row["offer_id"]) for row in rows},
                         {("openrouter", "Vendor/X:free", "x")})

    def test_a_run_closed_by_a_reset_of_time_order_ends_at_the_occurrence_that_follows(self):
        offer, free = self.offer((0, api.CloseReason.TIME_ORDER_RESET, True), (0, api.CloseReason.OPEN, False))
        (row,) = api._ended(self.view(free), offer, T0 + 3 * HOUR)
        self.assertEqual((row["reason"], row["ended_at"], row["ended_snapshot_id"]),
                         ("no_longer_free", "2026-11-01T14:00:00Z", 11))

    def test_an_ending_with_no_later_snapshot_is_not_guessed(self):
        for reason in (api.CloseReason.ABSENT, api.CloseReason.UNINTERPRETABLE):
            with self.subTest(reason=reason):
                offer, free = self.offer((0, reason, True))
                with self.assertRaises(KeyError):
                    api._ended(self.view(free, [(1, 2, T0)]), offer, T0 + 5 * HOUR)

    def test_the_recent_period_is_thirty_days_exactly(self):
        self.assertEqual(api.RECENT, timedelta(days=30))
        offer, free = self.offer((0, api.CloseReason.ABSENT, True))
        view = self.view(free, [(2, 3, T0)])
        self.assertEqual(len(api._ended(view, offer, T0 + 30 * DAY - timedelta(microseconds=1))), 1)
        self.assertEqual(api._ended(view, offer, T0 + 30 * DAY), [])


def decrease(observed_at, prompt, completion, group_index=0):
    """An observed price decrease as ``deals`` gives it; each rate is (previous, current) per million."""
    def direction(pair):
        return "unchanged" if pair[0] == pair[1] else "decrease"
    return {"kind": "observed_price_decrease", "group_index": group_index, "observed_at": observed_at,
            "changes": [{"dimension": "input_tokens", "previous": prompt[0], "current": prompt[1],
                         "direction": direction(prompt)},
                        {"dimension": "output_tokens", "previous": completion[0], "current": completion[1],
                         "direction": direction(completion)}]}


class DealsTests(ApiCase):
    def data(self, now, **named):
        answer = api.deals(self.path, now=now, **named)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["command"], "deals")
        self.assertEqual(set(answer["data"]), {"rows", "not_listed", "coverage"})
        self.assertEqual(set(answer["data"]["not_listed"]), set(NOTHING_HELD_BACK))
        return answer["data"]

    def reasons(self, now):
        return {row["offering_id"]: row["reasons"] for row in self.data(now)["rows"]}

    def test_the_whole_answer(self):
        self.openrouter((0, catalog(m=PAID, kept=PAID)), (2, catalog(m=CHEAP, kept=PAID)))
        answer = api.deals(self.path, now=T0 + 3 * HOUR)
        self.assertEqual(answer, {
            "api_version": "0.1", "ok": True, "command": "deals", "generated_at": "2026-11-01T15:00:00Z",
            "data": {
                "rows": [{
                    "provider": "openrouter", "offering_id": "m", "offer_id": identity("m"),
                    "observed_at": "2026-11-01T14:00:00Z",
                    "source": {"snapshot_id": 2, "location": LOCATION},
                    "policy": {"id": "mpw-offers-openrouter", "version": 1},
                    "freshness": {"state": "fresh", "deadline": "2026-11-02T14:00:00Z"},
                    "status": {"current": True, "reasons": []},
                    "groups": [{"group_index": 0, "prices": rates("1", "6"), "free": None}],
                    "unresolved_programs": [],
                    "reasons": [{
                        "kind": "observed_price_decrease", "group_index": 0, "observed_at": "2026-11-01T14:00:00Z",
                        "changes": [{"dimension": "input_tokens", "previous": "2", "current": "1",
                                     "direction": "decrease"},
                                    {"dimension": "output_tokens", "previous": "6", "current": "6",
                                     "direction": "unchanged"}]}]}],
                "not_listed": {"candidates": 0, "decrease_not_recent": 0, "free_usage_limit_unknown": 0},
                "coverage": {CI: {"state": "no_source", "last_successful_refresh": None},
                             "openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T14:00:00Z"}}}})
        self.assertEqual(json.loads(json.dumps(answer)), answer)

    def test_a_row_is_the_row_price_gives_with_its_reasons(self):
        self.openrouter((0, catalog(b=PAID, a=PAID, c=PAID)), (1, catalog(b=CHEAP, a=FREE, c=PAID)))
        now = T0 + 2 * HOUR
        rows = self.data(now)["rows"]
        self.assertEqual([row["offering_id"] for row in rows], ["a", "b"])
        for row in rows:
            self.assertEqual(list(row)[-1], "reasons")
            self.assertEqual({key: value for key, value in row.items() if key != "reasons"},
                             api.price(row["offering_id"], self.path, now=now)["data"]["offer"])

    def test_only_a_decrease_is_listed_and_it_is_never_called_a_discount(self):
        self.openrouter(
            (0, catalog(down=PAID, both=PAID, up=CHEAP, mixed=PAID, same=PAID, new_key=PAID)),
            (1, catalog(down=CHEAP, both=("0.000001", "0.000005"), up=PAID, mixed=("0.000001", "0.000007"), same=PAID,
                        new_key=("0.000001", "0.000006", ("image", "0.01")), arrived=CHEAP)))
        data = self.data(T0 + HOUR)
        self.assertEqual({row["offering_id"]: row["reasons"] for row in data["rows"]}, {
            "both": [decrease("2026-11-01T13:00:00Z", ("2", "1"), ("6", "5"))],
            "down": [decrease("2026-11-01T13:00:00Z", ("2", "1"), ("6", "6"))]})
        self.assertEqual(data["not_listed"], NOTHING_HELD_BACK)     # the others are not deal candidates at all
        text = json.dumps(api.deals(self.path, now=T0 + HOUR))
        self.assertNotIn("discount", text)
        self.assertNotIn("promo", text)

    def test_a_decrease_is_listed_for_thirty_days_from_when_it_was_observed(self):
        self.openrouter((0, catalog(m=PAID)), (1, catalog(m=CHEAP)), (30 * 24 - 2, catalog(m=CHEAP)))
        seen = T0 + HOUR
        listed = [decrease("2026-11-01T13:00:00Z", ("2", "1"), ("6", "6"))]
        for now in (seen + 30 * DAY - timedelta(minutes=1), seen + 30 * DAY - timedelta(microseconds=1)):
            with self.subTest(now=now):
                data = self.data(now)
                self.assertEqual(({row["offering_id"]: row["reasons"] for row in data["rows"]}, data["not_listed"]),
                                 ({"m": listed}, NOTHING_HELD_BACK))
        for now in (seen + 30 * DAY, seen + 30 * DAY + HOUR):
            with self.subTest(now=now):
                data = self.data(now)
                self.assertEqual((data["rows"], data["coverage"]["openrouter"]["state"]), ([], "supported"))
                self.assertEqual(data["not_listed"],
                                 {"candidates": 1, "decrease_not_recent": 1, "free_usage_limit_unknown": 0})

    def test_a_price_that_drops_to_zero_is_a_deal_for_the_decrease_with_its_free_warnings(self):
        self.openrouter((0, catalog(m=PAID)), (1, catalog(m=FREE)))
        (row,) = self.data(T0 + 2 * HOUR)["rows"]
        self.assertEqual(row["reasons"], [decrease("2026-11-01T13:00:00Z", ("2", "0"), ("6", "0"))])   # not "free"
        self.assertEqual(row["groups"], [{
            "group_index": 0, "prices": rates("0", "0"),
            "free": {"assurance": "verified", "warnings": [UNKNOWN_LIMIT], "unresolved": ["$.usage_limits"],
                     "free_since": "2026-11-01T13:00:00Z", "stated_end": None}}])
        self.openrouter((30 * 24 - 2, catalog(m=FREE)))
        late = self.data(T0 + HOUR + 30 * DAY)
        self.assertEqual((late["rows"], late["not_listed"]),
                         ([], {"candidates": 1, "decrease_not_recent": 1, "free_usage_limit_unknown": 1}))
        self.assertEqual([row["offering_id"] for row in api.free(self.path, now=T0 + HOUR + 30 * DAY)["data"]["rows"]],
                         ["m"])                                      # still under free

    def test_a_free_offer_whose_usage_limit_is_unknown_is_not_listed_for_being_free(self):
        self.openrouter((0, catalog(always=FREE, paid=PAID)), (1, catalog(always=FREE, paid=PAID)))
        data = self.data(T0 + HOUR)
        self.assertEqual((data["rows"], data["not_listed"]),
                         ([], {"candidates": 1, "decrease_not_recent": 0, "free_usage_limit_unknown": 1}))

    def test_a_possibly_free_offer_is_listed_only_with_a_decrease_and_shows_its_unresolved_charges(self):
        self.openrouter((0, catalog(fell=PAID_EXTRA, always=EXTRA)), (1, catalog(fell=EXTRA, always=EXTRA)))
        data = self.data(T0 + HOUR)
        (row,) = data["rows"]
        self.assertEqual((row["offering_id"], row["reasons"]),
                         ("fell", [decrease("2026-11-01T13:00:00Z", ("2", "0"), ("6", "0"))]))
        self.assertEqual(row["groups"][0]["free"], {
            "assurance": "possible",
            "warnings": [{"code": "additional_charges_unresolved", "amount": None}, UNKNOWN_LIMIT],
            "unresolved": ["$.uninterpreted[0]", "$.usage_limits"],
            "free_since": "2026-11-01T13:00:00Z", "stated_end": None})
        self.assertEqual(data["not_listed"], NOTHING_HELD_BACK)     # a possibly free offer is no deal candidate

    def test_the_decrease_is_the_one_into_the_price_the_offer_has_now(self):
        self.openrouter((0, catalog(twice=PAID, back=PAID, held=PAID, gone=PAID, kept=PAID)),
                        (1, catalog(twice=CHEAP, back=CHEAP, held=CHEAP, gone=CHEAP, kept=PAID)),
                        (2, catalog(twice=("0.0000005", "0.000006"), back=PAID, held=CHEAP, kept=PAID)),
                        (3, catalog(twice=("0.0000005", "0.000006"), back=PAID, held=CHEAP, kept=PAID)))
        self.assertEqual(self.reasons(T0 + 3 * HOUR), {
            "held": [decrease("2026-11-01T13:00:00Z", ("2", "1"), ("6", "6"))],
            "twice": [decrease("2026-11-01T14:00:00Z", ("1", "0.5"), ("6", "6"))]})
        self.assertEqual(self.data(T0 + 3 * HOUR)["not_listed"], NOTHING_HELD_BACK)

    def test_rows_are_ordered_by_offering_id_not_by_the_order_of_the_report(self):
        names = ["zeta", "alpha", "mid", "beta", "omega", "gamma"]
        self.openrouter((0, catalog({name: PAID for name in names})), (1, catalog({name: CHEAP for name in names})))
        self.assertNotEqual(sorted(names, key=identity), sorted(names))      # the report is in offer id order
        self.assertEqual([row["offering_id"] for row in self.data(T0 + HOUR)["rows"]], sorted(names))

    def test_a_decrease_seen_again_after_an_absence_is_not_a_decrease(self):
        self.openrouter((0, catalog(m=PAID, kept=PAID)), (1, catalog(kept=PAID)), (2, catalog(m=CHEAP, kept=PAID)))
        data = self.data(T0 + 2 * HOUR)
        self.assertEqual((data["rows"], data["not_listed"]), ([], NOTHING_HELD_BACK))

    def test_stale_data_gives_no_deal_and_says_so(self):
        self.openrouter((0, catalog(m=PAID, f=FREE)), (1, catalog(m=CHEAP, f=FREE)))
        fresh = self.data(T0 + HOUR + DAY - timedelta(microseconds=1))
        self.assertEqual(([row["offering_id"] for row in fresh["rows"]], fresh["not_listed"]),
                         (["m"], {"candidates": 1, "decrease_not_recent": 0, "free_usage_limit_unknown": 1}))
        for now in (T0 + HOUR + DAY, T0 + 9 * DAY):
            with self.subTest(now=now):
                self.assertEqual(self.data(now), {
                    "rows": [], "not_listed": NOTHING_HELD_BACK,
                    "coverage": {CI: {"state": "no_source", "last_successful_refresh": None},
                                 "openrouter": {"state": "stale", "last_successful_refresh": "2026-11-01T13:00:00Z",
                                                "remedy": "run mpw refresh"}}})

    def test_no_candidate_is_an_answer_with_an_empty_list(self):
        self.openrouter((0, catalog(m=PAID)), (1, catalog(m=PAID)))
        data = self.data(T0 + HOUR)
        self.assertEqual((data["rows"], data["not_listed"]), ([], NOTHING_HELD_BACK))

    def altered(self, change):
        """``read_offers`` with ``change(report, ids)`` giving the parts of the report to replace."""
        reading = api.read_offers

        def read(connection, **named):
            report = reading(connection, **named)
            ids = {offer.offer_key.exact_provider_catalog_id: offer.offer_id for offer in report.offers}
            parts = {field.name: getattr(report, field.name) for field in dataclasses.fields(report)}
            return SimpleNamespace(**dict(parts, **change(report, ids)), offers=report.offers)

        return mock.patch.object(api, "read_offers", side_effect=read)

    def test_an_unresolved_program_is_shown_beside_the_deal_which_is_still_listed(self):
        self.openrouter((0, catalog(m=PAID)), (1, catalog(m=CHEAP)))

        def with_program(report, ids):
            moved = tuple(SimpleNamespace(                          # the group had another place before
                offer_id=item.offer_id, to_occurrence=item.to_occurrence, to_group=item.to_group, from_group=3,
                observed_at=item.observed_at, dimension_changes=item.dimension_changes) for item in report.changes)
            return {"changes": moved, "unresolved_programs": (
                UnresolvedProgramFact(ids["m"], 0, "old-campaign", ProgramReferenceKind.CAMPAIGN),
                UnresolvedProgramFact(ids["m"], 1, "launch-promo", ProgramReferenceKind.PROMOTION))}

        with self.altered(with_program):
            (row,) = self.data(T0 + HOUR)["rows"]
        self.assertEqual(row["unresolved_programs"], [{"reference": "launch-promo", "kind": "promotion"}])
        self.assertEqual(row["reasons"], [decrease("2026-11-01T13:00:00Z", ("2", "1"), ("6", "6"))])

    def test_a_free_reason_is_listed_when_the_usage_limit_is_not_unknown(self):
        self.openrouter((0, catalog(fell=PAID, always=FREE, limited=FREE)), (1, catalog(fell=FREE, always=FREE,
                                                                                         limited=FREE)))

        def with_known_limits(report, ids):
            made = []
            for item in report.free_assessments:
                known = SimpleNamespace(
                    offer_id=item.offer_id, occurrence_index=item.occurrence_index, group_index=item.group_index,
                    assurance=item.assurance, unresolved=(),
                    warnings=tuple(warning for warning in item.warnings
                                   if warning.code.value != "usage_limit_unknown"))
                made.append(item if item.offer_id == ids["limited"] else known)
            return {"free_assessments": tuple(made)}

        with self.altered(with_known_limits):
            data = self.data(T0 + HOUR)
        self.assertEqual({row["offering_id"]: row["reasons"] for row in data["rows"]}, {
            "always": [{"kind": "free", "group_index": 0, "reason": "free_verified"}],
            "fell": [decrease("2026-11-01T13:00:00Z", ("2", "0"), ("6", "0")),
                     {"kind": "free", "group_index": 0, "reason": "free_verified"}]})
        self.assertEqual(data["not_listed"], {"candidates": 1, "decrease_not_recent": 0,
                                              "free_usage_limit_unknown": 1})
        self.assertEqual([row["groups"][0]["free"]["warnings"] for row in data["rows"]], [[], []])

    def test_a_qualified_saving_is_a_reason_and_rows_come_only_from_the_candidates(self):
        self.openrouter((0, catalog(saves=PAID, fell=PAID)), (1, catalog(saves=PAID, fell=CHEAP)))

        def with_saving(report, ids):
            named = lambda text: SimpleNamespace(value=text)
            saving = SimpleNamespace(qualifier=named("batch_savings"), outcome=named("qualified_with_conditions"),
                                     candidate=SimpleNamespace(group_index=0),
                                     reference=SimpleNamespace(group_index=1))
            return {"deal_candidates": (SimpleNamespace(offer_id=ids["saves"], occurrence_index=0, savings=(saving,),
                                                        free=(), observed_decreases=()),)}

        with self.altered(with_saving):
            data = self.data(T0 + HOUR)
        self.assertEqual({row["offering_id"]: row["reasons"] for row in data["rows"]}, {"saves": [{
            "kind": "saving", "qualifier": "batch_savings", "outcome": "qualified_with_conditions", "group_index": 0,
            "reference_group_index": 1}]})                          # fell has a decrease but is no candidate here
        self.assertEqual(data["not_listed"], NOTHING_HELD_BACK)

    def test_no_data_is_one_answer_and_creates_nothing(self):
        expected = {"code": "no_data", "message": "there is no OpenRouter data yet", "retryable": False,
                    "remedy": "run mpw refresh"}
        self.assertEqual(api.deals(self.path, now=T0)["error"], expected)                # no file
        self.assertEqual(list(self.directory.iterdir()), [])
        self.path.write_bytes(b"")
        self.assertEqual(api.deals(self.path, now=T0)["error"], expected)                # never initialized
        self.assertEqual(self.path.read_bytes(), b"")
        self.path.unlink()
        storage.open_database(self.path).close()
        self.assertEqual(api.deals(self.path, now=T0)["error"], expected)                # no snapshot
        self.cheaper_inference(0)
        answer = api.deals(self.path, now=T0)                                            # no OpenRouter snapshot
        self.assertEqual((answer["error"], set(answer), answer["command"]), (expected, ENVELOPE_ERROR, "deals"))

    def test_the_other_refusals(self):
        self.openrouter((4, catalog(m=PAID)), (5, catalog(m=CHEAP)))
        self.assertEqual(api.deals(self.path, now=T0)["error"]["code"], "time_before_data")
        self.assertEqual(api.deals(self.path, now="today")["error"]["code"], "invalid_argument")
        with mock.patch.object(api, "read_offers", side_effect=RuntimeError("secret detail")):
            self.assertEqual(api.deals(self.path, now=T0 + 5 * HOUR)["error"],
                             {"code": "internal_error", "message": "unexpected RuntimeError", "retryable": False})
        with self.altered(lambda report, ids: {"changes": ()}):       # the decrease it names is not in the report
            self.assertEqual(api.deals(self.path, now=T0 + 5 * HOUR)["error"],
                             {"code": "internal_error", "message": "unexpected KeyError", "retryable": False})
        connection = storage.open_database(self.path)
        connection.execute("UPDATE snapshots SET completed_at = 'not a time'")
        connection.close()
        self.assertEqual(api.deals(self.path, now=T0 + 5 * HOUR)["error"]["code"], "database_invalid")

    def test_the_database_comes_from_the_argument_then_the_variable(self):
        self.openrouter((0, catalog(m=PAID)), (1, catalog(m=CHEAP)))
        os.environ["MPW_DB"] = str(self.path)
        self.assertEqual([row["offering_id"] for row in api.deals(now=T0 + HOUR)["data"]["rows"]], ["m"])
        self.assertEqual(api.deals(self.directory / "other", now=T0 + HOUR)["error"]["code"], "no_data")

    def test_deals_reads_openrouter_alone_in_one_read_transaction_and_changes_nothing(self):
        self.openrouter((0, catalog(m=PAID, f=FREE)), (1, catalog(m=CHEAP, f=FREE)))
        self.cheaper_inference(0)
        before, names = digest(self.path), sorted(item.name for item in self.directory.iterdir())
        seen, reading, opened, opening = [], api.read_offers, [], api._open_existing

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
                mock.patch.object(api, "_open_existing", side_effect=keeping):
            self.assertEqual([row["offering_id"] for row in self.data(T0 + 2 * HOUR)["rows"]], ["m"])
            self.assertEqual(api.deals(self.path, now=T0 - HOUR)["error"]["code"], "time_before_data")
        self.assertEqual((seen, len(opened)), ([(True, ("openrouter",))], 2))
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        self.assertEqual((digest(self.path), sorted(item.name for item in self.directory.iterdir())), (before, names))

    def test_the_same_database_and_time_give_the_same_bytes_and_two_answers_share_no_part(self):
        self.openrouter((0, catalog(b=PAID, a=PAID, c=FREE)), (1, catalog(c=FREE, a=CHEAP, b=CHEAP)))
        first, second = (api.deals(self.path, now=T0 + 2 * HOUR) for _ in range(2))
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))
        self.assertEqual([row["offering_id"] for row in first["data"]["rows"]], ["a", "b"])
        first["data"]["rows"][0]["reasons"].clear()
        first["data"]["not_listed"]["candidates"] = 99
        self.assertEqual(second, api.deals(self.path, now=T0 + 2 * HOUR))


class DealsPartsTests(unittest.TestCase):
    """Parts of ``deals`` that no OpenRouter row reaches today, tried on stand-ins with the fields read."""

    @staticmethod
    def named(text):
        return SimpleNamespace(value=text)

    def dimension(self, kind, previous, current, direction, other=None):
        return SimpleNamespace(dimension=SimpleNamespace(kind=self.named(kind), other=other), previous=previous,
                               current=current, direction=self.named(direction))

    def test_a_change_keeps_an_amount_that_is_not_known_and_names_another_dimension(self):
        self.assertEqual(api._change(self.dimension("image", Decimal("0.0400"), Decimal("0.020"), "decrease")),
                         {"dimension": "image", "previous": "0.04", "current": "0.02", "direction": "decrease"})
        self.assertEqual(api._change(self.dimension("other", None, Decimal("0"), "unknown", other="seat")),
                         {"dimension": "other", "dimension_other": "seat", "previous": None, "current": "0",
                          "direction": "unknown"})
        self.assertEqual(api._change(self.dimension("request", Decimal("3"), None, "unknown")),
                         {"dimension": "request", "previous": "3", "current": None, "direction": "unknown"})

    def candidate(self, decreases=(), free=(), savings=()):
        return SimpleNamespace(
            offer_id="x", occurrence_index=4, observed_decreases=decreases,
            free=tuple(SimpleNamespace(group_index=group, reason=self.named(reason)) for group, reason in free),
            savings=tuple(SimpleNamespace(qualifier=self.named(qualifier), outcome=self.named(outcome),
                                          candidate=SimpleNamespace(group_index=group),
                                          reference=SimpleNamespace(group_index=reference))
                          for qualifier, outcome, group, reference in savings))

    def reasons(self, candidate, now, unknown_limit=(2,)):
        warning = lambda code: SimpleNamespace(code=code)
        limit, other = api.FreeWarningCode.USAGE_LIMIT_UNKNOWN, api.FreeWarningCode.USAGE_LIMITED
        view = SimpleNamespace(assessments={
            ("x", 4, group): SimpleNamespace(warnings=(warning(other), warning(limit)) if group in unknown_limit
                                             else (warning(other),)) for group in range(4)})
        change = lambda hours: SimpleNamespace(observed_at=T0 + hours * HOUR, dimension_changes=(
            self.dimension("input_tokens", Decimal("2"), Decimal("1"), "decrease"),))
        changes = {("x", 4, 0): change(0), ("x", 4, 1): change(5), ("x", 3, 3): change(9), ("y", 4, 3): change(9)}
        return api._reasons(view, changes, candidate, now)

    def test_each_group_of_a_candidate_gives_its_own_reason_in_one_order(self):
        candidate = self.candidate(decreases=(0, 1), free=((1, "free_qualified"), (2, "free_verified")),
                                   savings=(("discount_savings", "qualified", 3, 0),
                                            ("batch_savings", "qualified_with_conditions", 1, 2)))
        only = [{"dimension": "input_tokens", "previous": "2", "current": "1", "direction": "decrease"}]
        reasons, old, unknown = self.reasons(candidate, T0 + 5 * HOUR)
        self.assertEqual(reasons, [
            {"kind": "observed_price_decrease", "group_index": 0, "observed_at": T0_TEXT, "changes": only},
            {"kind": "observed_price_decrease", "group_index": 1, "observed_at": "2026-11-01T17:00:00Z",
             "changes": only},
            {"kind": "free", "group_index": 1, "reason": "free_qualified"},
            {"kind": "saving", "qualifier": "discount_savings", "outcome": "qualified", "group_index": 3,
             "reference_group_index": 0},
            {"kind": "saving", "qualifier": "batch_savings", "outcome": "qualified_with_conditions",
             "group_index": 1, "reference_group_index": 2}])
        self.assertEqual((old, unknown), (False, True))

    def test_each_decrease_is_dated_by_itself_and_what_is_held_back_is_told(self):
        candidate = self.candidate(decreases=(0, 1), free=((2, "free_verified"),))
        reasons, old, unknown = self.reasons(candidate, T0 + 30 * DAY)        # group 0 is 30 days old; group 1 is not
        self.assertEqual(([reason["group_index"] for reason in reasons], old, unknown), ([1], True, True))
        self.assertEqual(self.reasons(candidate, T0 + 5 * HOUR + 30 * DAY), ([], True, True))
        self.assertEqual(self.reasons(self.candidate(free=((1, "free_verified"),)), T0), (
            [{"kind": "free", "group_index": 1, "reason": "free_verified"}], False, False))
        self.assertEqual(self.reasons(self.candidate(decreases=(1,)), T0 + 5 * HOUR)[1:], (False, False))

    def test_a_decrease_the_report_does_not_hold_is_not_guessed(self):
        for group in (2, 3):                                     # 3 is held for another occurrence and another offer
            with self.subTest(group=group):
                with self.assertRaises(KeyError):
                    self.reasons(self.candidate(decreases=(group,)), T0)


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
            "datetime:timedelta", "datetime:timezone", "decimal:Decimal", "pathlib:Path",
            "model_price_watcher:refreshing", "model_price_watcher:storage",
            "model_price_watcher:watchlist",
            "model_price_watcher.offers.interpret:read_offers",
            "model_price_watcher.offers.model:CloseReason",
            "model_price_watcher.offers.model:FreeWarningCode",
            "model_price_watcher.offers.model:FreshnessState", "model_price_watcher.offers.model:Presence",
            "model_price_watcher.offers.model:TimeRestrictionKind",
            "model_price_watcher.offers.values:ValueState",
            "model_price_watcher.providers.cheaper_inference:STREAM_ID"})

    def test_no_network_module_and_no_write_to_storage(self):
        tree = ast.parse(self.SOURCE.read_text(encoding="utf-8"))
        names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)} \
            | {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"write_snapshot", "scan_openrouter", "run_scan", "HttpsTransport", "open_database",
                                  "acquisition", "commit", "executescript"})       # refresh is in refreshing.py

    def test_the_known_providers_are_the_two_stored_streams(self):
        self.assertEqual(api.KNOWN_PROVIDERS, (legacy.STREAM_ID, "openrouter"))
        self.assertEqual(api.KNOWN_PROVIDERS, tuple(sorted(api.KNOWN_PROVIDERS)))
        self.assertEqual(api.API_VERSION, "0.1")


if __name__ == "__main__":
    unittest.main()
