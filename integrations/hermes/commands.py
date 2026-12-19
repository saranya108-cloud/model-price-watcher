"""Hermes slash command handlers for Model Price Watcher."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from integrations.hermes.formatting import (
    format_deals,
    format_free,
    format_key_status,
    format_no_source,
    format_price,
    format_providers,
    format_refresh,
    format_watchlist,
)
from integrations.hermes.runner import OPENROUTER_DISCLAIMER, check_key_status, run_mpw


@dataclass(frozen=True)
class CommandSpec:
    name: str
    description: str
    args_hint: str = ""


COMMAND_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec(
        name="price",
        description="Look up OpenRouter catalog prices and FREE warnings for an offering ID.",
        args_hint="<offering_id_or_query>",
    ),
    CommandSpec(
        name="free",
        description="List currently discoverable free offerings and recently ended free runs.",
    ),
    CommandSpec(
        name="deals",
        description="List recent observed price decreases and qualifying free/savings entries.",
        args_hint="[--watchlist]",
    ),
    CommandSpec(
        name="watchlist",
        description="Manage or check your optional provider-agnostic watchlist (up to 6 models).",
        args_hint="[list | add <model> | remove <model> | clear | check]",
    ),
    CommandSpec(
        name="provider",
        description="Show provider coverage states (all or a specific provider ID).",
        args_hint="[provider_id]",
    ),
    CommandSpec(
        name="discount",
        description="Show discount source coverage status.",
    ),
    CommandSpec(
        name="promo",
        description="Show promotion source coverage status.",
    ),
    CommandSpec(
        name="batch",
        description="Show batch pricing source coverage status.",
    ),
    CommandSpec(
        name="mpw",
        description="Manage Model Price Watcher status, API key readiness, and catalog refresh.",
        args_hint="[status | refresh | key | help]",
    ),
)


def _mpw_help() -> str:
    return "\n".join([
        "Model Price Watcher (`/mpw`) commands:",
        "- `/mpw status` — provider states, snapshot counts, and OPENROUTER_API_KEY check",
        "- `/mpw refresh` — verify OPENROUTER_API_KEY via /api/v1/key and fetch /api/v1/models",
        "- `/mpw key` — check offline whether OPENROUTER_API_KEY is configured",
        "- `/mpw help` — show this command reference",
        "",
        "Pricing & discovery slash commands:",
        "- `/price <offering_id_or_query>` — look up exact offering prices or matching IDs",
        "- `/free` — list active free offerings (with warnings) and ended free runs",
        "- `/deals [--watchlist]` — list recent observed price decreases (optionally filtered to your watchlist)",
        "- `/watchlist [list | add <model> | remove <model> | clear | check]` — optional provider-agnostic watchlist (max 6 models)",
        "- `/provider [provider_id]` — inspect provider coverage",
        "- `/discount`, `/promo`, `/batch` — source coverage status",
        "",
        OPENROUTER_DISCLAIMER,
    ])


def build_command_handlers(
    *,
    db_path_getter: Callable[[], str | None],
    secret_getter: Callable[[str], str | None] | None = None,
) -> dict[str, Callable[..., str]]:
    """Build slash command handlers bound to per-call db_path resolution."""

    def handle_price(raw_args: str = "", **kwargs: Any) -> str:
        query = raw_args.strip() if isinstance(raw_args, str) else ""
        if not query:
            return "Usage: /price <offering_id_or_query>\nExample: /price openai/gpt-4o"
        envelope = run_mpw(["price", query], db_path=db_path_getter())
        return format_price(envelope)

    def handle_free(raw_args: str = "", **kwargs: Any) -> str:
        envelope = run_mpw(["free"], db_path=db_path_getter())
        return format_free(envelope)

    def handle_deals(raw_args: str = "", **kwargs: Any) -> str:
        arg = raw_args.strip().lower() if isinstance(raw_args, str) else ""
        if arg in ("--watchlist", "watchlist"):
            envelope = run_mpw(["deals", "--watchlist"], db_path=db_path_getter())
        elif not arg:
            envelope = run_mpw(["deals"], db_path=db_path_getter())
        else:
            return "Usage: /deals [--watchlist]"
        return format_deals(envelope)

    def handle_watchlist(raw_args: str = "", **kwargs: Any) -> str:
        text = raw_args.strip() if isinstance(raw_args, str) else ""
        if not text:
            envelope = run_mpw(["watchlist", "list"], db_path=db_path_getter())
            return format_watchlist(envelope)
        parts = text.split(None, 1)
        sub = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if sub in ("list", "clear", "check"):
            if rest:
                return f"Usage: /watchlist {sub}"
            envelope = run_mpw(["watchlist", sub], db_path=db_path_getter())
            return format_watchlist(envelope)
        if sub in ("add", "remove"):
            if not rest:
                return f"Usage: /watchlist {sub} <model>"
            envelope = run_mpw(["watchlist", sub, rest], db_path=db_path_getter())
            return format_watchlist(envelope)
        return (
            "Usage: /watchlist [list | add <model> | remove <model> | clear | check]\n"
            "Example: /watchlist add deepseek-v4"
        )

    def handle_provider(raw_args: str = "", **kwargs: Any) -> str:
        arg = raw_args.strip() if isinstance(raw_args, str) else ""
        args = ["provider", arg] if arg else ["provider"]
        envelope = run_mpw(args, db_path=db_path_getter())
        return format_providers(envelope)

    def handle_discount(raw_args: str = "", **kwargs: Any) -> str:
        return format_no_source(run_mpw(["discount"], db_path=db_path_getter()))

    def handle_promo(raw_args: str = "", **kwargs: Any) -> str:
        return format_no_source(run_mpw(["promo"], db_path=db_path_getter()))

    def handle_batch(raw_args: str = "", **kwargs: Any) -> str:
        return format_no_source(run_mpw(["batch"], db_path=db_path_getter()))

    def handle_mpw(raw_args: str = "", **kwargs: Any) -> str:
        sub = raw_args.strip().lower() if isinstance(raw_args, str) else ""
        if sub in ("", "status"):
            envelope = run_mpw(["status"], db_path=db_path_getter())
            key_status = check_key_status(secret_getter=secret_getter)
            return format_providers(envelope, key_status=key_status)
        if sub == "key":
            return format_key_status(check_key_status(secret_getter=secret_getter))
        if sub == "refresh":
            envelope = run_mpw(
                ["refresh"],
                db_path=db_path_getter(),
                secret_getter=secret_getter,
            )
            return format_refresh(envelope)
        return _mpw_help()

    return {
        "price": handle_price,
        "free": handle_free,
        "deals": handle_deals,
        "watchlist": handle_watchlist,
        "provider": handle_provider,
        "discount": handle_discount,
        "promo": handle_promo,
        "batch": handle_batch,
        "mpw": handle_mpw,
    }


def register_commands(
    ctx: Any,
    *,
    db_path_getter: Callable[[], str | None],
    secret_getter: Callable[[str], str | None] | None = None,
) -> None:
    """Register MPW slash commands onto a Hermes PluginContext (never registering /status)."""
    if not hasattr(ctx, "register_command"):
        return
    handlers = build_command_handlers(
        db_path_getter=db_path_getter,
        secret_getter=secret_getter,
    )
    for spec in COMMAND_SPECS:
        kwargs: dict[str, Any] = {
            "name": spec.name,
            "handler": handlers[spec.name],
            "description": spec.description,
        }
        if spec.args_hint:
            kwargs["args_hint"] = spec.args_hint
        ctx.register_command(**kwargs)
