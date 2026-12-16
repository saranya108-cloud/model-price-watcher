# Model Price Watcher (`model-price-watcher`)

Local-first LLM inference pricing, free-route warnings, and observed price-decrease tracker powered by Model Price Watcher (MPW).

## OpenRouter No-Scraping & API Key Disclaimer

- **OpenRouter does not allow web scraping.** Model Price Watcher never scrapes web pages; when you run a refresh, it makes a single authenticated request to OpenRouter's official `/api/v1/models` catalog endpoint.
- **Supply your own `OPENROUTER_API_KEY`** (for example, in `~/.hermes/.env` — never paste your API key into chat). The plugin automatically checks for `OPENROUTER_API_KEY` in your Hermes environment, sends it only to OpenRouter during `refresh`, and **never stores it in SQLite, logs it, or displays it**.
- **All query commands run offline and read-only.** Commands such as `price`, `free`, `deals`, `provider`, and `status` make no network requests and open the local SQLite database strictly read-only.

## Setup

1. Add your own key to `~/.hermes/.env`:

   ```bash
   OPENROUTER_API_KEY=<your-openrouter-key>
   ```

2. Verify your setup and refresh the local catalog snapshot:

   - `/mpw key` — check offline whether `OPENROUTER_API_KEY` is configured in your environment
   - `/mpw refresh` — fetch the latest OpenRouter `/api/v1/models` snapshot into local SQLite
   - `/mpw status` — inspect provider coverage and key status

## Slash Commands

- `/mpw status` — show provider states, snapshot counts, and `OPENROUTER_API_KEY` readiness
- `/mpw refresh` — refresh the OpenRouter catalog snapshot using your `OPENROUTER_API_KEY`
- `/mpw key` — check offline whether `OPENROUTER_API_KEY` is configured (never prints the key)
- `/mpw help` — show MPW plugin usage and command summary
- `/price <model>` — show current list rates and free warnings for an exact OpenRouter offering ID, or matching suggestions
- `/free` — list currently discoverable free offerings (with assurance level and warnings) and recently ended free runs
- `/deals` — list recent observed price decreases (never called discounts or promotions) and qualifying free/savings rows
- `/provider [id]` — inspect supported provider states (`openrouter`, `cheaper_inference.public.standard`)
- `/discount`, `/promo`, `/batch` — check coverage status (currently reports no supported source yet)

## Pricing Disclaimer

Observed prices are **published catalog rates as observed** at snapshot time, not a guarantee of final charges, availability, or free execution.
