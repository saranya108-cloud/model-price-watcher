---
name: model-price-watcher
description: Factual lookup of local OpenRouter catalog prices, FREE assessments and warnings, and observed price decreases via Model Price Watcher.
---

# Model Price Watcher (`model-price-watcher`)

Use the `mpw_*` tools for **factual catalog pricing lookup only**.

## Strict Behavioral Rules

1. **No model choice, quality ranking, or routing:**
   - Never recommend, choose, or rank models by quality or capability.
   - Never compare prices across providers or imply model equivalence.
   - Only report factual catalog data for models the user asks about or lists returned by the tools.
   - Never invent prices or fill in missing/stale rates. When data is stale (>24 hours) or an offering is not current, state clearly that no current price is shown and suggest running `/mpw refresh` (or `mpw_refresh`).

2. **FREE assessments & warnings must always be disclosed in full:**
   - Whenever an offering or deal row carries a `free` assessment, **always** report:
     - `assurance`: `verified`, `qualified`, or `possible`
     - Every warning code in `warnings` (such as `usage_limit_unknown`, `additional_charges_unresolved`, `partial_zero_rate_only`, plus any warning `amount`)
     - Any `unresolved` items and `unresolved_programs`
     - `free_since`
     - `stated_end` (explicitly `"none stated"` when `null`/`None`)
   - Always state clearly that **published catalog prices as observed and a FREE assessment are not a guarantee of free execution or final charges**.

3. **Strict terminology and first-run behavior for `deals` (`observed_price_decrease`):**
   - **NEVER** call an `observed_price_decrease` a `"discount"` or `"promotion"`. Always describe it strictly as an **observed price decrease**, citing its `observed_at` timestamp and changed dimensions (`previous` -> `current`).
   - If a deal row (for example, a model whose price dropped to zero) includes a `free` assessment or `unresolved_programs`, always disclose those warnings right beside the deal.
   - `deals` requires at least 2 snapshots with an observed price drop between them, so a newly initialized 1-snapshot database returns 0 rows by design; explain this clearly when `/deals` or `mpw_deals` returns 0 rows on a 1-snapshot database.

4. **OpenRouter No-Scraping, Key Verification, & `OPENROUTER_API_KEY` rules:**
   - When running or explaining `mpw_refresh`, **always** include this disclaimer:
     OpenRouter does not allow web scraping. Model Price Watcher never scrapes web pages; on refresh it verifies your `OPENROUTER_API_KEY` against OpenRouter's `/api/v1/key` endpoint and fetches `/api/v1/models` in one authenticated session, and never stores, logs, or displays your key. Note: OpenRouter filters `/api/v1/models` per account, so catalog counts reflect your account's visible offerings.
   - Pre-flight key verification against `/api/v1/key` returns `credential_invalid` on HTTP 401/403 so invalid keys cannot silently store an unauthenticated fallback catalog.
   - Because OpenRouter applies per-account catalog filtering (such as account privacy/provider settings), switching keys or accounts changes how many models `/api/v1/models` returns and the observed catalog universe.
   - **NEVER ask the user to paste their API key into chat.** If `OPENROUTER_API_KEY` is missing or unscoped, instruct the user to configure `OPENROUTER_API_KEY` in `~/.hermes/.env` (ensuring `OPENROUTER_API_KEY=<your-openrouter-key>` is **uncommented**, with no leading `#`) or in their active Hermes profile environment.

5. **Optional provider-agnostic watchlist (up to 6 models):**
   - Users may optionally configure up to 6 provider-agnostic model names/substrings using `mpw_watchlist` (`list`, `add`, `remove`, `clear`, `check`) or `/watchlist`, and filter deals via `mpw_deals(watchlist_only=True)` or `/deals --watchlist`.
   - Watchlist entries are never required, are stored locally in `watchlist.json` (not in SQLite or `MEMORY.md`), and match offerings across all supported providers by case-insensitive substring.
   - Always preserve all FREE assessment warnings, `unresolved_programs`, and strict `observed_price_decrease` terminology when reporting watchlist results.

6. **Memory hygiene:**
   - **NEVER** copy raw pricing catalogs, model lists, or snapshot price tables into `MEMORY.md` or persistent memory.
