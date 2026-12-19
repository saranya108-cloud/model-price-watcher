"""Tests for the optional, provider-agnostic watchlist (max 6 models)."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from model_price_watcher import acquisition, api, cli, storage, watchlist
from model_price_watcher.models import SourceMetadata
from model_price_watcher.providers import openrouter as openrouter_parser

PAID = ("0.000002", "0.000006")
CHEAP = ("0.000001", "0.000006")
FREE = ("0", "0")


def _run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = cli.main(list(args), stdout=out, stderr=err)
    return status, out.getvalue(), err.getvalue()


class WatchlistTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db_path = self.dir / "mpw.sqlite3"
        self.watchlist_file = self.dir / "watchlist.json"
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MPW_DB", None)
        os.environ.pop("MPW_WATCHLIST", None)
        os.environ.pop("OPENROUTER_API_KEY", None)

    def _populate(self, *steps: tuple[int, dict[str, tuple[str, str]]]) -> None:
        conn = storage.open_database(self.db_path)
        try:
            for hours_ago, models in steps:
                at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
                payload = {
                    "data": [
                        {"id": name, "pricing": {"prompt": rates[0], "completion": rates[1]}}
                        for name, rates in models.items()
                    ]
                }
                source = SourceMetadata(
                    acquisition.OPENROUTER_CATALOG_URL,
                    {"acquisition_contract": "openrouter-models-v1", "total_count": len(payload["data"])},
                )
                parsed = openrouter_parser.parse_catalog(json.dumps(payload), observed_at=at, source=source)
                self.assertTrue(parsed.accepted, parsed.diagnostics)
                storage.write_snapshot(
                    conn,
                    provider="openrouter",
                    started_at=at,
                    completed_at=at,
                    source=source,
                    observations=parsed.observations,
                )
        finally:
            conn.close()

    def test_optional_by_default_never_creates_file_on_read(self):
        ans = api.watchlist(self.db_path)
        self.assertTrue(ans["ok"])
        self.assertEqual(ans["command"], "watchlist")
        self.assertFalse(ans["data"]["configured"])
        self.assertEqual(ans["data"]["models"], [])
        self.assertEqual(ans["data"]["max_models"], 6)
        self.assertFalse(self.watchlist_file.exists())

        check_ans = api.watchlist_check(self.db_path)
        self.assertTrue(check_ans["ok"])
        self.assertFalse(check_ans["data"]["configured"])
        self.assertEqual(check_ans["data"]["entries"], [])
        self.assertEqual(check_ans["data"]["deals"], [])
        self.assertFalse(self.watchlist_file.exists())

    def test_add_dedup_max_six_remove_and_clear(self):
        for idx in range(1, 7):
            ans = api.watchlist_add(f"model-{idx}", self.db_path)
            self.assertTrue(ans["ok"], ans)
            self.assertTrue(ans["data"]["added"])
            self.assertEqual(ans["data"]["count"], idx)

        # Case-insensitive duplicate is idempotent and does not exceed 6
        dup = api.watchlist_add("MODEL-1", self.db_path)
        self.assertTrue(dup["ok"])
        self.assertFalse(dup["data"]["added"])
        self.assertTrue(dup["data"]["already_present"])
        self.assertEqual(dup["data"]["model"], "model-1")
        self.assertEqual(dup["data"]["count"], 6)

        # 7th distinct model is refused
        seventh = api.watchlist_add("model-7", self.db_path)
        self.assertFalse(seventh["ok"])
        self.assertEqual(seventh["error"]["code"], "watchlist_full")
        self.assertIn("6", seventh["error"]["message"])

        # Case-insensitive removal works
        rem = api.watchlist_remove("MODEL-3", self.db_path)
        self.assertTrue(rem["ok"])
        self.assertEqual(rem["data"]["model"], "model-3")
        self.assertEqual(rem["data"]["count"], 5)

        # Removing unknown model returns not_found
        missing = api.watchlist_remove("does-not-exist", self.db_path)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "not_found")

        # Now a 6th model can be added
        sixth = api.watchlist_add("model-7", self.db_path)
        self.assertTrue(sixth["ok"])
        self.assertEqual(sixth["data"]["count"], 6)

        # Clear empties all entries
        cleared = api.watchlist_clear(self.db_path)
        self.assertTrue(cleared["ok"])
        self.assertEqual(cleared["data"]["cleared_count"], 6)
        self.assertEqual(cleared["data"]["models"], [])
        self.assertFalse(cleared["data"]["configured"])

    def test_validation_and_corrupt_file_handling(self):
        for bad in ("", "   ", "bad\nmodel", "x" * 201):
            ans = api.watchlist_add(bad, self.db_path)
            self.assertFalse(ans["ok"])
            self.assertEqual(ans["error"]["code"], "invalid_argument")

        self.watchlist_file.write_text("{not json", encoding="utf-8")
        corrupt = api.watchlist(self.db_path)
        self.assertFalse(corrupt["ok"])
        self.assertEqual(corrupt["error"]["code"], "watchlist_invalid")

    def test_provider_agnostic_check_and_deals_filter(self):
        self._populate(
            (
                4,
                {
                    "deepseek/deepseek-v4-pro": PAID,
                    "deepseek/deepseek-v4:free": FREE,
                    "openai/gpt-4o": PAID,
                    "vendor/other-model": PAID,
                },
            ),
            (
                1,
                {
                    "deepseek/deepseek-v4-pro": CHEAP,
                    "deepseek/deepseek-v4:free": FREE,
                    "openai/gpt-4o": PAID,
                    "vendor/other-model": CHEAP,
                },
            ),
        )
        # Add provider-agnostic model queries (no provider prefix, mixed case)
        self.assertTrue(api.watchlist_add("DeepSeek-V4", self.db_path)["ok"])
        self.assertTrue(api.watchlist_add("glm-5.4-flash", self.db_path)["ok"])

        # Unfiltered deals returns both deepseek-v4-pro and vendor/other-model
        all_deals = api.deals(self.db_path)
        self.assertTrue(all_deals["ok"])
        self.assertEqual(
            [row["offering_id"] for row in all_deals["data"]["rows"]],
            ["deepseek/deepseek-v4-pro", "vendor/other-model"],
        )
        self.assertNotIn("watchlist", all_deals["data"])

        # Filtered deals returns only deepseek-v4-pro
        watched_deals = api.deals(self.db_path, watchlist_only=True)
        self.assertTrue(watched_deals["ok"])
        self.assertEqual(
            [row["offering_id"] for row in watched_deals["data"]["rows"]],
            ["deepseek/deepseek-v4-pro"],
        )
        self.assertEqual(
            watched_deals["data"]["rows"][0]["matched_watchlist"],
            ["DeepSeek-V4"],
        )
        self.assertEqual(watched_deals["data"]["watchlist"]["total_unfiltered_rows"], 2)
        self.assertTrue(watched_deals["data"]["watchlist"]["configured"])

        # watchlist_check returns both paid + :free matches for DeepSeek-V4 and 0 for glm-5.4-flash
        check = api.watchlist_check(self.db_path)
        self.assertTrue(check["ok"])
        entries = {entry["query"]: entry for entry in check["data"]["entries"]}
        self.assertEqual(entries["DeepSeek-V4"]["matched_count"], 2)
        self.assertEqual(
            [o["offering_id"] for o in entries["DeepSeek-V4"]["offers"]],
            ["deepseek/deepseek-v4-pro", "deepseek/deepseek-v4:free"],
        )
        self.assertEqual(len(entries["DeepSeek-V4"]["deals"]), 1)
        self.assertEqual(entries["glm-5.4-flash"]["matched_count"], 0)
        self.assertEqual(len(check["data"]["deals"]), 1)

    def test_cli_watchlist_and_deals_flag(self):
        self._populate(
            (4, {"deepseek/deepseek-v4-pro": PAID, "vendor/other": PAID}),
            (1, {"deepseek/deepseek-v4-pro": CHEAP, "vendor/other": CHEAP}),
        )

        status, out, err = _run_cli("--json", "--db", str(self.db_path), "watchlist", "add", "deepseek-v4")
        self.assertEqual((status, err), (0, ""))
        self.assertTrue(json.loads(out)["ok"])

        status, out, err = _run_cli("--json", "--db", str(self.db_path), "watchlist")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(json.loads(out)["data"]["models"], ["deepseek-v4"])

        status, out, err = _run_cli("--json", "--db", str(self.db_path), "watchlist", "check")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(len(json.loads(out)["data"]["deals"]), 1)

        status, out, err = _run_cli("--json", "--db", str(self.db_path), "deals", "--watchlist")
        self.assertEqual((status, err), (0, ""))
        deals_payload = json.loads(out)
        self.assertEqual([r["offering_id"] for r in deals_payload["data"]["rows"]], ["deepseek/deepseek-v4-pro"])

        # --watchlist on non-deals command is rejected with exit 2
        status, out, err = _run_cli("--json", "--db", str(self.db_path), "free", "--watchlist")
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(out)["error"]["code"], "invalid_argument")

    def test_mpw_watchlist_env_override(self):
        custom = self.dir / "custom" / "my-watch.json"
        os.environ["MPW_WATCHLIST"] = str(custom)
        ans = api.watchlist_add("gpt-4o", self.db_path)
        self.assertTrue(ans["ok"])
        self.assertTrue(custom.is_file())
        self.assertFalse(self.watchlist_file.exists())
        self.assertEqual(watchlist.load_watchlist(custom), ["gpt-4o"])


if __name__ == "__main__":
    unittest.main()
