"""Tests for the Hermes Agent v2 plugin (`integrations/hermes/` and root manifest/shim)."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, storage
from model_price_watcher.models import SourceMetadata
from model_price_watcher.providers import openrouter as openrouter_parser

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from integrations.hermes import SKILL_PATH, register  # noqa: E402
from integrations.hermes import commands as hermes_commands  # noqa: E402
from integrations.hermes import formatting as hermes_formatting  # noqa: E402
from integrations.hermes import runner as hermes_runner  # noqa: E402
from integrations.hermes import schemas as hermes_schemas  # noqa: E402
from integrations.hermes import tools as hermes_tools  # noqa: E402

PAID = ("0.000002", "0.000006")
CHEAP = ("0.000001", "0.000006")
FREE = ("0", "0")
FREE_EXTRA = ("0", "0", ("image", "0.01"))


class MockPluginContext:
    """Minimal stand-in for Hermes PluginContext."""

    def __init__(self, db_path: str = ""):
        self.db_path = db_path
        self.tools: dict[str, dict] = {}
        self.commands: dict[str, dict] = {}
        self.skills: list[tuple[str, str]] = []
        self.config_calls: list[str] = []

    def get_config(self, key: str, default: object = "") -> object:
        self.config_calls.append(key)
        if key == "db_path":
            return self.db_path
        return default

    def register_tool(self, *, name: str, toolset: str, schema: dict, handler) -> None:
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler}

    def register_command(self, *, name: str, handler, description: str = "", args_hint: str = "") -> None:
        self.commands[name] = {
            "handler": handler,
            "description": description,
            "args_hint": args_hint,
        }

    def register_skill(self, name: str, skill_path: str) -> None:
        self.skills.append((name, skill_path))


def _strip_yaml_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        return text[1:-1]
    return text


def _parse_simple_plugin_yaml(content: str) -> dict:
    """Minimal stdlib parser tailored for Hermes plugin.yaml validation without PyYAML."""
    lines = [line.rstrip("\n") for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]
    data: dict = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        assert not line.startswith(" "), f"Unexpected indentation: {line}"
        key, sep, rest = line.partition(":")
        assert sep == ":", f"Expected key: value on line: {line}"
        key = key.strip()
        rest = rest.strip()
        if rest:
            if rest == "true":
                data[key] = True
            elif rest == "false":
                data[key] = False
            elif rest.isdigit():
                data[key] = int(rest)
            else:
                data[key] = _strip_yaml_quotes(rest)
            i += 1
            continue

        i += 1
        if i < len(lines) and lines[i].startswith("  - "):
            items = []
            while i < len(lines) and lines[i].startswith("  "):
                sub = lines[i]
                if sub.startswith("  - "):
                    body = sub[4:].strip()
                    if ":" in body:
                        k, _, v = body.partition(":")
                        obj: dict = {k.strip(): _strip_yaml_quotes(v)}
                        i += 1
                        while i < len(lines) and lines[i].startswith("    "):
                            sk, _, sv = lines[i].strip().partition(":")
                            sv_clean = _strip_yaml_quotes(sv)
                            if sv_clean == "true":
                                obj[sk.strip()] = True
                            elif sv_clean == "false":
                                obj[sk.strip()] = False
                            else:
                                obj[sk.strip()] = sv_clean
                            i += 1
                        items.append(obj)
                    else:
                        items.append(_strip_yaml_quotes(body))
                        i += 1
                else:
                    break
            data[key] = items
        else:
            mapping: dict = {}
            while i < len(lines) and lines[i].startswith("  "):
                sub_key, _, sub_rest = lines[i].strip().partition(":")
                sub_key = sub_key.strip()
                sub_rest = sub_rest.strip()
                i += 1
                if sub_rest:
                    mapping[sub_key] = _strip_yaml_quotes(sub_rest)
                else:
                    nested: dict = {}
                    while i < len(lines) and lines[i].startswith("    "):
                        nk, _, nv = lines[i].strip().partition(":")
                        nested[nk.strip()] = _strip_yaml_quotes(nv)
                        i += 1
                    mapping[sub_key] = nested
            data[key] = mapping
    return data


def _populate_openrouter_db(path: Path, *steps: tuple[datetime, dict]) -> None:
    """Populate a temporary SQLite DB with OpenRouter snapshots through the accepted parser."""
    connection = storage.open_database(path)
    try:
        for observed_at, models in steps:
            payload = {
                "data": [
                    {
                        "id": name,
                        "pricing": {"prompt": rates[0], "completion": rates[1], **dict(rates[2:3])},
                    }
                    for name, rates in models.items()
                ]
            }
            source = SourceMetadata(
                acquisition.OPENROUTER_CATALOG_URL,
                {"acquisition_contract": "openrouter-models-v1", "total_count": len(payload["data"])},
            )
            parsed = openrouter_parser.parse_catalog(json.dumps(payload), observed_at=observed_at, source=source)
            if not parsed.accepted:
                raise AssertionError(parsed.diagnostics)
            storage.write_snapshot(
                connection,
                provider="openrouter",
                started_at=observed_at,
                completed_at=observed_at,
                source=source,
                observations=parsed.observations,
            )
    finally:
        connection.close()


class ManifestAndStaticBoundaryTests(unittest.TestCase):
    def test_plugin_yaml_fields_and_tool_parity(self):
        manifest_path = ROOT / "plugin.yaml"
        self.assertTrue(manifest_path.is_file())
        manifest = _parse_simple_plugin_yaml(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "model-price-watcher")
        self.assertEqual(manifest["version"], "0.1.1")
        self.assertEqual(manifest["manifest_version"], 2)
        self.assertEqual(manifest["api_version"], 1)
        self.assertEqual(manifest["license"], "MIT")
        self.assertEqual(manifest["homepage"], "https://github.com/saranya108-cloud/model-price-watcher")
        self.assertIn("Model Price Watcher", manifest["description"])
        self.assertEqual(manifest["tags"], ["pricing", "openrouter", "local-first", "cost-tracking"])
        self.assertEqual(
            manifest["provides_tools"],
            ["mpw_status", "mpw_price", "mpw_free", "mpw_deals", "mpw_watchlist", "mpw_refresh"],
        )
        self.assertEqual(set(manifest["provides_tools"]), set(hermes_schemas.TOOL_SCHEMAS))

        req = manifest["requires_env"]
        self.assertEqual(len(req), 1)
        self.assertEqual(req[0]["name"], "OPENROUTER_API_KEY")
        self.assertIs(req[0]["secret"], True)
        self.assertEqual(req[0]["url"], "https://openrouter.ai/keys")
        self.assertIn("does not allow scraping", req[0]["description"])
        self.assertIn("/api/v1/key", req[0]["description"])
        self.assertIn("/api/v1/models", req[0]["description"])

        db_cfg = manifest["config_schema"]["db_path"]
        self.assertEqual(db_cfg["type"], "str")
        self.assertEqual(db_cfg["default"], "")
        self.assertEqual(db_cfg["label"], "Database path")

    def test_after_install_and_skill_disclaimers_and_rules(self):
        after_install = (ROOT / "after-install.md").read_text(encoding="utf-8")
        for needle in (
            "does not allow web scraping",
            "/api/v1/key",
            "/api/v1/models",
            "credential_invalid",
            "Per-account catalog filtering",
            "uncommented",
            "at least 2 snapshots",
            "OPENROUTER_API_KEY",
            "~/.hermes/.env",
            "never stores it in SQLite",
            "/mpw refresh",
            "/mpw status",
            "/mpw key",
            "/price <model>",
            "/free",
            "/deals",
            "/provider [id]",
            "not a guarantee",
        ):
            self.assertIn(needle, after_install)

        self.assertTrue(SKILL_PATH.is_file())
        skill_text = SKILL_PATH.read_text(encoding="utf-8")
        self.assertTrue(skill_text.startswith("---\n"))
        self.assertIn("name: model-price-watcher", skill_text)
        self.assertIn("description:", skill_text)
        for needle in (
            "verified",
            "qualified",
            "possible",
            "usage_limit_unknown",
            "additional_charges_unresolved",
            "partial_zero_rate_only",
            "free_since",
            "none stated",
            "not a guarantee of free execution",
            "observed_price_decrease",
            "mpw_refresh",
            "does not allow web scraping",
            "/api/v1/key",
            "credential_invalid",
            "per-account catalog filtering",
            "uncommented",
            "at least 2 snapshots",
            "~/.hermes/.env",
            "MEMORY.md",
        ):
            self.assertIn(needle, skill_text)

    def test_ast_boundary_only_stdlib_integrations_and_optional_secret_scope(self):
        targets = [ROOT / "__init__.py", *sorted((ROOT / "integrations").rglob("*.py"))]
        allowed_roots = set(sys.stdlib_module_names) | {"integrations", "agent"}

        for path in targets:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(top, allowed_roots, f"Disallowed import {alias.name} in {path}")
                        self.assertNotEqual(top, "model_price_watcher")
                        if top == "agent":
                            self.assertEqual(alias.name, "agent.secret_scope")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        continue
                    module = node.module or ""
                    top = module.split(".")[0]
                    self.assertIn(top, allowed_roots, f"Disallowed from-import {module} in {path}")
                    self.assertNotEqual(top, "model_price_watcher")
                    if top == "agent":
                        self.assertEqual(module, "agent.secret_scope")
                        self.assertEqual(
                            {alias.name for alias in node.names},
                            {"UnscopedSecretError", "get_secret"},
                        )

        init_body = ast.parse((ROOT / "integrations" / "__init__.py").read_text(encoding="utf-8")).body
        self.assertEqual(len(init_body), 1)
        self.assertIsInstance(init_body[0], ast.Expr)
        self.assertIsInstance(init_body[0].value, ast.Constant)
        self.assertIsInstance(init_body[0].value.value, str)

    def test_root_init_import_does_not_import_model_price_watcher(self):
        before = {name for name in sys.modules if name == "model_price_watcher" or name.startswith("model_price_watcher.")}
        spec = importlib.util.spec_from_file_location("mpw_hermes_root_shim_test", ROOT / "__init__.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.register))
        after = {name for name in sys.modules if name == "model_price_watcher" or name.startswith("model_price_watcher.")}
        self.assertEqual(after, before)

    def test_plugin_guard_clean_scan_no_secret_shaped_literals(self):
        """Ensure Phase C files contain no sk-* or hardcoded_secret-shaped literals that trigger caution."""
        targets = [
            ROOT / "README.md",
            ROOT / "plugin.yaml",
            ROOT / "after-install.md",
            ROOT / "__init__.py",
            *sorted((ROOT / "integrations").rglob("*")),
            Path(__file__),
        ]
        sk_re = re.compile("s" + "k-" + r"[A-Za-z0-9_-]{3,}")
        assign_re = re.compile(
            r"(?:api[_-]?key|token|sec" + r"ret|pass" + r"word)\s*[=:]\s*[\"']"
            r"(?![A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+[\"'])[A-Za-z0-9+/=_-]{20,}",
            re.IGNORECASE,
        )
        for path in targets:
            if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(sk_re.search(text), f"Token prefix in {path}")
            self.assertIsNone(assign_re.search(text), f"Hardcoded credential shape in {path}")


class RegistrationAndConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def test_register_via_root_shim_registers_tools_commands_and_skill(self):
        spec = importlib.util.spec_from_file_location("mpw_hermes_root_entry_test", ROOT / "__init__.py")
        assert spec is not None and spec.loader is not None
        root_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(root_mod)

        ctx = MockPluginContext()
        root_mod.register(ctx)

        self.assertEqual(
            list(ctx.tools),
            ["mpw_status", "mpw_price", "mpw_free", "mpw_deals", "mpw_watchlist", "mpw_refresh"],
        )
        for tool in ctx.tools.values():
            self.assertEqual(tool["toolset"], "model_price_watcher")
            self.assertIs(tool["schema"]["parameters"]["additionalProperties"], False)

        self.assertEqual(
            set(ctx.commands),
            {"price", "free", "deals", "watchlist", "provider", "discount", "promo", "batch", "mpw"},
        )
        self.assertNotIn("status", ctx.commands)
        self.assertEqual(ctx.commands["price"]["args_hint"], "<offering_id_or_query>")
        self.assertEqual(ctx.commands["provider"]["args_hint"], "[provider_id]")
        self.assertEqual(ctx.commands["mpw"]["args_hint"], "[status | refresh | key | help]")

        self.assertEqual(len(ctx.skills), 1)
        skill_name, skill_path = ctx.skills[0]
        self.assertEqual(skill_name, "model-price-watcher")
        self.assertTrue(Path(skill_path).is_file())
        self.assertEqual(Path(skill_path).resolve(), SKILL_PATH.resolve())

    def test_per_call_db_path_resolution_and_kwargs_tolerance(self):
        now = datetime.now(timezone.utc) - timedelta(hours=1)
        db1 = self.dir / "one.sqlite3"
        db2 = self.dir / "two.sqlite3"
        _populate_openrouter_db(db1, (now, {"alpha/model": PAID}))
        _populate_openrouter_db(db2, (now, {"beta/model": CHEAP}))

        ctx = MockPluginContext(db_path=str(db1))
        register(ctx)

        res1 = json.loads(ctx.tools["mpw_price"]["handler"]({"query": "alpha/model"}, session_id="s1", user="u"))
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["data"]["kind"], "match")
        self.assertEqual(res1["data"]["offer"]["offering_id"], "alpha/model")

        ctx.db_path = str(db2)
        res2 = json.loads(ctx.tools["mpw_price"]["handler"]({"query": "alpha/model"}, extra=True))
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["data"]["kind"], "suggestions")

        cmd_out = ctx.commands["price"]["handler"]("beta/model", session_id="s2", channel="cli")
        self.assertIn("Offering: beta/model", cmd_out)
        self.assertIn("$1 USD / 1,000,000 token", cmd_out)

        for name, tool in ctx.tools.items():
            raw = tool["handler"](None, session_id="s", unexpected=1)
            parsed = json.loads(raw)
            self.assertIsInstance(parsed["ok"], bool, name)
        for name, cmd in ctx.commands.items():
            text = cmd["handler"]("", session_id="s", unexpected=1)
            self.assertIsInstance(text, str, name)

    def test_tool_argument_validation_and_empty_db_path_fallback(self):
        now = datetime.now(timezone.utc) - timedelta(hours=1)
        db = self.dir / "env.sqlite3"
        _populate_openrouter_db(db, (now, {"env/model": PAID}))

        ctx = MockPluginContext(db_path="   ")
        register(ctx)
        with mock.patch.dict(os.environ, {"MPW_DB": str(db)}):
            res = json.loads(ctx.tools["mpw_price"]["handler"]({"query": "env/model"}))
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["offer"]["offering_id"], "env/model")

        for bad_args in (
            ("mpw_price", {"query": ""}),
            ("mpw_price", {"query": "   "}),
            ("mpw_price", {"query": 123}),
            ("mpw_free", {"limit": 0}),
            ("mpw_free", {"limit": 201}),
            ("mpw_free", {"limit": True}),
            ("mpw_free", {"filter": 5}),
            ("mpw_deals", {"limit": -5}),
            ("mpw_status", {"check_key": "yes"}),
            ("mpw_status", {"provider": 42}),
        ):
            name, args = bad_args
            parsed = json.loads(ctx.tools[name]["handler"](args))
            self.assertFalse(parsed["ok"], bad_args)
            self.assertEqual(parsed["error"]["code"], "invalid_argument", bad_args)


class CredentialSecurityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def test_offline_commands_strip_openrouter_api_key_from_subprocess_env(self):
        parent_cred = "synth-parent-must-not-pass-123456"
        seen_envs: list[tuple[list[str], dict[str, str]]] = []
        fake_ok = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"api_version":"0.1","ok":true,"command":"batch","generated_at":"2026-11-01T00:00:00Z","data":{"rows":[],"coverage":{}}}',
            stderr="",
        )

        def spy_run(argv, **kwargs):
            seen_envs.append((list(argv), dict(kwargs["env"])))
            return fake_ok

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": parent_cred}), \
                mock.patch.object(hermes_runner.subprocess, "run", side_effect=spy_run):
            for cmd in (
                ["price", "m"],
                ["free"],
                ["deals"],
                ["provider"],
                ["provider", "openrouter"],
                ["status"],
                ["discount"],
                ["promo"],
                ["batch"],
            ):
                hermes_runner.run_mpw(cmd)

        self.assertEqual(len(seen_envs), 9)
        for argv, env in seen_envs:
            self.assertIn("-B", argv)
            self.assertEqual(env.get("PYTHONDONTWRITEBYTECODE"), "1")
            self.assertNotIn("OPENROUTER_API_KEY", env)
            self.assertNotIn(parent_cred, json.dumps(env))

    def test_unusable_key_refuses_refresh_without_subprocess_or_db(self):
        db = self.dir / "new" / "mpw.sqlite3"
        for bad_val in (
            None,
            "",
            "   ",
            "\t",
            "synth-bad\nx",
            "synth-" + chr(233),
            "synth-del" + chr(127),
            "synth-ctl" + chr(31),
        ):
            with self.subTest(bad_val=bad_val):
                with mock.patch.object(
                    hermes_runner.subprocess, "run", side_effect=AssertionError("must not spawn")
                ):
                    result = hermes_runner.run_mpw(
                        ["refresh"],
                        db_path=str(db),
                        secret_getter=lambda _name, k=bad_val: k,
                    )
                self.assertFalse(result["ok"])
                self.assertEqual(result["command"], "refresh")
                self.assertEqual(result["error"]["code"], "credential_missing")
                self.assertIs(result["key_checked"], True)
                self.assertIs(result["key_configured"], False)
                self.assertEqual(result["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)
                self.assertFalse(db.exists())
                self.assertFalse(db.parent.exists())

    def test_unscoped_secret_error_fails_closed_without_os_environ_fallback(self):
        class UnscopedSecretError(Exception):
            pass

        fallback_cred = "synth-env-fallback-forbidden-9876"

        def raise_unscoped(_name: str) -> str:
            raise UnscopedSecretError("OPENROUTER_API_KEY is outside active profile scope")

        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": fallback_cred}), \
                mock.patch.object(
                    hermes_runner.subprocess, "run", side_effect=AssertionError("must not spawn")
                ):
            status = hermes_runner.check_key_status(secret_getter=raise_unscoped)
            self.assertFalse(status["ok"])
            self.assertIs(status["key_checked"], True)
            self.assertIs(status["key_configured"], False)
            self.assertEqual(status["error"]["code"], "credential_scope_error")
            self.assertNotIn(fallback_cred, json.dumps(status))

            res = hermes_runner.run_mpw(["refresh"], db_path=str(self.dir / "x.sqlite3"), secret_getter=raise_unscoped)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"]["code"], "credential_scope_error")
            self.assertIs(res["key_checked"], True)
            self.assertIs(res["key_configured"], False)
            self.assertEqual(res["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)
            self.assertNotIn(fallback_cred, json.dumps(res))

            with mock.patch.object(
                hermes_runner,
                "get_secret",
                side_effect=hermes_runner.UnscopedSecretError("scoped out"),
            ):
                res2 = hermes_runner.run_mpw(["refresh"])
                self.assertFalse(res2["ok"])
                self.assertEqual(res2["error"]["code"], "credential_scope_error")
                self.assertNotIn(fallback_cred, json.dumps(res2))

    def test_valid_key_never_mutates_os_environ_and_is_never_leaked_in_outputs(self):
        sample_cred = "zx-xy-zxqw9876543210abcdef"
        parent_before = os.environ.get("OPENROUTER_API_KEY")

        key_status = hermes_runner.check_key_status(secret_getter=lambda _: sample_cred)
        self.assertTrue(key_status["ok"])
        self.assertIs(key_status["key_checked"], True)
        self.assertIs(key_status["key_configured"], True)
        self.assertIsNone(key_status["remedy"])
        self.assertEqual(
            set(key_status),
            {"ok", "key_variable", "key_checked", "key_configured", "disclaimer", "remedy"},
        )
        for fragment in (
            sample_cred,
            sample_cred[:3],
            sample_cred[:4],
            sample_cred[:6],
            sample_cred[-4:],
            sample_cred[-6:],
            str(len(sample_cred)),
        ):
            self.assertNotIn(fragment, json.dumps(key_status))

        leaked_stdout = json.dumps({
            "api_version": "0.1",
            "ok": False,
            "command": "refresh",
            "generated_at": "2026-11-01T00:00:00Z",
            "error": {"code": "refresh_failed", "message": f"echo {sample_cred}", "retryable": True},
        })
        seen_child_key = []

        def fake_run(argv, **kwargs):
            seen_child_key.append(kwargs["env"].get("OPENROUTER_API_KEY"))
            return subprocess.CompletedProcess(
                args=argv,
                returncode=1,
                stdout=leaked_stdout,
                stderr=f"stderr leak {sample_cred}",
            )

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENROUTER_API_KEY", None)
            with mock.patch.object(hermes_runner.subprocess, "run", side_effect=fake_run):
                handlers = hermes_tools.build_tool_handlers(
                    db_path_getter=lambda: None,
                    secret_getter=lambda _: sample_cred,
                )
                tool_json = handlers["mpw_refresh"]({})
                cmd_handlers = hermes_commands.build_command_handlers(
                    db_path_getter=lambda: None,
                    secret_getter=lambda _: sample_cred,
                )
                cmd_text = cmd_handlers["mpw"]("refresh")

            self.assertIsNone(os.environ.get("OPENROUTER_API_KEY"))

        self.assertEqual(seen_child_key, [sample_cred, sample_cred])
        self.assertNotIn(sample_cred, tool_json)
        self.assertIn("[REDACTED]", tool_json)
        self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, tool_json)
        self.assertNotIn(sample_cred, cmd_text)
        self.assertIn("[REDACTED]", cmd_text)
        self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, cmd_text)
        self.assertEqual(os.environ.get("OPENROUTER_API_KEY"), parent_before)

    def test_timeout_and_crash_redaction(self):
        crash_cred = "synth-crash-cred-val-abcdef"
        with mock.patch.object(
            hermes_runner.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["mpw"], timeout=1.5),
        ):
            res = hermes_runner.run_mpw(["refresh"], timeout=1.5, secret_getter=lambda _: crash_cred)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "refresh_timeout")
        self.assertIs(res["error"]["retryable"], True)
        self.assertEqual(res["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)
        self.assertNotIn(crash_cred, json.dumps(res))

        with mock.patch.object(
            hermes_runner.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                args=["mpw"], returncode=2, stdout="not-json", stderr=f"fatal {crash_cred}"
            ),
        ):
            res2 = hermes_runner.run_mpw(["refresh"], secret_getter=lambda _: crash_cred)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["error"]["code"], "cli_execution_error")
        self.assertIn("[REDACTED]", res2["error"]["message"])
        self.assertNotIn(crash_cred, json.dumps(res2))


class EndToEndSubprocessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.db_fresh = self.dir / "fresh.sqlite3"
        self.db_stale = self.dir / "stale.sqlite3"
        self.db_missing = self.dir / "missing.sqlite3"

        now = datetime.now(timezone.utc)
        t1 = now - timedelta(hours=4)
        t2 = now - timedelta(hours=1)
        extras = {f"vendor/extra-{i:02d}": PAID for i in range(22)}

        _populate_openrouter_db(
            self.db_fresh,
            (
                t1,
                {
                    "vendor/paid": PAID,
                    "vendor/verified:free": FREE,
                    "vendor/possible:free": FREE_EXTRA,
                    "vendor/was-free": FREE,
                    "vendor/dropped-paid": PAID,
                    "vendor/dropped-zero": PAID,
                    "vendor/gone": CHEAP,
                    **extras,
                },
            ),
            (
                t2,
                {
                    "vendor/paid": PAID,
                    "vendor/verified:free": FREE,
                    "vendor/possible:free": FREE_EXTRA,
                    "vendor/was-free": CHEAP,
                    "vendor/dropped-paid": CHEAP,
                    "vendor/dropped-zero": FREE,
                    **extras,
                },
            ),
        )

        _populate_openrouter_db(
            self.db_stale,
            (now - timedelta(hours=30), {"vendor/paid": PAID, "vendor/verified:free": FREE}),
            (now - timedelta(hours=25), {"vendor/paid": CHEAP, "vendor/verified:free": FREE}),
        )

    def _ctx(self, db_path: Path) -> MockPluginContext:
        ctx = MockPluginContext(db_path=str(db_path))
        register(ctx)
        return ctx

    def test_price_command_exact_absent_suggestions_and_stale(self):
        ctx = self._ctx(self.db_fresh)
        price_cmd = ctx.commands["price"]["handler"]

        self.assertIn("Usage: /price", price_cmd(""))

        paid_out = price_cmd("vendor/paid")
        self.assertIn("Offering: vendor/paid", paid_out)
        self.assertIn("input_tokens (list): $2 USD / 1,000,000 token", paid_out)
        self.assertIn("output_tokens (list): $6 USD / 1,000,000 token", paid_out)

        free_out = price_cmd("vendor/verified:free")
        self.assertIn("FREE assessment: verified", free_out)
        self.assertIn("usage_limit_unknown", free_out)
        self.assertIn("Free since:", free_out)
        self.assertIn("Stated end: none stated", free_out)
        self.assertIn("not a guarantee of free execution", free_out)

        gone_out = price_cmd("vendor/gone")
        self.assertIn("No current price is shown", gone_out)
        self.assertIn("absent_from_latest", gone_out)
        self.assertNotIn("$1 USD", gone_out)

        sug_out = price_cmd("vendor/extra")
        self.assertIn("No exact match for `vendor/extra`", sug_out)
        self.assertIn("Showing 20 of 22 matches", sug_out)
        self.assertNotIn("USD", sug_out)

        stale_ctx = self._ctx(self.db_stale)
        stale_out = stale_ctx.commands["price"]["handler"]("vendor/paid")
        self.assertIn("No current price is shown", stale_out)
        self.assertIn("stale", stale_out)
        self.assertIn("/mpw refresh", stale_out)
        self.assertNotIn("$1 USD", stale_out)

        missing_ctx = self._ctx(self.db_missing)
        missing_out = missing_ctx.commands["price"]["handler"]("vendor/paid")
        self.assertIn("no_data", missing_out)
        self.assertIn("/mpw refresh", missing_out)
        self.assertFalse(self.db_missing.exists())

    def test_free_command_fresh_and_stale(self):
        ctx = self._ctx(self.db_fresh)
        free_out = ctx.commands["free"]["handler"]("")
        self.assertIn("vendor/verified:free", free_out)
        self.assertIn("FREE assessment: verified", free_out)
        self.assertIn("vendor/possible:free", free_out)
        self.assertIn("FREE assessment: possible", free_out)
        self.assertIn("additional_charges_unresolved", free_out)
        self.assertIn("usage_limit_unknown", free_out)
        self.assertIn("$.uninterpreted[0]", free_out)
        self.assertIn("vendor/was-free: no_longer_free", free_out)
        self.assertIn("not a guarantee of free execution", free_out)

        stale_ctx = self._ctx(self.db_stale)
        stale_out = stale_ctx.commands["free"]["handler"]("")
        self.assertIn("older than 24 hours", stale_out)
        self.assertIn("/mpw refresh", stale_out)
        self.assertNotIn("vendor/verified:free", stale_out)

    def test_deals_command_strict_terminology_and_drop_to_zero_warnings(self):
        ctx = self._ctx(self.db_fresh)
        deals_out = ctx.commands["deals"]["handler"]("")
        self.assertIn("Observed price decrease", deals_out)
        self.assertNotIn("discount", deals_out.lower())
        self.assertNotIn("promotion", deals_out.lower())
        self.assertIn("vendor/dropped-paid", deals_out)
        self.assertIn("2 -> 1 (decrease)", deals_out)
        self.assertIn("vendor/dropped-zero", deals_out)
        self.assertIn("2 -> 0 (decrease)", deals_out)
        self.assertIn("FREE assessment: verified", deals_out)
        self.assertIn("usage_limit_unknown", deals_out)
        self.assertIn("free_usage_limit_unknown=1", deals_out)

    def test_provider_status_key_help_and_no_source_commands(self):
        ctx = self._ctx(self.db_fresh)
        provider_all = ctx.commands["provider"]["handler"]("")
        self.assertIn("openrouter: state=supported", provider_all)
        self.assertIn("cheaper_inference.public.standard: state=unavailable", provider_all)

        provider_one = ctx.commands["provider"]["handler"]("openrouter")
        self.assertIn("openrouter: state=supported", provider_one)
        self.assertNotIn("cheaper_inference.public.standard", provider_one)

        provider_bad = ctx.commands["provider"]["handler"]("unknown")
        self.assertIn("invalid_argument", provider_bad)

        status_cred = "synth-status-cred-123"
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": status_cred}):
            mpw_status = ctx.commands["mpw"]["handler"]("status")
            self.assertIn("openrouter: state=supported", mpw_status)
            self.assertIn("configured: yes", mpw_status)
            self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, mpw_status)
            self.assertNotIn(status_cred, mpw_status)

            with mock.patch.object(
                hermes_runner.subprocess, "run", side_effect=AssertionError("key check must be offline")
            ):
                mpw_key = ctx.commands["mpw"]["handler"]("key")
            self.assertIn("configured: yes", mpw_key)
            self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, mpw_key)
            self.assertNotIn(status_cred, mpw_key)

        help_out = ctx.commands["mpw"]["handler"]("help")
        self.assertIn("/mpw refresh", help_out)
        self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, help_out)

        for cmd_name in ("discount", "promo", "batch"):
            out = ctx.commands[cmd_name]["handler"]("")
            self.assertIn("No supported source yet.", out)
            self.assertIn("no_source", out)

    def test_all_five_llm_tools_end_to_end(self):
        ctx = self._ctx(self.db_fresh)

        status_res = json.loads(ctx.tools["mpw_status"]["handler"]({"provider": "openrouter", "check_key": True}))
        self.assertTrue(status_res["ok"])
        self.assertEqual(status_res["data"]["provider"]["state"], "supported")
        self.assertIn("key_status", status_res)
        self.assertEqual(status_res["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)

        status_no_key = json.loads(ctx.tools["mpw_status"]["handler"]({"check_key": False}))
        self.assertTrue(status_no_key["ok"])
        self.assertNotIn("key_status", status_no_key)
        self.assertEqual(status_no_key["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)

        price_res = json.loads(ctx.tools["mpw_price"]["handler"]({"query": "vendor/possible:free"}))
        self.assertTrue(price_res["ok"])
        self.assertEqual(price_res["data"]["offer"]["groups"][0]["free"]["assurance"], "possible")

        free_res = json.loads(ctx.tools["mpw_free"]["handler"]({"limit": 1, "filter": "possible"}))
        self.assertTrue(free_res["ok"])
        self.assertEqual(free_res["data"]["total_rows"], 3)
        self.assertEqual(free_res["data"]["total_ended"], 1)
        self.assertEqual(free_res["data"]["matched_rows"], 1)
        self.assertEqual(len(free_res["data"]["rows"]), 1)
        self.assertEqual(free_res["data"]["rows"][0]["offering_id"], "vendor/possible:free")
        self.assertEqual(
            [w["code"] for w in free_res["data"]["rows"][0]["groups"][0]["free"]["warnings"]],
            ["additional_charges_unresolved", "usage_limit_unknown"],
        )

        deals_res = json.loads(ctx.tools["mpw_deals"]["handler"]({"limit": 1, "filter": "dropped-zero"}))
        self.assertTrue(deals_res["ok"])
        self.assertEqual(deals_res["data"]["total_rows"], 2)
        self.assertEqual(deals_res["data"]["matched_rows"], 1)
        self.assertEqual(deals_res["data"]["not_listed"]["free_usage_limit_unknown"], 1)
        self.assertEqual(len(deals_res["data"]["rows"]), 1)
        row = deals_res["data"]["rows"][0]
        self.assertEqual(row["offering_id"], "vendor/dropped-zero")
        self.assertEqual(row["groups"][0]["free"]["warnings"][0]["code"], "usage_limit_unknown")

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OPENROUTER_API_KEY", None)
            refresh_missing = json.loads(ctx.tools["mpw_refresh"]["handler"]({}))
        self.assertFalse(refresh_missing["ok"])
        self.assertEqual(refresh_missing["error"]["code"], "credential_missing")
        self.assertEqual(refresh_missing["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)

    def test_real_subprocess_refresh_and_offline_env_isolation(self):
        fake_root = self.dir / "fake_repo"
        pkg = fake_root / "src" / "model_price_watcher"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "cli.py").write_text(
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            "cmd = [a for a in args if not a.startswith('--')][0]\n"
            "key = os.environ.get('OPENROUTER_API_KEY')\n"
            "if cmd == 'refresh':\n"
            "    print(json.dumps({'api_version': '0.1', 'ok': True, 'command': 'refresh',\n"
            "        'generated_at': '2026-11-01T12:00:00Z',\n"
            "        'data': {'providers': [{'provider': 'openrouter', 'result': 'ok', 'snapshot_id': 1,\n"
            "            'observation_count': 42, 'completed_at': '2026-11-01T12:00:01Z',\n"
            "            'key_sent': bool(key), 'echo_test': key}]}}))\n"
            "else:\n"
            "    print(json.dumps({'api_version': '0.1', 'ok': True, 'command': cmd,\n"
            "        'generated_at': '2026-11-01T12:00:00Z',\n"
            "        'data': {'rows': [], 'coverage': {}, 'saw_key': key is not None}}))\n",
            encoding="utf-8",
        )

        subproc_cred = "synth-real-subproc-cred-xyz"
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": subproc_cred}):
            offline = hermes_runner.run_mpw(["batch"], repo_root=fake_root)
            self.assertTrue(offline["ok"])
            self.assertFalse(offline["data"]["saw_key"])

            refreshed = hermes_runner.run_mpw(
                ["refresh"],
                repo_root=fake_root,
                secret_getter=lambda _: subproc_cred,
            )
            self.assertTrue(refreshed["ok"])
            self.assertTrue(refreshed["key_checked"])
            self.assertTrue(refreshed["key_configured"])
            self.assertEqual(refreshed["disclaimer"], hermes_runner.OPENROUTER_DISCLAIMER)
            self.assertNotIn(subproc_cred, json.dumps(refreshed))
            self.assertEqual(refreshed["data"]["providers"][0]["echo_test"], "[REDACTED]")
            self.assertTrue(refreshed["data"]["providers"][0]["key_sent"])
            self.assertFalse((pkg / "__pycache__").exists())


class FormattingEdgeCasesTests(unittest.TestCase):
    def test_price_other_dimension_non_known_amount_bounded_end_and_unresolved_programs(self):
        envelope = {
            "api_version": "0.1",
            "ok": True,
            "command": "price",
            "generated_at": "2026-11-01T12:00:00Z",
            "data": {
                "kind": "match",
                "query": "m",
                "suggestions": None,
                "coverage": {"openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T12:00:00Z"}},
                "offer": {
                    "provider": "openrouter",
                    "offering_id": "m",
                    "observed_at": "2026-11-01T12:00:00Z",
                    "freshness": {"state": "fresh", "deadline": "2026-11-02T12:00:00Z"},
                    "status": {"current": True, "reasons": []},
                    "groups": [
                        {
                            "group_index": 0,
                            "prices": [
                                {
                                    "dimension": "other",
                                    "dimension_other": "seat",
                                    "role": "effective",
                                    "amount": "5",
                                    "amount_state": "known",
                                    "currency": "EUR",
                                    "unit": {"kind": "seat", "quantity": 1},
                                },
                                {
                                    "dimension": "output_tokens",
                                    "role": "list",
                                    "amount": None,
                                    "amount_state": "malformed",
                                    "currency": None,
                                    "unit": None,
                                },
                            ],
                            "free": {
                                "assurance": "qualified",
                                "warnings": [{"code": "known_additional_charge", "amount": "0.01"}],
                                "unresolved": ["$.extra"],
                                "free_since": "2026-11-01T10:00:00Z",
                                "stated_end": "2026-12-01T00:00:00Z",
                            },
                        }
                    ],
                    "unresolved_programs": [{"reference": "launch-promo", "kind": "promotion"}],
                },
            },
        }
        text = hermes_formatting.format_price(envelope)
        self.assertIn("other (seat) (effective): EUR 5 / 1 seat", text)
        self.assertIn("output_tokens (list): malformed", text)
        self.assertIn("known_additional_charge (amount: 0.01)", text)
        self.assertIn("Unresolved: $.extra", text)
        self.assertIn("Stated end: 2026-12-01T00:00:00Z", text)
        self.assertIn("Unresolved programs: launch-promo (promotion)", text)

    def test_free_not_applicable_now_and_deals_saving_free_reasons(self):
        free_env = {
            "api_version": "0.1",
            "ok": True,
            "command": "free",
            "generated_at": "2026-11-01T12:00:00Z",
            "data": {
                "rows": [],
                "ended": [],
                "not_listed": {"not_applicable_now": 3},
                "coverage": {"openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T12:00:00Z"}},
            },
        }
        free_text = hermes_formatting.format_free(free_env)
        self.assertIn("Not listed (not applicable now): 3", free_text)

        deals_env = {
            "api_version": "0.1",
            "ok": True,
            "command": "deals",
            "generated_at": "2026-11-01T12:00:00Z",
            "data": {
                "rows": [
                    {
                        "offering_id": "m",
                        "observed_at": "2026-11-01T12:00:00Z",
                        "reasons": [
                            {"kind": "free", "group_index": 0, "reason": "free_verified"},
                            {
                                "kind": "saving",
                                "qualifier": "batch_savings",
                                "outcome": "qualified",
                                "group_index": 1,
                                "reference_group_index": 0,
                            },
                        ],
                        "groups": [],
                        "unresolved_programs": [{"reference": "camp-1", "kind": "campaign"}],
                    }
                ],
                "not_listed": {"candidates": 2, "decrease_not_recent": 1, "free_usage_limit_unknown": 0},
                "coverage": {"openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T12:00:00Z"}},
            },
        }
        deals_text = hermes_formatting.format_deals(deals_env)
        self.assertIn("Free qualifier (group 0): free_verified", deals_text)
        self.assertIn("Qualified saving (group 1 vs ref 0): batch_savings (qualified)", deals_text)
        self.assertIn("Unresolved programs: camp-1 (campaign)", deals_text)
        self.assertIn("candidates=2, decrease_not_recent=1", deals_text)

    def test_format_refresh_success_and_provider_stale(self):
        refresh_ok = {
            "api_version": "0.1",
            "ok": True,
            "command": "refresh",
            "generated_at": "2026-11-01T12:00:00Z",
            "key_checked": True,
            "key_configured": True,
            "disclaimer": hermes_runner.OPENROUTER_DISCLAIMER,
            "data": {
                "providers": [
                    {
                        "provider": "openrouter",
                        "result": "ok",
                        "snapshot_id": 7,
                        "observation_count": 300,
                        "completed_at": "2026-11-01T12:00:03Z",
                        "key_sent": True,
                        "key_verified": True,
                    }
                ]
            },
        }
        refresh_text = hermes_formatting.format_refresh(refresh_ok)
        self.assertIn("result: ok", refresh_text)
        self.assertIn("snapshot_id: 7", refresh_text)
        self.assertIn("observation_count: 300", refresh_text)
        self.assertIn("key_checked: yes", refresh_text)
        self.assertIn("key_verified: yes", refresh_text)
        self.assertIn("key_sent: yes", refresh_text)
        self.assertLess(refresh_text.index("key_checked: yes"), refresh_text.index("key_verified: yes"))
        self.assertLess(refresh_text.index("key_verified: yes"), refresh_text.index("key_sent: yes"))
        self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, refresh_text)

        refresh_invalid = {
            "api_version": "0.1",
            "ok": False,
            "command": "refresh",
            "generated_at": "2026-11-01T12:00:00Z",
            "key_checked": True,
            "key_configured": True,
            "disclaimer": hermes_runner.OPENROUTER_DISCLAIMER,
            "error": {
                "code": "credential_invalid",
                "provider": "openrouter",
                "message": "OPENROUTER_API_KEY was rejected by OpenRouter (HTTP 401); no catalog snapshot was stored",
                "remedy": "set OPENROUTER_API_KEY to a valid, active OpenRouter API key",
                "retryable": False,
            },
        }
        invalid_text = hermes_formatting.format_refresh(refresh_invalid)
        self.assertIn("Error (credential_invalid) [openrouter]", invalid_text)
        self.assertIn("Remedy: set OPENROUTER_API_KEY to a valid, active OpenRouter API key", invalid_text)
        self.assertIn(hermes_runner.OPENROUTER_DISCLAIMER, invalid_text)

        prov_stale = {
            "api_version": "0.1",
            "ok": True,
            "command": "providers",
            "generated_at": "2026-11-02T12:00:00Z",
            "data": {
                "providers": [
                    {
                        "provider": "openrouter",
                        "state": "stale",
                        "last_successful_refresh": "2026-11-01T12:00:00Z",
                        "snapshot_count": 1,
                        "offers": {"present": 10, "current": 0},
                    }
                ]
            },
        }
        prov_text = hermes_formatting.format_providers(
            prov_stale,
            key_status={"ok": True, "key_configured": False, "remedy": "Set key", "disclaimer": "D"},
        )
        self.assertIn("stale >24h; run /mpw refresh", prov_text)
        self.assertIn("configured: no", prov_text)

    def test_v011_polish_notes_disclaimers_and_empty_deals_explanation(self):
        self.assertIn("/api/v1/key", hermes_runner.OPENROUTER_DISCLAIMER)
        self.assertIn("/api/v1/models", hermes_runner.OPENROUTER_DISCLAIMER)
        self.assertIn("filters /api/v1/models per account", hermes_runner.OPENROUTER_DISCLAIMER)

        missing_status = hermes_runner.check_key_status(secret_getter=lambda _: None)
        self.assertTrue(missing_status["ok"])
        self.assertFalse(missing_status["key_configured"])
        self.assertIn("uncommented", missing_status["remedy"])
        self.assertIn("#", missing_status["remedy"])

        with mock.patch.object(hermes_runner.subprocess, "run", side_effect=AssertionError("must not spawn")):
            missing_refresh = hermes_runner.run_mpw(["refresh"], secret_getter=lambda _: "")
        self.assertIn("uncommented", missing_refresh["error"]["remedy"])
        self.assertIn("#", missing_refresh["error"]["remedy"])

        empty_deals = {
            "api_version": "0.1",
            "ok": True,
            "command": "deals",
            "generated_at": "2026-11-01T12:00:00Z",
            "data": {
                "rows": [],
                "not_listed": {"candidates": 0, "decrease_not_recent": 0, "free_usage_limit_unknown": 0},
                "coverage": {"openrouter": {"state": "supported", "last_successful_refresh": "2026-11-01T12:00:00Z"}},
            },
        }
        empty_text = hermes_formatting.format_deals(empty_deals)
        self.assertIn(
            "No qualifying entries or recent observed price decreases "
            "(detecting a price decrease requires at least 2 snapshots taken at different times "
            "with a rate drop between them).",
            empty_text,
        )

        with tempfile.TemporaryDirectory() as tmp:
            single_db = Path(tmp) / "single.sqlite3"
            _populate_openrouter_db(single_db, (datetime.now(timezone.utc) - timedelta(hours=1), {"m": PAID}))
            ctx = MockPluginContext(db_path=str(single_db))
            register(ctx)

            single_deals = json.loads(ctx.tools["mpw_deals"]["handler"]({}))
            self.assertTrue(single_deals["ok"])
            self.assertEqual(single_deals["data"]["rows"], [])
            self.assertEqual(
                single_deals["data"]["note"],
                "No qualifying entries or recent observed price decreases yet; "
                "detecting a price decrease requires at least 2 snapshots with a rate drop between them.",
            )

            single_cmd_text = ctx.commands["deals"]["handler"]("")
            self.assertIn("at least 2 snapshots taken at different times with a rate drop between them",
                          single_cmd_text)

            two_db = Path(tmp) / "two.sqlite3"
            now = datetime.now(timezone.utc)
            _populate_openrouter_db(
                two_db,
                (now - timedelta(hours=3), {"m": PAID}),
                (now - timedelta(hours=1), {"m": CHEAP}),
            )
            ctx_two = MockPluginContext(db_path=str(two_db))
            register(ctx_two)
            nonempty_deals = json.loads(ctx_two.tools["mpw_deals"]["handler"]({}))
            self.assertTrue(nonempty_deals["ok"])
            self.assertEqual(len(nonempty_deals["data"]["rows"]), 1)
            self.assertEqual(
                nonempty_deals["data"]["note"],
                "Observed price decreases are factual catalog rate drops over the last 30 days, "
                "never called discounts or promotions.",
            )


class WatchlistHermesPluginTests(unittest.TestCase):
    def test_watchlist_tool_and_slash_commands_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "mpw.sqlite3"
            now = datetime.now(timezone.utc)
            _populate_openrouter_db(
                db,
                (now - timedelta(hours=4), {"deepseek/deepseek-v4-pro": PAID, "vendor/other": PAID}),
                (now - timedelta(hours=1), {"deepseek/deepseek-v4-pro": CHEAP, "vendor/other": CHEAP}),
            )
            ctx = MockPluginContext(db_path=str(db))
            register(ctx)

            # Empty by default (optional)
            empty_list = json.loads(ctx.tools["mpw_watchlist"]["handler"]({"action": "list"}))
            self.assertTrue(empty_list["ok"])
            self.assertFalse(empty_list["data"]["configured"])
            self.assertEqual(empty_list["data"]["max_models"], 6)

            # Add via slash command
            add_text = ctx.commands["watchlist"]["handler"]("add deepseek-v4")
            self.assertIn("Added to watchlist (1/6): deepseek-v4", add_text)

            # Check via tool and slash command
            check_json = json.loads(ctx.tools["mpw_watchlist"]["handler"]({"action": "check"}))
            self.assertTrue(check_json["ok"])
            self.assertEqual(len(check_json["data"]["deals"]), 1)
            self.assertEqual(check_json["data"]["deals"][0]["offering_id"], "deepseek/deepseek-v4-pro")

            check_text = ctx.commands["watchlist"]["handler"]("check")
            self.assertIn("deepseek/deepseek-v4-pro", check_text)
            self.assertIn("Observed price decrease", check_text)

            # Filter deals via mpw_deals(watchlist_only=True) and /deals --watchlist
            filtered = json.loads(ctx.tools["mpw_deals"]["handler"]({"watchlist_only": True}))
            self.assertTrue(filtered["ok"])
            self.assertEqual(
                [row["offering_id"] for row in filtered["data"]["rows"]],
                ["deepseek/deepseek-v4-pro"],
            )
            deals_cmd_text = ctx.commands["deals"]["handler"]("--watchlist")
            self.assertIn("Watchlist filter (1/6): deepseek-v4", deals_cmd_text)
            self.assertIn("deepseek/deepseek-v4-pro", deals_cmd_text)
            self.assertNotIn("vendor/other", deals_cmd_text)

            # Clear via slash command
            clear_text = ctx.commands["watchlist"]["handler"]("clear")
            self.assertIn("Cleared watchlist (1 model removed).", clear_text)


if __name__ == "__main__":
    unittest.main()
