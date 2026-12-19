"""Plain-text/Markdown formatting over parsed MPW CLI JSON envelopes."""

from __future__ import annotations

from typing import Any

from integrations.hermes.runner import OPENROUTER_DISCLAIMER

PRICE_NOTE = "Published catalog prices as observed; not a guarantee of final charges."
FREE_NOTE = "Published catalog prices as observed; a free assessment is not a guarantee of free execution."


def _hermes_remedy(remedy: str | None) -> str | None:
    if not remedy:
        return None
    if remedy == "run mpw refresh":
        return "run /mpw refresh"
    return remedy


def _format_error(envelope: dict[str, Any]) -> str:
    error = envelope.get("error") or {}
    code = error.get("code", "unknown_error")
    message = error.get("message", "Unknown error.")
    provider = error.get("provider")
    remedy = _hermes_remedy(error.get("remedy"))
    prefix = f"Error ({code})"
    if provider:
        prefix += f" [{provider}]"
    lines = [f"{prefix}: {message}"]
    if remedy:
        lines.append(f"Remedy: {remedy}")
    return "\n".join(lines)


def _format_unit(unit: dict[str, Any] | None) -> str:
    if not isinstance(unit, dict):
        return ""
    kind = unit.get("kind")
    quantity = unit.get("quantity")
    if kind is None or quantity is None:
        return ""
    if isinstance(quantity, int):
        return f" / {quantity:,} {kind}"
    return f" / {quantity} {kind}"


def _format_component(component: dict[str, Any]) -> str:
    dimension = component.get("dimension", "unknown")
    other = component.get("dimension_other")
    if other:
        dimension = f"{dimension} ({other})"
    role = component.get("role", "unknown")
    state = component.get("amount_state", "unknown")
    amount = component.get("amount")
    if state == "known" and amount is not None:
        currency = component.get("currency")
        if currency == "USD":
            price_text = f"${amount} USD"
        elif currency:
            price_text = f"{currency} {amount}"
        else:
            price_text = str(amount)
        return f"{dimension} ({role}): {price_text}{_format_unit(component.get('unit'))}"
    return f"{dimension} ({role}): {state}"


def _format_warning(warning: dict[str, Any]) -> str:
    code = warning.get("code", "unknown_warning")
    amount = warning.get("amount")
    if amount is not None:
        return f"{code} (amount: {amount})"
    return str(code)


def _format_free_lines(free_block: dict[str, Any], *, indent: str = "") -> list[str]:
    assurance = free_block.get("assurance", "unknown")
    warnings = free_block.get("warnings") or []
    warning_text = ", ".join(_format_warning(w) for w in warnings) if warnings else "none"
    unresolved = free_block.get("unresolved") or []
    free_since = free_block.get("free_since") or "unknown"
    stated_end = free_block.get("stated_end") or "none stated"
    lines = [
        f"{indent}FREE assessment: {assurance}",
        f"{indent}Warnings: {warning_text}",
    ]
    if unresolved:
        lines.append(f"{indent}Unresolved: {', '.join(str(item) for item in unresolved)}")
    lines.append(f"{indent}Free since: {free_since}")
    lines.append(f"{indent}Stated end: {stated_end}")
    return lines


def _format_unresolved_programs(programs: list[dict[str, Any]] | None, *, indent: str = "") -> list[str]:
    if not programs:
        return []
    formatted = ", ".join(
        f"{item.get('reference', 'unknown')} ({item.get('kind', 'unknown')})"
        for item in programs
    )
    return [f"{indent}Unresolved programs: {formatted}"]


def _coverage_stale_notice(coverage: dict[str, Any] | None) -> str | None:
    if not isinstance(coverage, dict):
        return None
    openrouter_cov = coverage.get("openrouter")
    if not isinstance(openrouter_cov, dict):
        return None
    if openrouter_cov.get("state") != "stale":
        return None
    last = openrouter_cov.get("last_successful_refresh") or "unknown"
    return (
        f"Note: OpenRouter data is stale (older than 24 hours; last refresh: {last}). "
        "Run /mpw refresh to update."
    )


def format_price(envelope: dict[str, Any]) -> str:
    """Format an MPW `price` envelope without inventing, ranking, or comparing offers."""
    if not envelope.get("ok"):
        return _format_error(envelope)
    data = envelope.get("data") or {}
    kind = data.get("kind")
    coverage = data.get("coverage")
    stale_notice = _coverage_stale_notice(coverage)

    if kind == "suggestions":
        query = data.get("query", "")
        suggestions = data.get("suggestions") or {}
        ids = suggestions.get("offering_ids") or []
        total = suggestions.get("total", len(ids))
        lines = [f"No exact match for `{query}`."]
        if not ids:
            lines.append("No matching offerings found in the latest catalog.")
        else:
            if total > len(ids):
                lines.append(f"Showing {len(ids)} of {total} matches:")
            else:
                noun = "match" if total == 1 else "matches"
                lines.append(f"Did you mean ({total} {noun}):")
            for offering_id in ids:
                lines.append(f"- {offering_id}")
        if stale_notice:
            lines.append(stale_notice)
        return "\n".join(lines)

    offer = data.get("offer") or {}
    offering_id = offer.get("offering_id", "")
    provider = offer.get("provider", "openrouter")
    observed_at = offer.get("observed_at", "unknown")
    freshness = offer.get("freshness")
    if isinstance(freshness, dict):
        deadline = freshness.get("deadline") or "none"
        freshness_text = f"{freshness.get('state', 'unknown')} (deadline: {deadline})"
    else:
        freshness_text = "none"

    status = offer.get("status") or {}
    is_current = bool(status.get("current"))
    reasons = status.get("reasons") or []
    status_text = "current" if is_current else f"not current ({', '.join(reasons)})"

    lines = [
        f"Offering: {offering_id} (provider: {provider})",
        f"Observed at: {observed_at}",
        f"Freshness: {freshness_text}",
        f"Status: {status_text}",
    ]

    groups = offer.get("groups")
    if groups is None:
        reason_list = ", ".join(reasons) if reasons else "not_current"
        lines.append(f"No current price is shown (reasons: {reason_list}).")
        or_cov = (coverage or {}).get("openrouter") or {}
        remedy = _hermes_remedy(or_cov.get("remedy"))
        if stale_notice:
            lines.append(stale_notice)
        elif remedy:
            lines.append(f"Remedy: {remedy}")
        elif "absent_from_latest" in reasons:
            lines.append("Remedy: run /mpw refresh if you expected it in the latest catalog.")
        return "\n".join(lines)

    has_free = False
    multi_group = len(groups) > 1
    for group in groups:
        indent = "  " if multi_group else ""
        if multi_group:
            lines.append(f"Group {group.get('group_index', 0)}:")
        for component in group.get("prices") or []:
            lines.append(f"{indent}- {_format_component(component)}")
        free_block = group.get("free")
        if free_block is not None:
            has_free = True
            lines.extend(_format_free_lines(free_block, indent=indent))

    lines.extend(_format_unresolved_programs(offer.get("unresolved_programs")))
    lines.append(FREE_NOTE if has_free else PRICE_NOTE)
    return "\n".join(lines)


def format_free(envelope: dict[str, Any]) -> str:
    """Format an MPW `free` envelope with every assurance, warning, and ended run."""
    if not envelope.get("ok"):
        return _format_error(envelope)
    data = envelope.get("data") or {}
    coverage = data.get("coverage") or {}
    or_cov = coverage.get("openrouter") or {}
    cov_state = or_cov.get("state", "unknown")
    last_refresh = or_cov.get("last_successful_refresh") or "none"

    lines = [f"OpenRouter coverage: {cov_state} (last refresh: {last_refresh})"]
    watchlist_meta = data.get("watchlist")
    if isinstance(watchlist_meta, dict):
        watched = watchlist_meta.get("models") or []
        max_models = watchlist_meta.get("max_models", 6)
        if watchlist_meta.get("configured"):
            lines.append(
                f"Watchlist filter ({len(watched)}/{max_models}): {', '.join(watched)}"
            )
        else:
            lines.append(
                f"Watchlist filter active, but no models are configured (optional, up to {max_models}). "
                "Add models with /watchlist add <model>."
            )
    if cov_state == "stale":
        lines.append(
            "Stored data is stale (older than 24 hours); no current free offers are listed. "
            "Run /mpw refresh to update."
        )

    rows = data.get("rows") or []
    if rows:
        lines.append(f"Currently discoverable free offers ({len(rows)}):")
        for row in rows:
            lines.append(f"- {row.get('offering_id', '')} (observed_at: {row.get('observed_at', 'unknown')})")
            groups = row.get("groups") or []
            for group in groups:
                for comp in group.get("prices") or []:
                    is_standard_zero = (
                        comp.get("amount_state") == "known"
                        and comp.get("amount") == "0"
                        and comp.get("dimension") in ("input_tokens", "output_tokens")
                    )
                    if not is_standard_zero:
                        lines.append(f"  * {_format_component(comp)}")
                free_block = group.get("free")
                if free_block is not None:
                    lines.extend(_format_free_lines(free_block, indent="  "))
            lines.extend(_format_unresolved_programs(row.get("unresolved_programs"), indent="  "))
    elif cov_state != "stale":
        lines.append("Currently discoverable free offers: none.")

    ended = data.get("ended") or []
    if ended:
        lines.append(f"Recently ended free runs (last 30 days, {len(ended)}):")
        for entry in ended:
            lines.append(
                f"- {entry.get('offering_id', '')}: {entry.get('reason', 'unknown')} "
                f"(free_since: {entry.get('free_since', 'unknown')}, "
                f"ended_at: {entry.get('ended_at', 'unknown')})"
            )
    elif cov_state != "stale":
        lines.append("Recently ended free runs (last 30 days): none.")

    not_listed = data.get("not_listed") or {}
    not_applicable = not_listed.get("not_applicable_now", 0)
    if not_applicable:
        lines.append(f"Not listed (not applicable now): {not_applicable}")

    lines.append(FREE_NOTE)
    return "\n".join(lines)


def format_deals(envelope: dict[str, Any]) -> str:
    """Format an MPW `deals` envelope.

    Never labels an observed_price_decrease as a discount or promotion, and always discloses
    any free assessment warnings or unresolved programs beside each row.
    """
    if not envelope.get("ok"):
        return _format_error(envelope)
    data = envelope.get("data") or {}
    coverage = data.get("coverage") or {}
    or_cov = coverage.get("openrouter") or {}
    cov_state = or_cov.get("state", "unknown")
    last_refresh = or_cov.get("last_successful_refresh") or "none"

    lines = [f"OpenRouter coverage: {cov_state} (last refresh: {last_refresh})"]
    watchlist_meta = data.get("watchlist")
    if isinstance(watchlist_meta, dict):
        watched = watchlist_meta.get("models") or []
        max_models = watchlist_meta.get("max_models", 6)
        if watchlist_meta.get("configured"):
            lines.append(
                f"Watchlist filter ({len(watched)}/{max_models}): {', '.join(watched)}"
            )
        else:
            lines.append(
                f"Watchlist filter active, but no models are configured (optional, up to {max_models}). "
                "Add models with /watchlist add <model>."
            )
    if cov_state == "stale":
        lines.append(
            "Stored data is stale (older than 24 hours); no current deals are listed. "
            "Run /mpw refresh to update."
        )

    rows = data.get("rows") or []
    has_free = False
    if rows:
        lines.append(f"Listed entries ({len(rows)}):")
        for row in rows:
            lines.append(f"- {row.get('offering_id', '')} (observed_at: {row.get('observed_at', 'unknown')})")
            for reason in row.get("reasons") or []:
                kind = reason.get("kind")
                if kind == "observed_price_decrease":
                    lines.append(
                        f"  Observed price decrease (observed_at: {reason.get('observed_at', 'unknown')}):"
                    )
                    for change in reason.get("changes") or []:
                        dim = change.get("dimension", "unknown")
                        other = change.get("dimension_other")
                        if other:
                            dim = f"{dim} ({other})"
                        prev = change.get("previous")
                        curr = change.get("current")
                        prev_text = prev if prev is not None else "unknown"
                        curr_text = curr if curr is not None else "unknown"
                        direction = change.get("direction", "unknown")
                        lines.append(f"    {dim}: {prev_text} -> {curr_text} ({direction})")
                elif kind == "free":
                    lines.append(
                        f"  Free qualifier (group {reason.get('group_index', 0)}): "
                        f"{reason.get('reason', 'unknown')}"
                    )
                elif kind == "saving":
                    lines.append(
                        f"  Qualified saving (group {reason.get('group_index', 0)} "
                        f"vs ref {reason.get('reference_group_index', 0)}): "
                        f"{reason.get('qualifier', 'unknown')} ({reason.get('outcome', 'unknown')})"
                    )
            for group in row.get("groups") or []:
                free_block = group.get("free")
                if free_block is not None:
                    has_free = True
                    lines.extend(_format_free_lines(free_block, indent="  "))
            lines.extend(_format_unresolved_programs(row.get("unresolved_programs"), indent="  "))
    elif cov_state != "stale":
        if isinstance(watchlist_meta, dict) and watchlist_meta.get("configured"):
            lines.append(
                "No qualifying entries or recent observed price decreases matching your watchlist "
                f"(total unfiltered deals: {watchlist_meta.get('total_unfiltered_rows', 0)})."
            )
        elif isinstance(watchlist_meta, dict) and not watchlist_meta.get("configured"):
            lines.append("No watchlist models configured yet.")
        else:
            lines.append(
                "No qualifying entries or recent observed price decreases "
                "(detecting a price decrease requires at least 2 snapshots taken at different times "
                "with a rate drop between them)."
            )

    not_listed = data.get("not_listed") or {}
    nonzero = [
        (key, not_listed.get(key, 0))
        for key in ("candidates", "decrease_not_recent", "free_usage_limit_unknown")
        if not_listed.get(key, 0)
    ]
    if nonzero:
        summary = ", ".join(f"{key}={val}" for key, val in nonzero)
        lines.append(f"Not listed: {summary}")

    if has_free:
        lines.append(FREE_NOTE)
    elif rows:
        lines.append(PRICE_NOTE)
    return "\n".join(lines)


def format_key_status(key_status: dict[str, Any]) -> str:
    """Format offline OPENROUTER_API_KEY readiness status without revealing any secret."""
    lines = ["OPENROUTER_API_KEY status:"]
    if key_status.get("ok"):
        configured = "yes" if key_status.get("key_configured") else "no"
        lines.append("- key_checked: yes")
        lines.append(f"- configured: {configured}")
        remedy = key_status.get("remedy")
        if remedy:
            lines.append(f"- remedy: {remedy}")
    else:
        error = key_status.get("error") or {}
        lines.append("- key_checked: yes")
        lines.append("- configured: no")
        lines.append(f"- error ({error.get('code', 'credential_scope_error')}): {error.get('message', '')}")
        if error.get("remedy"):
            lines.append(f"- remedy: {error['remedy']}")
    lines.append("")
    lines.append(key_status.get("disclaimer") or OPENROUTER_DISCLAIMER)
    return "\n".join(lines)


def format_providers(
    envelope: dict[str, Any],
    *,
    key_status: dict[str, Any] | None = None,
) -> str:
    """Format MPW `providers` / `provider` / `status` envelope plus optional key status."""
    lines: list[str] = []
    if not envelope.get("ok"):
        lines.append(_format_error(envelope))
    else:
        data = envelope.get("data") or {}
        if "provider" in data:
            entries = [data["provider"]]
        else:
            entries = data.get("providers") or []
        lines.append("Providers:")
        for entry in entries:
            name = entry.get("provider", "unknown")
            state = entry.get("state", "unknown")
            last_refresh = entry.get("last_successful_refresh") or "none"
            snap_count = entry.get("snapshot_count", 0)
            offers = entry.get("offers")
            if isinstance(offers, dict):
                offers_text = (
                    f"present={offers.get('present', 0)}, current={offers.get('current', 0)}"
                )
            else:
                offers_text = "none"
            line = (
                f"- {name}: state={state}, last_successful_refresh={last_refresh}, "
                f"snapshot_count={snap_count}, offers=({offers_text})"
            )
            if state == "stale":
                line += " (stale >24h; run /mpw refresh)"
            lines.append(line)

    if key_status is not None:
        lines.append("")
        lines.append(format_key_status(key_status))
    return "\n".join(lines)


def format_no_source(envelope: dict[str, Any]) -> str:
    """Format MPW `discount` / `promo` / `batch` no-source envelopes."""
    if not envelope.get("ok"):
        return _format_error(envelope)
    coverage = (envelope.get("data") or {}).get("coverage") or {}
    lines = ["No supported source yet."]
    for provider_id, info in coverage.items():
        state = info.get("state", "no_source")
        last_refresh = info.get("last_successful_refresh") or "none"
        lines.append(f"- {provider_id}: state={state}, last_successful_refresh={last_refresh}")
    return "\n".join(lines)


def _format_deal_reasons(reasons: list[dict[str, Any]], *, indent: str = "  ") -> list[str]:
    lines: list[str] = []
    for reason in reasons:
        kind = reason.get("kind")
        if kind == "observed_price_decrease":
            lines.append(
                f"{indent}Observed price decrease (observed_at: {reason.get('observed_at', 'unknown')}):"
            )
            for change in reason.get("changes") or []:
                dim = change.get("dimension", "unknown")
                other = change.get("dimension_other")
                if other:
                    dim = f"{dim} ({other})"
                prev = change.get("previous")
                curr = change.get("current")
                prev_text = prev if prev is not None else "unknown"
                curr_text = curr if curr is not None else "unknown"
                direction = change.get("direction", "unknown")
                lines.append(f"{indent}  {dim}: {prev_text} -> {curr_text} ({direction})")
        elif kind == "free":
            lines.append(
                f"{indent}Free qualifier (group {reason.get('group_index', 0)}): "
                f"{reason.get('reason', 'unknown')}"
            )
        elif kind == "saving":
            lines.append(
                f"{indent}Qualified saving (group {reason.get('group_index', 0)} "
                f"vs ref {reason.get('reference_group_index', 0)}): "
                f"{reason.get('qualifier', 'unknown')} ({reason.get('outcome', 'unknown')})"
            )
    return lines


def format_watchlist(envelope: dict[str, Any]) -> str:
    """Format an MPW `watchlist` envelope (`list`, `add`, `remove`, `clear`, or `check`)."""
    if not envelope.get("ok"):
        return _format_error(envelope)
    data = envelope.get("data") or {}
    action = data.get("action", "list")
    models = data.get("models") or []
    max_models = data.get("max_models", 6)

    if action == "add":
        model = data.get("model", "")
        if data.get("already_present"):
            header = f"Already on watchlist ({len(models)}/{max_models}): {model}"
        else:
            header = f"Added to watchlist ({len(models)}/{max_models}): {model}"
        lines = [header]
        if models:
            lines.append("Watched models: " + ", ".join(models))
        return "\n".join(lines)

    if action == "remove":
        model = data.get("model", "")
        lines = [f"Removed from watchlist ({len(models)}/{max_models}): {model}"]
        if models:
            lines.append("Watched models: " + ", ".join(models))
        else:
            lines.append("Watchlist is now empty.")
        return "\n".join(lines)

    if action == "clear":
        cleared = data.get("cleared_count", 0)
        return f"Cleared watchlist ({cleared} model{'s' if cleared != 1 else ''} removed)."

    if action == "list":
        if not models:
            return (
                f"Watchlist is not configured (0/{max_models} models; optional).\n"
                "Add up to 6 provider-agnostic models to watch for deals with: /watchlist add <model>"
            )
        lines = [f"Watchlist ({len(models)}/{max_models} models, provider-agnostic):"]
        for item in models:
            lines.append(f"- {item}")
        lines.append("Run /watchlist check to inspect current prices and deals, or /deals --watchlist.")
        return "\n".join(lines)

    # action == "check"
    if not models:
        return (
            f"Watchlist is not configured (0/{max_models} models; optional).\n"
            "Add up to 6 provider-agnostic models to watch for deals with: /watchlist add <model>"
        )

    coverage = data.get("coverage") or {}
    lines = [f"Watchlist check ({len(models)}/{max_models} models):"]
    for provider_id, info in coverage.items():
        state = info.get("state", "unknown")
        if state == "no_source":
            continue
        last_refresh = info.get("last_successful_refresh") or "none"
        lines.append(f"Coverage [{provider_id}]: {state} (last refresh: {last_refresh})")
        if state == "stale":
            lines.append(
                "Stored data is stale (older than 24 hours); no current prices are shown. "
                "Run /mpw refresh to update."
            )

    has_free = False
    watched_deals = data.get("deals") or []
    if watched_deals:
        lines.append(f"Matching deals ({len(watched_deals)}):")
        for row in watched_deals:
            matched = ", ".join(row.get("matched_watchlist") or [])
            lines.append(
                f"- {row.get('offering_id', '')} [{row.get('provider', 'unknown')}] "
                f"(matched: {matched}; observed_at: {row.get('observed_at', 'unknown')})"
            )
            lines.extend(_format_deal_reasons(row.get("reasons") or [], indent="  "))
            for group in row.get("groups") or []:
                free_block = group.get("free")
                if free_block is not None:
                    has_free = True
                    lines.extend(_format_free_lines(free_block, indent="  "))
            lines.extend(_format_unresolved_programs(row.get("unresolved_programs"), indent="  "))
    else:
        lines.append("Matching deals: none.")

    lines.append("Watched models:")
    for entry in data.get("entries") or []:
        query = entry.get("query", "")
        offers = entry.get("offers") or []
        if not offers:
            lines.append(f"- {query}: 0 matching offerings")
            continue
        lines.append(f"- {query}: {len(offers)} matching offering{'s' if len(offers) != 1 else ''}")
        for offer in offers:
            status = offer.get("status") or {}
            provider_id = offer.get("provider", "unknown")
            offering_id = offer.get("offering_id", "")
            if not status.get("current"):
                reasons = ", ".join(status.get("reasons") or ["not_current"])
                lines.append(f"  - {offering_id} [{provider_id}]: not current ({reasons})")
                continue
            lines.append(f"  - {offering_id} [{provider_id}] (observed_at: {offer.get('observed_at', 'unknown')}):")
            for group in offer.get("groups") or []:
                for component in group.get("prices") or []:
                    lines.append(f"    {_format_component(component)}")
                free_block = group.get("free")
                if free_block is not None:
                    has_free = True
                    lines.extend(_format_free_lines(free_block, indent="    "))
            lines.extend(_format_unresolved_programs(offer.get("unresolved_programs"), indent="    "))

    lines.append(FREE_NOTE if has_free else PRICE_NOTE)
    return "\n".join(lines)


def format_refresh(envelope: dict[str, Any]) -> str:
    """Format MPW `refresh` envelope, always including the OpenRouter disclaimer."""
    disclaimer = envelope.get("disclaimer") or OPENROUTER_DISCLAIMER
    if not envelope.get("ok"):
        return f"{_format_error(envelope)}\n\n{disclaimer}"

    providers = (envelope.get("data") or {}).get("providers") or []
    lines = ["OpenRouter refresh completed:"]
    for entry in providers:
        lines.append(f"- provider: {entry.get('provider', 'openrouter')}")
        lines.append(f"- result: {entry.get('result', 'ok')}")
        lines.append(f"- snapshot_id: {entry.get('snapshot_id')}")
        lines.append(f"- observation_count: {entry.get('observation_count')}")
        lines.append(f"- completed_at: {entry.get('completed_at')}")
        lines.append(f"- key_checked: {'yes' if envelope.get('key_checked', True) else 'no'}")
        lines.append(f"- key_verified: {'yes' if entry.get('key_verified') else 'no'}")
        lines.append(f"- key_sent: {'yes' if entry.get('key_sent') else 'no'}")
    lines.append("")
    lines.append(disclaimer)
    return "\n".join(lines)
