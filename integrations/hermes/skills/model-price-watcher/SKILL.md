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

3. **Strict terminology for `deals` (`observed_price_decrease`):**
   - **NEVER** call an `observed_price_decrease` a `"discount"` or `"promotion"`. Always describe it strictly as an **observed price decrease**, citing its `observed_at` timestamp and changed dimensions (`previous` -> `current`).
   - If a deal row (for example, a model whose price dropped to zero) includes a `free` assessment or `unresolved_programs`, always disclose those warnings right beside the deal.

4. **OpenRouter No-Scraping & `OPENROUTER_API_KEY` rules:**
   - When running or explaining `mpw_refresh`, **always** include this disclaimer:
     OpenRouter does not allow web scraping. Model Price Watcher never scrapes web pages; on refresh it makes one authenticated request to OpenRouter's official `/api/v1/models` catalog endpoint using the user's own `OPENROUTER_API_KEY`. The plugin checks for `OPENROUTER_API_KEY` automatically in the Hermes environment, sends it only to OpenRouter for that single request, and never stores, logs, or displays the key.
   - **NEVER ask the user to paste their API key into chat.** If `OPENROUTER_API_KEY` is missing or unscoped, instruct the user to configure `OPENROUTER_API_KEY` in `~/.hermes/.env` (or their active Hermes profile environment).

5. **Memory hygiene:**
   - **NEVER** copy raw pricing catalogs, model lists, or snapshot price tables into `MEMORY.md` or persistent memory.
