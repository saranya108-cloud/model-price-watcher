"""Hermes tool handlers for the `model_price_watcher` toolset."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from integrations.hermes.runner import OPENROUTER_DISCLAIMER, check_key_status, run_mpw
from integrations.hermes.schemas import TOOL_SCHEMAS, TOOLSET_NAME

DEFAULT_LIMIT = 50
MIN_LIMIT = 1
MAX_LIMIT = 200


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False)


def _invalid_argument(command: str, message: str) -> dict[str, Any]:
    return {
        "api_version": "0.1",
        "ok": False,
        "command": command,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "error": {
            "code": "invalid_argument",
            "message": message,
            "retryable": False,
        },
    }


def _parse_limit(args: dict[str, Any]) -> int | dict[str, Any]:
    raw = args.get("limit")
    if raw is None:
        return DEFAULT_LIMIT
    if type(raw) is not int or raw < MIN_LIMIT or raw > MAX_LIMIT:
        return _invalid_argument(
            "mpw",
            f"limit must be an integer between {MIN_LIMIT} and {MAX_LIMIT}",
        )
    return raw


def _parse_filter(args: dict[str, Any]) -> str | None | dict[str, Any]:
    raw = args.get("filter")
    if raw is None:
        return None
    if not isinstance(raw, str):
        return _invalid_argument("mpw", "filter must be a string")
    return raw if raw else None


def build_tool_handlers(
    *,
    db_path_getter: Callable[[], str | None],
    secret_getter: Callable[[str], str | None] | None = None,
) -> dict[str, Callable[..., str]]:
    """Build all 5 Hermes LLM tool handlers bound to per-call db_path resolution."""

    def handle_status(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
        try:
            payload_args = args if isinstance(args, dict) else {}
            provider = payload_args.get("provider")
            check_key = payload_args.get("check_key", True)
            if check_key is None:
                check_key = True
            if not isinstance(check_key, bool):
                return _dumps(_invalid_argument("status", "check_key must be a boolean"))
            if provider is not None and not isinstance(provider, str):
                return _dumps(_invalid_argument("provider", "provider must be a string"))

            cli_args = ["provider", provider] if provider is not None else ["status"]
            envelope = run_mpw(cli_args, db_path=db_path_getter())
            if check_key:
                envelope["key_status"] = check_key_status(secret_getter=secret_getter)
            envelope["disclaimer"] = OPENROUTER_DISCLAIMER
            return _dumps(envelope)
        except Exception as exc:
            err = _invalid_argument("status", f"unexpected error: {type(exc).__name__}")
            err["disclaimer"] = OPENROUTER_DISCLAIMER
            return _dumps(err)

    def handle_price(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
        try:
            if not isinstance(args, dict):
                return _dumps(_invalid_argument("price", "query is required"))
            query = args.get("query")
            if not isinstance(query, str) or not query.strip(" "):
                return _dumps(_invalid_argument("price", "price needs the text of an offering id"))
            envelope = run_mpw(["price", query], db_path=db_path_getter())
            return _dumps(envelope)
        except Exception as exc:
            return _dumps(_invalid_argument("price", f"unexpected error: {type(exc).__name__}"))

    def handle_free(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
        try:
            payload_args = args if isinstance(args, dict) else {}
            limit = _parse_limit(payload_args)
            if isinstance(limit, dict):
                return _dumps(limit)
            filter_text = _parse_filter(payload_args)
            if isinstance(filter_text, dict):
                return _dumps(filter_text)

            envelope = run_mpw(["free"], db_path=db_path_getter())
            if envelope.get("ok"):
                data = envelope["data"]
                all_rows = data.get("rows", [])
                all_ended = data.get("ended", [])
                total_rows = len(all_rows)
                total_ended = len(all_ended)
                matched_rows = (
                    [row for row in all_rows if filter_text in row.get("offering_id", "")]
                    if filter_text is not None
                    else all_rows
                )
                matched_ended = (
                    [row for row in all_ended if filter_text in row.get("offering_id", "")]
                    if filter_text is not None
                    else all_ended
                )
                data["rows"] = matched_rows[:limit]
                data["ended"] = matched_ended[:limit]
                data["total_rows"] = total_rows
                data["total_ended"] = total_ended
                data["limit"] = limit
                if filter_text is not None:
                    data["filter"] = filter_text
                    data["matched_rows"] = len(matched_rows)
                    data["matched_ended"] = len(matched_ended)
                data["note"] = (
                    "Published catalog prices as observed; a free assessment is not a "
                    "guarantee of free execution."
                )
            return _dumps(envelope)
        except Exception as exc:
            return _dumps(_invalid_argument("free", f"unexpected error: {type(exc).__name__}"))

    def handle_deals(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
        try:
            payload_args = args if isinstance(args, dict) else {}
            limit = _parse_limit(payload_args)
            if isinstance(limit, dict):
                return _dumps(limit)
            filter_text = _parse_filter(payload_args)
            if isinstance(filter_text, dict):
                return _dumps(filter_text)
            watchlist_only = payload_args.get("watchlist_only", False)
            if watchlist_only is None:
                watchlist_only = False
            if type(watchlist_only) is not bool:
                return _dumps(_invalid_argument("deals", "watchlist_only must be a boolean"))

            cli_args = ["deals", "--watchlist"] if watchlist_only else ["deals"]
            envelope = run_mpw(cli_args, db_path=db_path_getter())
            if envelope.get("ok"):
                data = envelope["data"]
                all_rows = data.get("rows", [])
                total_rows = len(all_rows)
                matched_rows = (
                    [row for row in all_rows if filter_text in row.get("offering_id", "")]
                    if filter_text is not None
                    else all_rows
                )
                data["rows"] = matched_rows[:limit]
                data["total_rows"] = total_rows
                data["limit"] = limit
                if filter_text is not None:
                    data["filter"] = filter_text
                    data["matched_rows"] = len(matched_rows)
                if not data["rows"]:
                    if watchlist_only and not (data.get("watchlist") or {}).get("configured"):
                        data["note"] = (
                            "No watchlist is configured yet (optional, up to 6 models). "
                            "Use mpw_watchlist(action='add', model='<model>') to add models."
                        )
                    else:
                        data["note"] = (
                            "No qualifying entries or recent observed price decreases yet; "
                            "detecting a price decrease requires at least 2 snapshots with a rate drop between them."
                        )
                else:
                    data["note"] = (
                        "Observed price decreases are factual catalog rate drops over the last 30 days, "
                        "never called discounts or promotions."
                    )
            return _dumps(envelope)
        except Exception as exc:
            return _dumps(_invalid_argument("deals", f"unexpected error: {type(exc).__name__}"))

    def handle_watchlist(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
        try:
            payload_args = args if isinstance(args, dict) else {}
            action = payload_args.get("action", "list")
            if action is None:
                action = "list"
            if not isinstance(action, str) or action not in ("list", "add", "remove", "clear", "check"):
                return _dumps(
                    _invalid_argument(
                        "watchlist",
                        "action must be one of: list, add, remove, clear, check",
                    )
                )
            model = payload_args.get("model")
            if action in ("add", "remove"):
                if not isinstance(model, str) or not model.strip():
                    return _dumps(
                        _invalid_argument("watchlist", f"watchlist {action} requires a non-empty model")
                    )
                cli_args = ["watchlist", action, model.strip()]
            else:
                if model is not None:
                    return _dumps(
                        _invalid_argument("watchlist", f"model is only valid for add or remove, not {action}")
                    )
                cli_args = ["watchlist", action]
            envelope = run_mpw(cli_args, db_path=db_path_getter())
            if envelope.get("ok") and action == "check":
                data = envelope.get("data")
                if isinstance(data, dict):
                    data["note"] = (
                        "Published catalog prices as observed; a free assessment is not a "
                        "guarantee of free execution or final charges."
                    )
            return _dumps(envelope)
        except Exception as exc:
            return _dumps(_invalid_argument("watchlist", f"unexpected error: {type(exc).__name__}"))

    def handle_refresh(args: dict[str, Any] | None = None, **kwargs: Any) -> str:
        try:
            envelope = run_mpw(
                ["refresh"],
                db_path=db_path_getter(),
                secret_getter=secret_getter,
            )
            envelope.setdefault("disclaimer", OPENROUTER_DISCLAIMER)
            return _dumps(envelope)
        except Exception as exc:
            err = _invalid_argument("refresh", f"unexpected error: {type(exc).__name__}")
            err["disclaimer"] = OPENROUTER_DISCLAIMER
            return _dumps(err)

    return {
        "mpw_status": handle_status,
        "mpw_price": handle_price,
        "mpw_free": handle_free,
        "mpw_deals": handle_deals,
        "mpw_watchlist": handle_watchlist,
        "mpw_refresh": handle_refresh,
    }


def register_tools(
    ctx: Any,
    *,
    db_path_getter: Callable[[], str | None],
    secret_getter: Callable[[str], str | None] | None = None,
) -> None:
    """Register all 5 MPW tools onto a Hermes PluginContext."""
    if not hasattr(ctx, "register_tool"):
        return
    handlers = build_tool_handlers(
        db_path_getter=db_path_getter,
        secret_getter=secret_getter,
    )
    for name, schema in TOOL_SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset=TOOLSET_NAME,
            schema=schema,
            handler=handlers[name],
        )
