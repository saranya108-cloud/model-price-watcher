"""Phase B unit B1: the envelope, the error answers, the database path, ``providers``, ``provider`` and
the three commands with no supported source (interface spec sections 3, 4, 5 and 8; ruling 94)."""

import ast
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, api, storage
from model_price_watcher import legacy_cheaper_inference as legacy
from model_price_watcher.models import SourceMetadata
from model_price_watcher.providers import openrouter as openrouter_parser

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
T0_TEXT = "2026-11-01T12:00:00Z"
CI = "cheaper_inference.public.standard"
ENVELOPE_OK = {"api_version", "ok", "command", "generated_at", "data"}
ENVELOPE_ERROR = {"api_version", "ok", "command", "generated_at", "error"}
UNAVAILABLE = {"state": "unavailable", "last_successful_refresh": None, "snapshot_count": 0, "offers": None}


def catalog(**models):
    """An OpenRouter catalog; each model is (prompt, completion) per token, as text."""
    return {"data": [{"id": name, "pricing": {"prompt": rates[0], "completion": rates[1]}}
                     for name, rates in models.items()]}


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

    def test_the_module_imports_what_unit_b1_needs_and_nothing_else(self):
        self.assertEqual(self.imports(), {
            "__future__:annotations", "os", "sqlite3", "datetime:datetime", "datetime:timezone", "pathlib:Path",
            "model_price_watcher:storage",
            "model_price_watcher.offers.interpret:read_offers",
            "model_price_watcher.offers.model:FreshnessState", "model_price_watcher.offers.model:Presence",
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
