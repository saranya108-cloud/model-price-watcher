"""Phase B unit B5: ``refresh`` (interface spec sections 3 and 9, as amended on December 13, 2026) and the
module behind it. The key is required and comes from ``OPENROUTER_API_KEY`` only; the answer says that
it was sent and never what it is."""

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

from model_price_watcher import acquisition, api, refreshing, storage
from model_price_watcher.offers import interpret
from model_price_watcher.transport import HttpResponse, HttpsTransport, TransportError

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)
KEY = "sk-or-test-0123456789"
PAID, CHEAP, FREE = ("0.000002", "0.000006"), ("0.000001", "0.000006"), ("0", "0")
NO_KEY = {"code": "credential_missing", "retryable": False,
          "message": "OPENROUTER_API_KEY is not set to a usable key; no request was made and nothing was "
                     "opened or created",
          "remedy": "set OPENROUTER_API_KEY to your OpenRouter API key"}


def body(**models):
    """An OpenRouter catalog response; each model is (prompt, completion) per token, as text."""
    return json.dumps({"data": [{"id": name, "pricing": {"prompt": rates[0], "completion": rates[1]}}
                                for name, rates in models.items()],
                       "total_count": len(models), "links": {}}).encode()


class Transport:
    def __init__(self, content=None, error=None, status=200):
        self.content, self.error, self.status, self.calls = content, error, status, []

    def get(self, url, **named):
        self.calls.append((url, named))
        if self.error is not None:
            raise self.error
        return HttpResponse(self.status, self.content, (("Content-Type", "application/json"),))


class SequenceTransport:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **named):
        self.calls.append((url, named))
        item = self.responses[len(self.calls) - 1]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            status, content = item
            return HttpResponse(status, content, (("Content-Type", "application/json"),))
        return item


class Clock:
    """Reads T0 plus ``hours``, one second later at each reading."""

    def __init__(self, hours=0):
        self.start, self.readings = T0 + hours * HOUR, 0

    def __call__(self):
        self.readings += 1
        return self.start + timedelta(seconds=self.readings - 1)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RefreshCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / "mpw.sqlite3"
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("MPW_DB", None)
        os.environ["OPENROUTER_API_KEY"] = KEY

    def refresh(self, content=None, hours=0, **named):
        transport = named.pop("transport", None) or Transport(content)
        answer = api.refresh(named.pop("database", self.path), transport=transport, clock=Clock(hours), **named)
        return answer, transport


class RefreshTests(RefreshCase):
    def test_the_whole_answer_and_the_two_requests(self):
        answer, transport = self.refresh(body(m=PAID, f=FREE))
        self.assertEqual(answer, {
            "api_version": "0.1", "ok": True, "command": "refresh", "generated_at": "2026-11-01T12:00:00Z",
            "data": {"providers": [{"provider": "openrouter", "result": "ok", "snapshot_id": 1,
                                    "observation_count": 2, "completed_at": "2026-11-01T12:00:03Z",
                                    "key_sent": True, "key_verified": True}]}})
        self.assertEqual(json.loads(json.dumps(answer)), answer)
        expected_headers = {"Authorization": "Bearer " + KEY, "Accept": "application/json",
                            "Accept-Encoding": "identity"}
        self.assertEqual(transport.calls, [
            ("https://openrouter.ai/api/v1/key", {
                "headers": expected_headers, "timeout_seconds": 15.0, "max_response_bytes": 65536}),
            ("https://openrouter.ai/api/v1/models?output_modalities=all", {
                "headers": expected_headers, "timeout_seconds": 30.0, "max_response_bytes": 16 * 1024 * 1024}),
        ])

    def test_key_check_payload_is_discarded_and_never_stored_or_returned(self):
        key_info = json.dumps({"data": {"label": "sk-or-v1-masked", "usage": 12.5, "limit": 100}}).encode()
        answer, transport = self.refresh(transport=SequenceTransport((200, key_info), (200, body(m=PAID))))
        self.assertTrue(answer["ok"], answer)
        self.assertIs(answer["data"]["providers"][0]["key_verified"], True)
        self.assertEqual(len(transport.calls), 2)
        self.assertNotIn("sk-or-v1-masked", json.dumps(answer))
        self.assertNotIn("12.5", json.dumps(answer))
        self.assertNotIn(b"sk-or-v1-masked", self.path.read_bytes())

    def test_what_refresh_stores_is_what_the_queries_answer_from(self):
        self.refresh(body(m=PAID, f=FREE))
        answer, _ = self.refresh(body(m=CHEAP, f=FREE), hours=2)
        self.assertEqual(answer["data"]["providers"][0]["snapshot_id"], 2)
        now = T0 + 3 * HOUR
        self.assertEqual(api.price("m", self.path, now=now)["data"]["offer"]["groups"][0]["prices"][0]["amount"], "1")
        self.assertEqual([row["offering_id"] for row in api.free(self.path, now=now)["data"]["rows"]], ["f"])
        self.assertEqual([row["offering_id"] for row in api.deals(self.path, now=now)["data"]["rows"]], ["m"])
        entry = api.provider("openrouter", self.path, now=now)["data"]["provider"]
        self.assertEqual((entry["state"], entry["snapshot_count"], entry["last_successful_refresh"]),
                         ("supported", 2, "2026-11-01T14:00:03Z"))

    def test_price_keeps_one_snapshot_across_metadata_and_history(self):
        self.assertTrue(self.refresh(body(m=PAID))[0]["ok"])
        # WAL lets a second connection commit between the two reads in this disposable database.
        writer = storage.open_database(self.path)
        self.addCleanup(writer.close)
        self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        now = T0 + 3 * HOUR
        before = api.price("m", self.path, now=now)
        self.assertEqual(before["data"]["offer"]["groups"][0]["prices"][0]["amount"], "2")
        listing, writes = storage.get_successful_snapshots, []

        def refresh_after_metadata(connection, provider):
            snapshots = listing(connection, provider)
            writes.append(self.refresh(body(m=CHEAP), hours=2)[0])
            return snapshots

        with mock.patch.object(storage, "get_successful_snapshots", side_effect=refresh_after_metadata):
            during = api.price("m", self.path, now=now)
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0]["ok"], writes[0])
        self.assertEqual(during, before)
        after = api.price("m", self.path, now=now)["data"]
        self.assertEqual(after["offer"]["groups"][0]["prices"][0]["amount"], "1")
        self.assertEqual(after["coverage"]["openrouter"]["last_successful_refresh"], "2026-11-01T14:00:03Z")

    def test_refresh_can_commit_while_price_interprets_the_previous_snapshot(self):
        self.assertTrue(self.refresh(body(m=PAID))[0]["ok"])
        now = T0 + 3 * HOUR
        before = api.price("m", self.path, now=now)
        self.assertEqual(before["data"]["offer"]["groups"][0]["prices"][0]["amount"], "2")
        writes, evaluate = [], interpret.interpret_frames

        def overlapping(frames, *, now):
            # A second SQLite connection must finish before this reader can continue.
            writes.append(self.refresh(body(m=CHEAP), hours=2)[0])
            return evaluate(frames, now=now)

        with mock.patch.object(interpret, "interpret_frames", side_effect=overlapping):
            during = api.price("m", self.path, now=now)
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0]["ok"], writes[0])
        self.assertEqual(during, before)  # includes the original coverage and timestamps
        after = api.price("m", self.path, now=now)["data"]
        self.assertEqual(after["offer"]["groups"][0]["prices"][0]["amount"], "1")
        self.assertEqual(after["coverage"]["openrouter"]["last_successful_refresh"], "2026-11-01T14:00:03Z")

    def test_the_database_and_its_folder_are_created(self):
        path = self.directory / "a" / "b" / "mpw.sqlite3"
        answer, _ = self.refresh(body(m=PAID), database=path)
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(path.is_file())
        self.assertEqual(api.price("m", path, now=T0 + HOUR)["data"]["kind"], "match")

    def test_the_database_comes_from_the_argument_then_the_variable_then_the_default(self):
        home = self.directory / "home"
        with mock.patch.object(Path, "home", return_value=home):
            self.assertTrue(api.refresh(transport=Transport(body(m=PAID)), clock=Clock())["ok"])
            self.assertTrue((home / ".model-price-watcher" / "mpw.sqlite3").is_file())
            os.environ["MPW_DB"] = str(self.directory / "named.sqlite3")
            self.assertTrue(api.refresh(transport=Transport(body(m=PAID)), clock=Clock())["ok"])
            self.assertTrue((self.directory / "named.sqlite3").is_file())
            self.assertTrue(self.refresh(body(m=PAID))[0]["ok"])
            self.assertTrue(self.path.is_file())
        self.assertEqual(sorted(item.name for item in self.directory.iterdir()),
                         ["home", "mpw.sqlite3", "named.sqlite3"])

    def test_without_a_usable_key_no_request_is_made_and_nothing_is_opened_or_created(self):
        path = self.directory / "missing" / "mpw.sqlite3"
        for key in (None, "", "   ", chr(9), "sk-or" + chr(10) + "x", "sk-" + chr(233), "sk-or" + chr(127),
                    "sk-or" + chr(31)):
            with self.subTest(key=key):
                os.environ.pop("OPENROUTER_API_KEY", None)
                if key is not None:
                    os.environ["OPENROUTER_API_KEY"] = key
                with mock.patch.object(storage, "open_database", side_effect=AssertionError("opened")):
                    answer, transport = self.refresh(body(m=PAID), database=path)
                self.assertEqual((answer["ok"], answer["command"], answer["error"]), (False, "refresh", NO_KEY))
                self.assertEqual((transport.calls, list(self.directory.iterdir())), ([], []))

    def test_a_key_with_spaces_around_it_is_sent_as_it_is(self):
        os.environ["OPENROUTER_API_KEY"] = " " + KEY + " "
        answer, transport = self.refresh(body(m=PAID))
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([call[1]["headers"]["Authorization"] for call in transport.calls],
                         ["Bearer  " + KEY + " ", "Bearer  " + KEY + " "])

    def test_the_key_is_read_from_the_environment_alone_at_the_time_of_the_call(self):
        self.assertEqual(refreshing.KEY_VARIABLE, "OPENROUTER_API_KEY")
        os.environ["OPENROUTER_API_KEY"] = "sk-or-second"
        _, transport = self.refresh(body(m=PAID))
        self.assertEqual([call[1]["headers"]["Authorization"] for call in transport.calls],
                         ["Bearer sk-or-second", "Bearer sk-or-second"])
        tree = ast.parse(Path(refreshing.__file__).read_text(encoding="utf-8"))
        names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)} \
            | {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.assertFalse(names & {"open", "read_text", "read_bytes", "getpass", "input", "argv", "expanduser",
                                  "home", "print", "write_text", "write_bytes"})

    def test_the_key_is_never_stored_and_never_in_an_answer(self):
        good, _ = self.refresh(body(m=PAID))
        failed, _ = self.refresh(transport=Transport(error=TransportError("network_error")), hours=1)
        rejected, _ = self.refresh(b"{}", hours=2)
        os.environ["OPENROUTER_API_KEY"] = ""
        missing, _ = self.refresh(body(m=PAID), hours=3)
        for answer in (good, failed, rejected, missing):
            self.assertNotIn(KEY, json.dumps(answer))
            self.assertNotIn(KEY[6:], json.dumps(answer))
        for item in self.directory.iterdir():
            self.assertNotIn(KEY.encode(), item.read_bytes())
        self.assertEqual([good["ok"], failed["error"]["code"], rejected["error"]["code"], missing["error"]["code"]],
                         [True, "refresh_failed", "refresh_failed", "credential_missing"])

    def test_a_response_that_repeats_the_key_is_refused_and_not_stored(self):
        key_echo = json.dumps({"data": {"label": KEY}}).encode()
        answer_key, transport_key = self.refresh(key_echo)
        self.assertEqual((answer_key["error"]["code"], answer_key["error"]["message"].split(";")[0],
                          len(transport_key.calls)),
                         ("refresh_failed", "the OpenRouter scan failed: credential_exposure", 1))
        self.assertNotIn(KEY.encode(), self.path.read_bytes())
        self.assertNotIn(KEY, json.dumps(answer_key))

        echoed = json.dumps({"data": [{"id": KEY, "pricing": {"prompt": "0", "completion": "0"}}],
                             "total_count": 1, "links": {}}).encode()
        answer_models, transport_models = self.refresh(
            transport=SequenceTransport((200, b'{"data": {}}'), (200, echoed)), hours=1)
        self.assertEqual((answer_models["error"]["code"], answer_models["error"]["message"].split(";")[0],
                          len(transport_models.calls)),
                         ("refresh_failed", "the OpenRouter scan failed: credential_exposure", 2))
        self.assertNotIn(KEY.encode(), self.path.read_bytes())
        self.assertNotIn(KEY, json.dumps(answer_models))

    def test_a_rejected_key_at_key_check_is_credential_invalid_without_fetching_catalog(self):
        self.refresh(body(m=PAID, f=FREE))
        before = digest(self.path)
        for status in (401, 403):
            with self.subTest(status=status):
                answer, transport = self.refresh(
                    transport=Transport(b'{"error": {"message": "Invalid"}}', status=status), hours=2)
                self.assertEqual(answer, {
                    "api_version": "0.1", "ok": False, "command": "refresh",
                    "generated_at": "2026-11-01T14:00:00Z",
                    "error": {
                        "code": "credential_invalid",
                        "message": f"OPENROUTER_API_KEY was rejected by OpenRouter (HTTP {status}); "
                                   "no catalog snapshot was stored",
                        "remedy": "set OPENROUTER_API_KEY to a valid, active OpenRouter API key",
                        "provider": "openrouter",
                        "retryable": False,
                    }})
                self.assertEqual([call[0] for call in transport.calls], ["https://openrouter.ai/api/v1/key"])
                self.assertEqual(digest(self.path), before)
                self.assertNotIn(KEY, json.dumps(answer))

    def test_a_failed_key_check_is_refresh_failed_without_fetching_catalog(self):
        for transport, reason in (
                (Transport(error=TransportError("network_error")), "network_error"),
                (Transport(error=TransportError("response_too_large")), "response_too_large"),
                (Transport(b"{}", status=503), "http_status (HTTP 503)"),
                (Transport(b"not json"), "invalid_response"),
                (Transport(b"[]"), "invalid_response"),
                (Transport(b"null"), "invalid_response"),
                (Transport(bytes([255, 254])), "invalid_utf8"),
                (Transport(b"{}" + b" " * 65535), "response_too_large"),
                (SequenceTransport(HttpResponse(200, b"{}", (("Content-Type", "text/plain"),))),
                 "unsupported_media_type"),
                (SequenceTransport(HttpResponse(200, b"{}", (("Content-Type", "application/json"),
                                                           ("Content-Encoding", "gzip")))),
                 "unsupported_encoding"),
                (SequenceTransport(HttpResponse(200, "not-bytes", (("Content-Type", "application/json"),))),
                 "invalid_response"),
                (SequenceTransport("not-http-response"), "invalid_response")):
            with self.subTest(reason=reason):
                answer, used = self.refresh(transport=transport)
                self.assertEqual(len(used.calls), 1)
                self.assertEqual(answer, {
                    "api_version": "0.1", "ok": False, "command": "refresh", "generated_at": "2026-11-01T12:00:00Z",
                    "error": {"code": "refresh_failed", "retryable": True, "provider": "openrouter",
                              "message": f"the OpenRouter scan failed: {reason}; a request was attempted with "
                                         "the key of OPENROUTER_API_KEY; stored history is untouched"}})

    def test_a_failed_scan_is_refresh_failed_with_the_acquisition_reason(self):
        for second, reason in (
                (TransportError("network_error"), "network_error"),
                (TransportError("response_too_large"), "response_too_large"),
                ((401, body(m=PAID)), "http_status (HTTP 401)"),
                ((503, body(m=PAID)), "http_status (HTTP 503)"),
                ((200, b"{}"), "catalog_rejected"),
                ((200, body()), "empty_catalog"),
                ((200, bytes([255, 254])), "invalid_utf8")):
            with self.subTest(reason=reason):
                transport = SequenceTransport((200, b'{"data": {}}'), second)
                answer, _ = self.refresh(transport=transport)
                self.assertEqual(len(transport.calls), 2)
                self.assertEqual(answer, {
                    "api_version": "0.1", "ok": False, "command": "refresh", "generated_at": "2026-11-01T12:00:00Z",
                    "error": {"code": "refresh_failed", "retryable": True, "provider": "openrouter",
                              "message": f"the OpenRouter scan failed: {reason}; a request was attempted with "
                                         "the key of OPENROUTER_API_KEY; stored history is untouched"}})

    def test_a_failed_scan_leaves_stored_history_untouched(self):
        self.refresh(body(m=PAID, f=FREE))
        before = digest(self.path)
        now = T0 + 2 * HOUR
        asked = json.dumps([api.price("m", self.path, now=now), api.free(self.path, now=now)], sort_keys=True)
        for transport, code in (
                (Transport(error=TransportError("network_error")), "refresh_failed"),
                (Transport(b"{}", status=401), "credential_invalid"),
                (SequenceTransport((200, b'{"data": {}}'), (401, body(m=CHEAP))), "refresh_failed"),
                (Transport(b"{}"), "refresh_failed"),
                (Transport(body(m=CHEAP), status=500), "refresh_failed"),
                (Transport(body()), "refresh_failed")):
            answer, _ = self.refresh(transport=transport, hours=1)
            self.assertEqual(answer["error"]["code"], code)
        self.assertEqual(digest(self.path), before)
        self.assertEqual(json.dumps([api.price("m", self.path, now=now), api.free(self.path, now=now)],
                                    sort_keys=True), asked)

    def test_a_first_refresh_that_fails_leaves_an_empty_database_that_answers_no_data(self):
        answer, _ = self.refresh(transport=Transport(error=TransportError("network_error")))
        self.assertEqual(answer["error"]["code"], "refresh_failed")
        self.assertTrue(self.path.is_file())
        for asked in (api.price("m", self.path, now=T0), api.free(self.path, now=T0), api.deals(self.path, now=T0)):
            self.assertEqual(asked["error"]["code"], "no_data")
        self.assertEqual(api.provider("openrouter", self.path, now=T0)["data"]["provider"]["state"], "unavailable")

    def test_a_database_that_cannot_be_opened_is_database_invalid_and_no_request_is_made(self):
        self.path.write_bytes(b"this is not a database, " * 64)
        before = digest(self.path)
        answer, transport = self.refresh(body(m=PAID))
        self.assertEqual((answer["error"]["code"], answer["error"]["retryable"], transport.calls),
                         ("database_invalid", False, []))
        self.assertEqual(digest(self.path), before)
        self.path.unlink()
        connection = storage.open_database(self.path)
        connection.execute("CREATE TABLE extra (x)")
        connection.close()
        answer, transport = self.refresh(body(m=PAID))
        self.assertEqual((answer["error"]["code"], transport.calls), ("database_invalid", []))
        (self.directory / "file").write_bytes(b"")
        answer, transport = self.refresh(body(m=PAID), database=self.directory / "file" / "mpw.sqlite3")
        self.assertEqual((answer["error"]["code"], transport.calls), ("database_invalid", []))

    def test_the_connection_is_closed_after_every_outcome(self):
        opened, opening = [], storage.open_database

        def keeping(path):
            opened.append(opening(path))
            return opened[-1]

        with mock.patch.object(storage, "open_database", side_effect=keeping):
            self.refresh(body(m=PAID))
            self.refresh(b"{}", hours=1)
            self.refresh(transport=Transport(b"{}", status=401), hours=2)
            self.refresh(transport=Transport(error=RuntimeError("secret detail")), hours=3)
        self.assertEqual(len(opened), 4)
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")

    def test_anything_else_is_internal_error_without_a_traceback(self):
        answer, _ = self.refresh(transport=Transport(error=RuntimeError("secret detail " + KEY)))
        self.assertEqual(answer["error"], {"code": "internal_error", "message": "unexpected RuntimeError",
                                           "retryable": False})
        times = iter([T0, T0 + HOUR, T0])                               # the clock goes back during the scan
        answer = api.refresh(self.path, transport=Transport(body(m=PAID)), clock=lambda: next(times))
        self.assertEqual(answer["error"], {"code": "internal_error", "message": "unexpected ValueError",
                                           "retryable": False})
        self.assertEqual(api.price("m", self.path, now=T0 + 2 * HOUR)["error"]["code"], "no_data")

    def test_a_clock_that_fails_or_gives_no_time_is_an_error_answer(self):
        def broken():
            raise RuntimeError("secret detail")

        answer = api.refresh(self.path, transport=Transport(body(m=PAID)), clock=broken)
        self.assertEqual(answer["error"], {"code": "internal_error", "message": "unexpected RuntimeError",
                                           "retryable": False})
        for wrong in (lambda: datetime(2026, 11, 1, 12, 0), lambda: "now"):
            answer = api.refresh(self.path, transport=Transport(body(m=PAID)), clock=wrong)
            self.assertEqual((answer["ok"], answer["command"], answer["error"]["code"]),
                             (False, "refresh", "invalid_argument"))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_the_seams_are_named_and_the_real_ones_are_the_default(self):
        with self.assertRaises(TypeError):
            api.refresh(self.path, Transport(body(m=PAID)))             # only by name
        made = []

        class Recording:
            def __init__(self):
                self.urls = []
                made.append(self)

            def get(self, url, **named):
                self.urls.append(url)
                return HttpResponse(200, body(m=PAID), (("Content-Type", "application/json"),))

        self.assertIs(refreshing.HttpsTransport, HttpsTransport)
        before = datetime.now(timezone.utc)
        with mock.patch.object(refreshing, "HttpsTransport", Recording):
            answer = api.refresh(self.path)
        after = datetime.now(timezone.utc)
        self.assertEqual((len(made), answer["ok"]), (1, True))
        self.assertEqual(made[0].urls, [
            "https://openrouter.ai/api/v1/key",
            "https://openrouter.ai/api/v1/models?output_modalities=all",
        ])
        self.assertTrue(before <= datetime.fromisoformat(answer["generated_at"].replace("Z", "+00:00")) <= after)

    def test_a_refresh_owns_its_one_write(self):
        written, writing = [], acquisition.write_snapshot

        def recording(connection, **named):
            written.append((named["provider"], len(named["observations"]), connection.in_transaction))
            return writing(connection, **named)

        with mock.patch.object(acquisition, "write_snapshot", side_effect=recording):
            self.refresh(body(m=PAID, f=FREE))
        self.assertEqual(written, [("openrouter", 2, False)])


class BoundaryTests(unittest.TestCase):
    def imports(self, module):
        found = set()
        for node in ast.walk(ast.parse(Path(module.__file__).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                found.update(f"{node.module}:{alias.name}" for alias in node.names)
        return found

    def test_the_module_imports_what_it_needs_and_nothing_else(self):
        self.assertEqual(self.imports(refreshing), {
            "__future__:annotations", "json", "os", "sqlite3", "collections.abc:Callable", "datetime:datetime",
            "datetime:timezone", "pathlib:Path", "model_price_watcher:storage",
            "model_price_watcher.acquisition:AcquisitionError", "model_price_watcher.acquisition:ScanResult",
            "model_price_watcher.acquisition:scan_openrouter",
            "model_price_watcher.transport:HttpResponse", "model_price_watcher.transport:HttpsTransport",
            "model_price_watcher.transport:HttpTransport", "model_price_watcher.transport:TransportError"})

    def test_refresh_is_the_only_function_of_the_interface_that_reaches_the_writer(self):
        tree = ast.parse(Path(api.__file__).read_text(encoding="utf-8"))
        users = {function.name for function in tree.body if isinstance(function, ast.FunctionDef)
                 for node in ast.walk(function) if isinstance(node, ast.Name) and node.id == "refreshing"}
        self.assertEqual(users, {"refresh"})


if __name__ == "__main__":
    unittest.main()
