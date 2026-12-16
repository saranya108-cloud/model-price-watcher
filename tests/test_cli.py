"""Phase B unit B5: the ``mpw`` command (interface spec section 10)."""

import ast
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, api, cli, storage
from model_price_watcher.models import SourceMetadata
from model_price_watcher.providers import openrouter as openrouter_parser

ROOT = Path(__file__).resolve().parents[1]
PAID, CHEAP, FREE = ("0.000002", "0.000006"), ("0.000001", "0.000006"), ("0", "0")
CAFE = "caf" + chr(233)                                    # not ASCII, and written here without an escape
WORDS = CAFE + " " + chr(0x6A21) + chr(0x578B)
ANSWER = {"api_version": "0.1", "ok": True, "command": "stand-in", "generated_at": "2026-11-01T12:00:00Z",
          "data": {"z": [1, {"b": None, "a": WORDS}], "a": {"y": True, "x": "2.5"}}}
WRITTEN = ('{"api_version":"0.1","command":"stand-in","data":{"a":{"x":"2.5","y":true},'
           '"z":[1,{"a":"' + WORDS + '","b":null}]},"generated_at":"2026-11-01T12:00:00Z","ok":true}' + chr(10))
REFUSED = {"api_version": "0.1", "ok": False, "command": "stand-in", "generated_at": "2026-11-01T12:00:00Z",
           "error": {"code": "no_data", "message": "none yet", "retryable": False}}
FUNCTIONS = ("refresh", "price", "free", "deals", "discounts", "promos", "batch", "providers", "provider")


def run(*line):
    out, err = io.StringIO(), io.StringIO()
    status = cli.main(list(line), stdout=out, stderr=err)
    return status, out.getvalue(), err.getvalue()


class CliCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / "mpw.sqlite3"
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("MPW_DB", None)
        os.environ.pop("OPENROUTER_API_KEY", None)

    def stored(self, *steps):
        """Write one OpenRouter snapshot per (hours before now, models) through the accepted parser."""
        connection = storage.open_database(self.path)
        try:
            for hours, models in steps:
                at = datetime.now(timezone.utc) - timedelta(hours=hours)
                made = {"data": [{"id": name, "pricing": {"prompt": rates[0], "completion": rates[1]}}
                                 for name, rates in models.items()]}
                source = SourceMetadata(acquisition.OPENROUTER_CATALOG_URL, {
                    "acquisition_contract": "openrouter-models-v1", "total_count": len(made["data"])})
                parsed = openrouter_parser.parse_catalog(json.dumps(made), observed_at=at, source=source)
                self.assertTrue(parsed.accepted, parsed.diagnostics)
                storage.write_snapshot(connection, provider="openrouter", started_at=at, completed_at=at,
                                       source=source, observations=parsed.observations)
        finally:
            connection.close()


class CallTests(CliCase):
    """Each command line calls one function of the interface, with what the line gives and nothing else."""

    def calls(self, *line):
        with mock.patch.multiple(api, **{name: mock.DEFAULT for name in FUNCTIONS}) as made:
            for function in made.values():
                function.return_value = ANSWER
            status, out, err = run(*line)
        self.assertEqual((status, out, err), (0, WRITTEN, ""))
        return [(name, function.call_args.args, function.call_args.kwargs)
                for name, function in made.items() if function.called]

    def test_the_table_of_section_10(self):
        for line, call in (
                (("refresh",), ("refresh", (None,), {})),
                (("price", "vendor/Model:free"), ("price", ("vendor/Model:free", None), {})),
                (("free",), ("free", (None,), {})),
                (("deals",), ("deals", (None,), {})),
                (("discount",), ("discounts", (), {})),
                (("promo",), ("promos", (), {})),
                (("batch",), ("batch", (), {})),
                (("provider",), ("providers", (None,), {})),
                (("status",), ("providers", (None,), {})),
                (("provider", "openrouter"), ("provider", ("openrouter", None), {}))):
            with self.subTest(line=line):
                self.assertEqual(self.calls("--json", *line), [call])

    def test_db_is_passed_as_the_database_wherever_it_stands(self):
        for line, call in (
                (("--db", "x.db", "--json", "free"), ("free", ("x.db",), {})),
                (("free", "--json", "--db", "x.db"), ("free", ("x.db",), {})),
                (("--json", "price", "--db=x.db", "m"), ("price", ("m", "x.db"), {})),
                (("refresh", "--db", "x.db", "--json"), ("refresh", ("x.db",), {})),
                (("deals", "--db=--json", "--json"), ("deals", ("--json",), {})),
                (("--json", "status", "--db=a=b"), ("providers", ("a=b",), {})),
                (("--db", "x.db", "provider", "--json", "openrouter"), ("provider", ("openrouter", "x.db"), {})),
                (("batch", "--db", "x.db", "--json"), ("batch", (), {}))):
            with self.subTest(line=line):
                self.assertEqual(self.calls(*line), [call])

    def test_the_text_of_price_is_passed_as_it_is(self):
        for text in ("vendor/Model:free", " m ", "a b", "MODEL", CAFE):
            with self.subTest(text=text):
                self.assertEqual(self.calls("price", text, "--json"), [("price", (text, None), {})])

    def test_no_line_sets_now_or_a_seam(self):
        with mock.patch.multiple(api, **{name: mock.DEFAULT for name in FUNCTIONS}) as made:
            for function in made.values():
                function.return_value = ANSWER
            for line in (("refresh",), ("price", "m"), ("free",), ("deals",), ("discount",), ("promo",),
                         ("batch",), ("provider",), ("status",), ("provider", "openrouter")):
                run(*line, "--db", "x.db")
        for name, function in made.items():
            for call in function.call_args_list:
                self.assertEqual(call.kwargs, {}, name)
                self.assertLessEqual(len(call.args), 2, name)


class OutputTests(CliCase):
    def test_json_is_the_return_value_with_sorted_keys_compact_separators_and_one_newline(self):
        with mock.patch.object(api, "free", return_value=ANSWER):
            self.assertEqual(run("free", "--json"), (0, WRITTEN, ""))
        self.assertEqual(cli.written(ANSWER) + "\n", WRITTEN)
        self.assertEqual(json.loads(WRITTEN), ANSWER)
        self.assertIn(WORDS, WRITTEN)                                   # written as itself, not escaped

    def test_the_exit_status_is_0_for_ok_1_for_an_error_and_2_for_a_line_that_cannot_be_read(self):
        with mock.patch.object(api, "deals", return_value=REFUSED):
            status, out, err = run("deals", "--json")
        self.assertEqual((status, json.loads(out), err, out.count("\n")), (1, REFUSED, "", 1))
        with mock.patch.object(api, "deals", return_value=REFUSED):
            status, out, err = run("deals")
        self.assertEqual((status, err), (1, ""))
        self.assertIn("code: no_data", out)
        with mock.patch.object(api, "deals", return_value=ANSWER):
            self.assertEqual(run("deals")[0], 0)
        self.assertEqual(run("dealz")[0], 2)

    def test_a_line_that_cannot_be_read_is_one_envelope_with_json_and_usage_on_standard_error_without(self):
        for line, why in (((), "no command is given"), (("dealz",), "unknown command dealz"),
                          (("price",), "price needs exactly one text"),
                          (("price", "a", "b"), "price needs exactly one text"),
                          (("free", "extra"), "free takes no further word"),
                          (("provider", "a", "b"), "provider takes no further word"),
                          (("discount", "x"), "discount takes no further word"),
                          (("dealz", "x"), "unknown command dealz"),
                          (("discounts",), "unknown command discounts"),
                          (("providers",), "unknown command providers"),
                          (("free", "--verbose"), "unknown option --verbose"),
                          (("-h",), "unknown option -h"), (("--help",), "unknown option --help"),
                          (("free", "--db"), "--db needs a path"), (("free", "--db="), "--db needs a path"),
                          (("free", "--db", ""), "--db needs a path"),
                          (("free", "--db", "-x"), "--db needs a path"),
                          (("free", "--db", "a", "--db=b"), "--db is given more than once"),
                          (("free", "--JSON"), "unknown option --JSON")):
            with self.subTest(line=line):
                with mock.patch.multiple(api, **{name: mock.DEFAULT for name in FUNCTIONS}) as made:
                    before = datetime.now(timezone.utc)
                    status, out, err = run("--json", *line)
                    plain = run(*line)
                    self.assertFalse([name for name, function in made.items() if function.called])
                self.assertEqual((status, err, out.count("\n"), out[-1]), (2, "", 1, "\n"))
                answer = json.loads(out)
                self.assertEqual(out, cli.written(answer) + "\n")
                self.assertEqual({key: value for key, value in answer.items() if key != "generated_at"}, {
                    "api_version": "0.1", "ok": False, "command": "mpw",
                    "error": {"code": "invalid_argument", "retryable": False, "message": f"{why}; {cli.USAGE}"}})
                made_at = datetime.fromisoformat(answer["generated_at"].replace("Z", "+00:00"))
                self.assertTrue(before <= made_at <= datetime.now(timezone.utc))
                self.assertEqual(plain, (2, "", f"mpw: {why}\n{cli.USAGE}\n"))

    def test_db_with_no_path_before_json_is_still_one_envelope(self):
        status, out, err = run("free", "--db", "--json")
        self.assertEqual((status, err, json.loads(out)["error"]["code"]), (2, "", "invalid_argument"))

    def test_the_answer_to_an_unreadable_line_is_the_interfaces_own(self):
        at = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(api.unreadable("why", now=at), {
            "api_version": "0.1", "ok": False, "command": "mpw", "generated_at": "2026-11-01T12:00:00Z",
            "error": {"code": "invalid_argument", "message": "why", "retryable": False}})

    def test_plain_text_has_the_same_content_in_the_order_of_the_answer(self):
        with mock.patch.object(api, "free", return_value=ANSWER):
            status, out, err = run("free")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(out, "api_version: 0.1\nok: yes\ncommand: stand-in\ngenerated_at: 2026-11-01T12:00:00Z\n"
                              "data:\n  z:\n    - 1\n    - b: none\n      a: " + WORDS + "\n"
                              "  a:\n    y: yes\n    x: 2.5\n")
        empty = dict(ANSWER, data={"rows": [], "coverage": {}, "n": 0, "no": False})
        with mock.patch.object(api, "free", return_value=empty):
            self.assertTrue(run("free")[1].endswith("data:\n  rows: none\n  coverage: none\n  n: 0\n  no: no\n"))

    def test_nothing_is_raised_and_nothing_else_is_written(self):
        with mock.patch.object(sys, "stdout", io.StringIO()) as out, mock.patch.object(sys, "stderr", io.StringIO()) \
                as err, mock.patch.object(sys, "argv", ["mpw", "batch", "--json"]):
            self.assertEqual(cli.main(), 0)                              # the real argument list and streams
        self.assertEqual((json.loads(out.getvalue())["command"], out.getvalue().count("\n"), err.getvalue()),
                         ("batch", 1, ""))


class EndToEndTests(CliCase):
    """The command on a stored database: what it prints is what the interface returns."""

    def both(self, *line, function, arguments=()):
        before = datetime.now(timezone.utc)
        status, out, err = run(*line, "--json", "--db", str(self.path))
        direct = function(*arguments)
        self.assertEqual((err, out.count("\n")), ("", 1))
        printed = json.loads(out)
        self.assertEqual(out, cli.written(printed) + "\n")
        made_at = datetime.fromisoformat(printed.pop("generated_at").replace("Z", "+00:00"))
        self.assertTrue(before <= made_at <= datetime.now(timezone.utc))
        direct.pop("generated_at")
        self.assertEqual(printed, direct)
        self.assertEqual(status, 0 if printed["ok"] else 1)
        return printed

    def every(self):
        return [self.both("price", "m", function=api.price, arguments=("m", self.path)),
                self.both("price", "zzz", function=api.price, arguments=("zzz", self.path)),
                self.both("free", function=api.free, arguments=(self.path,)),
                self.both("deals", function=api.deals, arguments=(self.path,)),
                self.both("discount", function=api.discounts), self.both("promo", function=api.promos),
                self.both("batch", function=api.batch),
                self.both("provider", function=api.providers, arguments=(self.path,)),
                self.both("status", function=api.providers, arguments=(self.path,)),
                self.both("provider", "openrouter", function=api.provider, arguments=("openrouter", self.path)),
                self.both("provider", "nobody", function=api.provider, arguments=("nobody", self.path))]

    def test_every_command_on_fresh_data(self):
        self.stored((3, {"m": PAID, "f": FREE, "went": FREE}), (1, {"m": CHEAP, "f": FREE, "went": PAID}))
        match, suggested, free, deals, *_, known, unknown = self.every()
        self.assertEqual(match["data"]["offer"]["groups"][0]["prices"][0]["amount"], "1")
        self.assertEqual(suggested["data"]["suggestions"], {"offering_ids": [], "total": 0})
        self.assertEqual(([row["offering_id"] for row in free["data"]["rows"]],
                          [row["offering_id"] for row in free["data"]["ended"]]), (["f"], ["went"]))
        self.assertEqual([row["offering_id"] for row in deals["data"]["rows"]], ["m"])
        self.assertEqual((known["data"]["provider"]["state"], unknown["error"]["code"]),
                         ("supported", "invalid_argument"))

    def test_every_command_without_a_database_and_on_an_empty_one(self):
        for prepare in (lambda: None, lambda: self.path.write_bytes(b""),
                        lambda: (self.path.unlink(), storage.open_database(self.path).close())):
            prepare()
            names = sorted(item.name for item in self.directory.iterdir())
            answers = self.every()
            self.assertEqual([answer["error"]["code"] for answer in answers[:4]], ["no_data"] * 4)
            self.assertEqual([answer["ok"] for answer in answers[4:10]], [True] * 6)
            self.assertEqual(answers[9]["data"]["provider"]["state"], "unavailable")
            self.assertEqual(sorted(item.name for item in self.directory.iterdir()), names)

    def test_stale_data_gives_empty_lists_and_exit_status_0(self):
        self.stored((30, {"m": PAID, "f": FREE}), (25, {"m": CHEAP, "f": FREE}))
        match, _, free, deals, *_ = self.every()
        self.assertEqual((match["data"]["offer"]["groups"], free["data"]["rows"], deals["data"]["rows"]),
                         (None, [], []))
        self.assertEqual(deals["data"]["coverage"]["openrouter"]["state"], "stale")

    def test_db_comes_before_the_variable(self):
        self.stored((1, {"m": PAID}))
        os.environ["MPW_DB"] = str(self.directory / "other.sqlite3")
        self.assertEqual(json.loads(run("price", "m", "--json")[1])["error"]["code"], "no_data")
        self.assertEqual(json.loads(run("price", "m", "--json", "--db", str(self.path))[1])["data"]["kind"], "match")
        os.environ["MPW_DB"] = str(self.path)
        self.assertEqual(json.loads(run("price", "m", "--json")[1])["data"]["kind"], "match")

    def test_a_query_touches_no_network_and_leaves_the_database_as_it_was(self):
        self.stored((2, {"m": PAID, "f": FREE}), (1, {"m": CHEAP, "f": FREE}))
        before = self.path.read_bytes()
        with mock.patch("model_price_watcher.transport.HttpsTransport.get", side_effect=AssertionError("network")), \
                mock.patch("http.client.HTTPSConnection", side_effect=AssertionError("network")), \
                mock.patch("socket.socket", side_effect=AssertionError("network")), \
                mock.patch.object(storage, "write_snapshot", side_effect=AssertionError("write")), \
                mock.patch.object(acquisition, "write_snapshot", side_effect=AssertionError("write")):
            self.every()
            for line in (("price", "m"), ("free",), ("deals",), ("status",), ("batch",)):
                self.assertEqual(run(*line, "--db", str(self.path))[0], 0)
        self.assertEqual(self.path.read_bytes(), before)

    def test_refresh_without_a_key_makes_no_request_and_creates_nothing(self):
        path = self.directory / "new" / "mpw.sqlite3"
        with mock.patch("model_price_watcher.transport.HttpsTransport.get", side_effect=AssertionError("network")):
            status, out, err = run("refresh", "--json", "--db", str(path))
            plain = run("refresh", "--db", str(path))
        self.assertEqual((status, err, json.loads(out)["error"]["code"]), (1, "", "credential_missing"))
        self.assertEqual((plain[0], plain[2]), (1, ""))
        self.assertIn("code: credential_missing", plain[1])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_refresh_with_a_key_says_that_it_was_sent_and_never_shows_it(self):
        os.environ["OPENROUTER_API_KEY"] = "sk-or-test-0123456789"
        content = json.dumps({"data": [{"id": "m", "pricing": {"prompt": "0.000002", "completion": "0"}}],
                              "total_count": 1, "links": {}}).encode()
        sent = []

        def get(self, url, **named):
            sent.append(named["headers"]["Authorization"])
            from model_price_watcher.transport import HttpResponse
            return HttpResponse(200, content, (("Content-Type", "application/json"),))

        with mock.patch("model_price_watcher.transport.HttpsTransport.get", get):
            status, out, err = run("refresh", "--json", "--db", str(self.path))
            plain = run("refresh", "--db", str(self.path))
        self.assertEqual((status, err, sent), (0, "", ["Bearer sk-or-test-0123456789"] * 4))
        (entry,) = json.loads(out)["data"]["providers"]
        self.assertEqual((entry["result"], entry["snapshot_id"], entry["observation_count"],
                          entry["key_sent"], entry["key_verified"]),
                         ("ok", 1, 1, True, True))
        self.assertIn("key_verified: yes", plain[1])
        self.assertIn("key_sent: yes", plain[1])
        self.assertNotIn("sk-or-test", out + plain[1])
        self.assertEqual(json.loads(run("price", "m", "--json", "--db", str(self.path))[1])["data"]["kind"], "match")

    def test_refresh_with_rejected_key_exits_1_with_credential_invalid_and_never_shows_it(self):
        os.environ["OPENROUTER_API_KEY"] = "sk-or-test-0123456789"
        urls = []

        def get(self, url, **named):
            urls.append(url)
            from model_price_watcher.transport import HttpResponse
            return HttpResponse(401, b'{"error": {"message": "Invalid credentials"}}',
                                (("Content-Type", "application/json"),))

        with mock.patch("model_price_watcher.transport.HttpsTransport.get", get):
            status, out, err = run("refresh", "--json", "--db", str(self.path))
            plain = run("refresh", "--db", str(self.path))
        self.assertEqual((status, err, urls), (1, "", ["https://openrouter.ai/api/v1/key"] * 2))
        answer = json.loads(out)
        self.assertEqual((answer["ok"], answer["error"]["code"], answer["error"]["retryable"]),
                         (False, "credential_invalid", False))
        self.assertEqual((plain[0], plain[2]), (1, ""))
        self.assertIn("code: credential_invalid", plain[1])
        self.assertNotIn("sk-or-test", out + plain[1])
        self.assertEqual(json.loads(run("price", "m", "--json", "--db", str(self.path))[1])["error"]["code"],
                         "no_data")


class BoundaryTests(unittest.TestCase):
    def test_the_command_line_module_imports_only_the_interface(self):
        found = set()
        for node in ast.walk(ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                found.update(f"{node.module}:{alias.name}" for alias in node.names)
        self.assertEqual(found, {"__future__:annotations", "json", "sys", "model_price_watcher:api"})

    def test_the_console_entry_point_is_declared_and_nothing_else_about_packaging_changes(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(project, {
            "project": {"name": "model-price-watcher", "version": "0.1.0",
                        "description": "Offline catalog price normalization", "requires-python": ">=3.11",
                        "dependencies": [], "scripts": {"mpw": "model_price_watcher.cli:entry"}},
            "tool": {"setuptools": {"packages": {"find": {"where": ["src"]}}}}})

    def test_the_module_runs_as_a_program_and_exits_with_the_status(self):
        environment = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1",
                           PYTHONIOENCODING="ascii")
        environment.pop("OPENROUTER_API_KEY", None)
        for line, status, code in ((("batch",), 0, None), (("dealz",), 2, "invalid_argument"),
                                   (("refresh", "--db", os.devnull + "/x/mpw.sqlite3"), 1, "credential_missing")):
            with self.subTest(line=line):
                done = subprocess.run([sys.executable, "-m", "model_price_watcher.cli", "--json", *line],
                                      capture_output=True, env=environment, timeout=60)
                self.assertEqual((done.returncode, done.stderr, done.stdout.count(b"\n")), (status, b"", 1))
                answer = json.loads(done.stdout.decode("utf-8"))
                self.assertEqual(answer["ok"] or answer["error"]["code"], True if code is None else code)
        for json_option, stream in ((("--json",), "stdout"), ((), "stderr")):       # UTF-8 whatever the locale
            done = subprocess.run([sys.executable, "-m", "model_price_watcher.cli", *json_option, CAFE],
                                  capture_output=True, env=environment, timeout=60)
            self.assertEqual(done.returncode, 2)
            self.assertIn(("unknown command " + CAFE).encode("utf-8"), getattr(done, stream))


if __name__ == "__main__":
    unittest.main()
