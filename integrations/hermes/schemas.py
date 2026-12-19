"""Tool schemas for the Hermes `model_price_watcher` toolset."""

from __future__ import annotations

from typing import Any

TOOLSET_NAME = "model_price_watcher"

MPW_STATUS_SCHEMA: dict[str, Any] = {
    "name": "mpw_status",
    "description": (
        "Inspect local MPW provider coverage states, snapshot counts, and optionally check "
        "whether OPENROUTER_API_KEY is configured (never returns or exposes the key). "
        "Runs offline and read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "provider": {
                "type": "string",
                "enum": ["openrouter", "cheaper_inference.public.standard"],
                "description": "Optional provider identifier to inspect.",
            },
            "check_key": {
                "type": "boolean",
                "default": True,
                "description": (
                    "When true (default), checks whether OPENROUTER_API_KEY is available in the "
                    "active environment without exposing its value."
                ),
            },
        },
        "additionalProperties": False,
    },
}

MPW_PRICE_SCHEMA: dict[str, Any] = {
    "name": "mpw_price",
    "description": (
        "Look up published catalog pricing and FREE assessment warnings for an exact OpenRouter "
        "offering ID (e.g. 'openai/gpt-4o' or 'meta-llama/llama-3.3-70b-instruct:free'), or return "
        "matching offering ID suggestions. Runs offline and read-only; never compares or recommends models."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "description": "Exact OpenRouter offering ID or case-sensitive substring to search.",
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}

MPW_FREE_SCHEMA: dict[str, Any] = {
    "name": "mpw_free",
    "description": (
        "List currently discoverable free OpenRouter offerings (with full FREE assurance level, "
        "warnings, unresolved items, free_since, and stated_end) and recently ended free runs "
        "(last 30 days). Runs offline and read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "default": 50,
                "description": "Maximum number of rows (and ended entries) to return (1..200, default 50).",
            },
            "filter": {
                "type": "string",
                "description": "Optional case-sensitive substring filter on offering_id.",
            },
            "watchlist_only": {
                "type": "boolean",
                "default": False,
                "description": (
                    "When true, restrict deals to offerings matching the user's optional "
                    "provider-agnostic watchlist (case-insensitive substring match)."
                ),
            },
        },
        "additionalProperties": False,
    },
}

MPW_WATCHLIST_SCHEMA: dict[str, Any] = {
    "name": "mpw_watchlist",
    "description": (
        "Manage or check the user's optional, provider-agnostic model watchlist (up to 6 models). "
        "Actions: 'list' (show watched models), 'add' (add a model), 'remove' (remove a model), "
        "'clear' (clear all), or 'check' (check watched models across all supported providers for "
        "current prices, FREE warnings, and recent observed price decreases). Runs offline."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "add", "remove", "clear", "check"],
                "default": "list",
                "description": "Watchlist action to perform (default: 'list').",
            },
            "model": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Provider-agnostic model name or substring (required for 'add' and 'remove', "
                    "e.g. 'deepseek-v4', 'gpt-4o', or 'openai/gpt-4o')."
                ),
            },
        },
        "additionalProperties": False,
    },
}

MPW_DEALS_SCHEMA: dict[str, Any] = {
    "name": "mpw_deals",
    "description": (
        "List recent observed price decreases (never called discounts or promotions) and qualifying "
        "free/savings entries, preserving all FREE warnings and unresolved_programs on each row. "
        "Runs offline and read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "default": 50,
                "description": "Maximum number of deal rows to return (1..200, default 50).",
            },
            "filter": {
                "type": "string",
                "description": "Optional case-sensitive substring filter on offering_id.",
            },
            "watchlist_only": {
                "type": "boolean",
                "default": False,
                "description": (
                    "When true, restrict deals to offerings matching the user's optional "
                    "provider-agnostic watchlist (case-insensitive substring match)."
                ),
            },
        },
        "additionalProperties": False,
    },
}

MPW_WATCHLIST_SCHEMA: dict[str, Any] = {
    "name": "mpw_watchlist",
    "description": (
        "Manage or check the user's optional, provider-agnostic model watchlist (up to 6 models). "
        "Actions: 'list' (show watched models), 'add' (add a model), 'remove' (remove a model), "
        "'clear' (clear all), or 'check' (check watched models across all supported providers for "
        "current prices, FREE warnings, and recent observed price decreases). Runs offline."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "add", "remove", "clear", "check"],
                "default": "list",
                "description": "Watchlist action to perform (default: 'list').",
            },
            "model": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Provider-agnostic model name or substring (required for 'add' and 'remove', "
                    "e.g. 'deepseek-v4', 'gpt-4o', or 'openai/gpt-4o')."
                ),
            },
        },
        "additionalProperties": False,
    },
}

MPW_REFRESH_SCHEMA: dict[str, Any] = {
    "name": "mpw_refresh",
    "description": (
        "Verify OPENROUTER_API_KEY against OpenRouter's /api/v1/key endpoint and refresh the local "
        "MPW SQLite database from /api/v1/models using OPENROUTER_API_KEY from the Hermes "
        "environment. OpenRouter does not allow scraping; MPW never scrapes web pages and never "
        "stores, logs, or displays your API key."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
}

TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "mpw_status": MPW_STATUS_SCHEMA,
    "mpw_price": MPW_PRICE_SCHEMA,
    "mpw_free": MPW_FREE_SCHEMA,
    "mpw_deals": MPW_DEALS_SCHEMA,
    "mpw_watchlist": MPW_WATCHLIST_SCHEMA,
    "mpw_refresh": MPW_REFRESH_SCHEMA,
}
