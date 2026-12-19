"""Subprocess execution, key resolution, and redaction boundary for Hermes MPW plugin."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from agent.secret_scope import UnscopedSecretError, get_secret
except ImportError:
    get_secret = None

    class UnscopedSecretError(Exception):
        """Placeholder when Hermes agent.secret_scope is not available."""


KEY_VARIABLE = "OPENROUTER_API_KEY"
OFFLINE_COMMANDS = frozenset(
    {"price", "free", "deals", "watchlist", "provider", "status", "discount", "promo", "batch"}
)
OPENROUTER_DISCLAIMER = (
    "Disclaimer: OpenRouter does not allow web scraping. Model Price Watcher never scrapes web pages; "
    "on refresh it verifies your OPENROUTER_API_KEY against OpenRouter's /api/v1/key endpoint and "
    "fetches /api/v1/models in one authenticated session, and never stores, logs, or displays your key. "
    "Note: OpenRouter filters /api/v1/models per account, so catalog counts reflect your account's "
    "visible offerings."
)


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_unscoped_secret_error(exc: BaseException) -> bool:
    if isinstance(exc, UnscopedSecretError):
        return True
    return any(cls.__name__ == "UnscopedSecretError" for cls in type(exc).__mro__)


def is_usable_key(value: str | None) -> bool:
    """Match refreshing.usable_key(): non-blank ASCII printable string."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and all(32 <= ord(ch) < 127 for ch in value)
    )


def resolve_openrouter_key(
    secret_getter: Callable[[str], str | None] | None = None,
) -> str | None:
    """Resolve OPENROUTER_API_KEY using test getter, Hermes secret scope, or os.environ.

    Never falls back to os.environ when secret_getter or Hermes get_secret is active,
    and never mutates os.environ.
    """
    if secret_getter is not None:
        return secret_getter(KEY_VARIABLE)
    if get_secret is not None:
        return get_secret(KEY_VARIABLE)
    return os.environ.get(KEY_VARIABLE)


def check_key_status(
    *,
    secret_getter: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Return safe readiness metadata for OPENROUTER_API_KEY without exposing any part of it."""
    try:
        key = resolve_openrouter_key(secret_getter=secret_getter)
    except Exception as exc:
        if not _is_unscoped_secret_error(exc):
            raise
        return {
            "ok": False,
            "key_variable": KEY_VARIABLE,
            "key_checked": True,
            "key_configured": False,
            "disclaimer": OPENROUTER_DISCLAIMER,
            "error": {
                "code": "credential_scope_error",
                "message": str(exc) or f"{KEY_VARIABLE} is not scoped for the active Hermes profile.",
                "remedy": (
                    f"Configure or allow {KEY_VARIABLE} for the active Hermes profile "
                    "(never paste your key into chat)."
                ),
                "retryable": False,
            },
        }
    configured = is_usable_key(key)
    return {
        "ok": True,
        "key_variable": KEY_VARIABLE,
        "key_checked": True,
        "key_configured": configured,
        "disclaimer": OPENROUTER_DISCLAIMER,
        "remedy": None if configured else (
            f"Set your own {KEY_VARIABLE} in ~/.hermes/.env "
            "(ensure the line is uncommented — lines starting with '#' are ignored; "
            "never paste your key into chat)."
        ),
    }


def _command_name(arguments: list[str]) -> str:
    """Extract the MPW subcommand name from CLI-style arguments."""
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--json" or token.startswith("--db="):
            index += 1
        elif token == "--db":
            index += 2
        elif token.startswith("-"):
            index += 1
        else:
            return token
    return "mpw"


def _secret_variants(key: str | None) -> tuple[str, ...]:
    if not isinstance(key, str) or not key:
        return ()
    variants = [key]
    stripped = key.strip()
    if stripped and stripped != key and len(stripped) >= 6:
        variants.append(stripped)
    variants.sort(key=len, reverse=True)
    return tuple(variants)


def _redact_text(text: str, secrets: tuple[str, ...]) -> str:
    if not secrets or not text:
        return text
    result = text
    for item in secrets:
        result = result.replace(item, "[REDACTED]")
        escaped = json.dumps(item)[1:-1]
        if escaped and escaped != item:
            result = result.replace(escaped, "[REDACTED]")
    return result


def _redact_obj(value: Any, secrets: tuple[str, ...]) -> Any:
    if not secrets:
        return value
    if isinstance(value, str):
        return _redact_text(value, secrets)
    if isinstance(value, list):
        return [_redact_obj(item, secrets) for item in value]
    if isinstance(value, tuple):
        return [_redact_obj(item, secrets) for item in value]
    if isinstance(value, dict):
        return {_redact_obj(k, secrets): _redact_obj(v, secrets) for k, v in value.items()}
    return value


def _build_child_env(repo_root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop(KEY_VARIABLE, None)
    src_dir = repo_root / "src"
    if (src_dir / "model_price_watcher").is_dir():
        src_text = str(src_dir)
        existing = env.get("PYTHONPATH", "")
        parts = [part for part in existing.split(os.pathsep) if part] if existing else []
        if not parts or parts[0] != src_text:
            parts = [src_text] + [part for part in parts if part != src_text]
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _error_envelope(
    command: str,
    code: str,
    message: str,
    *,
    remedy: str | None = None,
    retryable: bool = False,
    refresh_meta: bool = False,
) -> dict[str, Any]:
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "retryable": retryable,
    }
    if remedy is not None:
        error["remedy"] = remedy
    envelope: dict[str, Any] = {
        "api_version": "0.1",
        "ok": False,
        "command": command,
        "generated_at": _utc_now_text(),
        "error": error,
    }
    if refresh_meta:
        envelope["key_checked"] = True
        envelope["key_configured"] = False
        envelope["disclaimer"] = OPENROUTER_DISCLAIMER
    return envelope


def run_mpw(
    arguments: list[str],
    *,
    db_path: str | None = None,
    secret_getter: Callable[[str], str | None] | None = None,
    timeout: float = 45.0,
    python_executable: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Execute one MPW CLI command in an isolated subprocess and return its JSON envelope."""
    args_list = list(arguments)
    command = _command_name(args_list)
    is_refresh = command == "refresh"
    root = repo_root if repo_root is not None else Path(__file__).resolve().parents[2]
    env = _build_child_env(root)
    secrets: tuple[str, ...] = ()

    if is_refresh:
        try:
            key = resolve_openrouter_key(secret_getter=secret_getter)
        except Exception as exc:
            if not _is_unscoped_secret_error(exc):
                raise
            return _error_envelope(
                "refresh",
                "credential_scope_error",
                str(exc) or f"{KEY_VARIABLE} is not scoped for the active Hermes profile.",
                remedy=(
                    f"Configure or allow {KEY_VARIABLE} for the active Hermes profile "
                    "(never paste your key into chat)."
                ),
                retryable=False,
                refresh_meta=True,
            )
        if not is_usable_key(key):
            return _error_envelope(
                "refresh",
                "credential_missing",
                (
                    f"{KEY_VARIABLE} is not set to a usable key in your Hermes environment; "
                    "no request was made and nothing was opened or created."
                ),
                remedy=(
                    f"Set your own {KEY_VARIABLE} in ~/.hermes/.env "
                    "(ensure the line is uncommented — lines starting with '#' are ignored; "
                    "never paste your key into chat)."
                ),
                retryable=False,
                refresh_meta=True,
            )
        assert key is not None
        env[KEY_VARIABLE] = key
        secrets = _secret_variants(key)

    argv = [python_executable or sys.executable, "-B", "-m", "model_price_watcher.cli", "--json"]
    if isinstance(db_path, str) and db_path.strip():
        if db_path.startswith("-"):
            argv.append(f"--db={db_path}")
        else:
            argv.extend(["--db", db_path])
    argv.extend(args_list)

    try:
        completed = subprocess.run(
            argv,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        envelope = _error_envelope(
            command,
            "refresh_timeout" if is_refresh else "cli_execution_error",
            f"MPW command '{command}' timed out after {timeout}s.",
            retryable=True,
        )
        if is_refresh:
            envelope["key_checked"] = True
            envelope["key_configured"] = True
            envelope["disclaimer"] = OPENROUTER_DISCLAIMER
        return envelope
    except OSError as exc:
        msg = _redact_text(str(exc), secrets)
        envelope = _error_envelope(
            command,
            "cli_execution_error",
            f"Failed to execute MPW CLI subprocess: {msg}",
            retryable=False,
        )
        if is_refresh:
            envelope["key_checked"] = True
            envelope["key_configured"] = True
            envelope["disclaimer"] = OPENROUTER_DISCLAIMER
        return envelope

    clean_stdout = _redact_text(completed.stdout or "", secrets).strip()
    clean_stderr = _redact_text(completed.stderr or "", secrets).strip()

    try:
        parsed = json.loads(clean_stdout)
    except json.JSONDecodeError as exc:
        detail = clean_stderr or f"invalid JSON from MPW CLI ({exc.msg})"
        envelope = _error_envelope(
            command,
            "cli_execution_error",
            f"MPW CLI returned unreadable output (exit {completed.returncode}): {detail}",
            retryable=False,
        )
        if is_refresh:
            envelope["key_checked"] = True
            envelope["key_configured"] = True
            envelope["disclaimer"] = OPENROUTER_DISCLAIMER
        return envelope

    if not isinstance(parsed, dict) or not isinstance(parsed.get("ok"), bool):
        envelope = _error_envelope(
            command,
            "cli_execution_error",
            f"MPW CLI returned unexpected envelope shape (exit {completed.returncode}).",
            retryable=False,
        )
        if is_refresh:
            envelope["key_checked"] = True
            envelope["key_configured"] = True
            envelope["disclaimer"] = OPENROUTER_DISCLAIMER
        return envelope

    parsed = _redact_obj(parsed, secrets)
    if is_refresh:
        parsed["key_checked"] = True
        parsed["key_configured"] = True
        parsed["disclaimer"] = OPENROUTER_DISCLAIMER
    return parsed
