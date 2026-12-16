# model-price-watcher

Model Price Watcher is an open-source pricing-intelligence tool for people who already know which LLMs they want to use. It helps them find the best current price for those models, including discounts, free routes, promotions, batch rates, cached-input rates, and time-dependent rates.

LLM pricing changes constantly. Providers introduce temporary discounts, free routes, batch pricing, time-dependent rates, and promotions that can be easy to miss.

Model Price Watcher answers a practical question:

> Where can I run the models I already use at the best price right now?

You choose the model. Model Price Watcher helps you find the best available price for it.

It does not evaluate model quality, choose or recommend models, route inference, or automatically switch models or providers.

## Product direction

Model Price Watcher (MPW) is intended to become a public Hermes plugin for finding and comparing AI inference pricing across multiple providers. **The capabilities and commands in this section are planned, not claims about the current implementation.**

MPW should remain a standalone pricing engine. Provider acquisition, pricing semantics, historical records, and comparison logic should stay inside MPW, with the future Hermes plugin consuming a stable MPW interface rather than duplicating that logic.

The intended user experience is simple and decision-oriented: show the price, where to access it, and the conditions that matter for a model the user has chosen. Cross-provider discovery should be the default, with provider-specific filtering and drill-down available.

- `/price <model>` — regular/list input and output pricing across providers.
- `/discount` — discounted models, discounted price, normal/list price, and provider or access location.
- `/free` — free models, where to access them, and meaningful usage limits.
- `/promo` — promotional price, regular/list price, provider, and time in force.
- `/batch` — batch pricing compared with regular/list pricing.
- `/deals` — consolidated current deals.
- `/provider` — list and browse supported providers, then drill into price, discount, free, promo, and batch information for a selected provider.

Implementation details remain open for the upcoming council decision.

## What it watches

### Implemented library support

The Python library supports OpenRouter catalog history and a separate Cheaper
Inference **public catalog evidence and historical advertised-price** history. Exact offering IDs remain
distinct, including case and suffixes. There is no automatic model selection,
alias matching, routing, or switching. The broader features and commands below
are plans, not a delivered command-line interface.

`cheaper_inference.public.standard` identifies the acquisition view/stream.
Current v2 raw evidence may include pricing scopes or service tiers other than
that nominal Standard acquisition view. Revision 3 does **not numerically
certify** any of those scopes or establish authoritative current Standard prices.

Exact metadata selects one of two contracts; mixed combinations are rejected
without fallback or inference from row shape:

- Historical `cheaper-inference-public-models-v1` with
  `ci-advertised-base-token-v1` preserves the Tranche F interpretation. Its
  eligible quotes describe observed advertised base token rates, with no guarantee
  of final charges, availability, savings, or free execution. A true ZDR flag
  without an explicit route retains an evidence-only row; a non-null ZDR route
  rejects the whole v1 Standard catalog. Unknown prices are not zero.
- Current `cheaper-inference-public-models-v2` with
  `ci-advertised-evidence-only-v2` retains complete raw evidence and deliberately
  prohibits **all numeric pricing**. Every observation has `advertised_quote=None`,
  no legacy numeric prices, and reason `numeric_scope_semantics_unestablished`.
  There is no full, partial, or both-unknown quote object. Top-level prices,
  scope rates, service tiers, ZDR capability, default scope, effective/expiry
  metadata, rounding and derived rates confer no numeric authority.

This v2 prohibition differs from historical v1 route-based rejection: unfamiliar
route, condition and pricing/media-unit strings remain exact evidence without
semantic mapping, conversion or numeric interpretation. V2 requires `endpoint`
as a string and `supported_endpoints` as an array of strings; neither selects a
routing endpoint or price. Wrong structural types are rejected. Unknown row and
nested scope fields remain evidence; scope contents have no inferred precedence
or closed semantic allowlist.
Historical v1 records remain readable under their original policy. A transition
between v1 and v2 produces an unsupported-quote comparison/event barrier; stale
v1 prices and decrease events cannot become current v2 numeric quotes.

The retained G1b Attempt 01 body is an offline regression fixture. Revision 3
does not justify Attempt 02. A future numeric-price policy requires new semantic
evidence and separate architecture, review and authorization. Tranche G remains
incomplete; Outcome B and restored numeric Standard pricing are not established.
Under v2, a successful compatible runner execution can mechanically yield
A=true, B=false, C=true. C is determined by the policy's quote prohibition,
not new evidence of provider numeric-price absence. B is unreachable under v2,
so a v2 compatibility run cannot satisfy the G1 A+B gate or authorize Attempt 02.

Use `providers.cheaper_inference.parse_catalog` for supplied JSON,
`cheaper_inference_acquisition.scan_cheaper_inference` for one explicitly invoked
keyless request, and `advertised_queries.view_selected_advertised_offerings` for
selected exact IDs. The scanner uses only the fixed public catalog URL and an
injected transport/clock. It has no credentials, retries, pagination, scheduler,
or inference calls. Failed scans and remote empty catalogs do not replace history;
an explicitly written successful offline empty catalog is an absence barrier.

```python
from datetime import datetime, timezone
from model_price_watcher.storage import open_database
from model_price_watcher.advertised_queries import view_selected_advertised_offerings

connection = open_database("history.sqlite")
try:
    report = view_selected_advertised_offerings(
        connection, offering_ids=["your-exact-catalog-id"],
        now=datetime.now(timezone.utc),
    )
    for lookup in report.lookups:
        if lookup.current_observation is not None:
            quote = lookup.current_observation.advertised_quote
            if quote is not None:
                print("Observed advertised input price:", quote.input_usd_per_million)
finally:
    connection.close()
```

`recent_observed_advertised_decrease_ids` reports decreases observed less than
seven days ago with both components known, unchanged billing basis, and neither
component increasing. Even a decrease smaller than 5% counts here. Repeated
unchanged observations do not refresh that window. Absence, unknown components,
changed basis, unsupported quotes, or time discontinuity clear the event.
An expired unchanged event remains available for historical explanation.

`zero_advertised_base_token_rate_ids` means “Zero advertised base token rates;
other charges or conditions may apply.” These quotes never enter legacy deal or
zero-token lists. An absent selected ID means “Not observed in the latest public
Standard catalog.” A changed basis means “Price basis changed; no comparable
decrease calculated.” Public source metadata declares interpretation and does
not authenticate supplied offline JSON or establish upstream freshness.

### Offers layer (Gate 1b)

`model_price_watcher.offers` interprets the stored history as offers. It is a
read-only library layer: it adds no command, makes no request, changes no
schema and writes nothing to the database.
`offers.interpret.read_offers(connection, providers=..., now=...)` reads each
named provider's successful snapshots in one read transaction and returns an
`InterpretationReport`. The caller supplies `now`; the layer reads no clock.

What is interpreted:

- **OpenRouter** (`openrouter-models-v1`): each stored row is first re-derived
  from its retained raw record. A consistent row becomes one offer with input
  and output token list rates in USD per million tokens. Every other pricing
  key is retained without conversion or meaning, and is treated as something
  that may affect the price.
- **Cheaper Inference v1** (historical): a row with an advertised quote becomes
  one offer with its advertised base token rates. A row without a quote is
  evidence only.
- **Cheaper Inference v2**: evidence only. No offer, no price and no FREE
  assessment is produced.

The report holds each offer's history as occurrences (a new occurrence begins
when the commercial content changes), its status and freshness at `now`,
factual classifications, observed price changes, FREE assessments, deal
candidates, and digests of the input, the policy manifest and the results.
Every derived fact refers to the stored rows it rests on.

**FREE.** An offer is assessed as FREE when its input and output token rates
are both known and zero. Each assessment carries an assurance level
(`verified`, `qualified` or `possible`) and structured warnings:

- An OpenRouter row with zero rates and no other pricing key is `verified`,
  and always carries `usage_limit_unknown`, because the catalog states no
  usage limit. `verified` describes the catalog pricing record; it is not
  evidence of a completed free request.
- An OpenRouter row with zero rates and any other pricing key is `possible`,
  with `additional_charges_unresolved` and `usage_limit_unknown`.
- A Cheaper Inference v1 row with zero rates is `possible`, with
  `partial_zero_rate_only` (only the advertised base token rates are known),
  `additional_charges_unresolved` and `usage_limit_unknown`.

**Deal candidates.** The report can mark an offer as a deal candidate for
three kinds of reason: a FREE assessment at `verified` or `qualified`
assurance, a qualified saving, or an observed price decrease. Each applies
only under further conditions, and only to an offer that is current at `now`;
the exact rule is `deal_candidate` in `offers/changes.py`. `possible`
assurance contributes no FREE reason. A deal candidate is a factual record;
it holds no wording, percentage or recommendation.

What this layer does not claim:

- The report compares no two offers. It holds no cross-provider comparison,
  no model matching across sellers and no "cheapest" result. The library's
  comparison functions accept two offers when called directly; the report
  never calls them that way.
- Discount, promotion, batch, service-tier and time-window classifications and
  their savings checks exist in the layer, but the current provider policies
  state only list rates, so the report contains none of them for stored data.
- It does not guarantee final charges, availability or free execution, and it
  does not choose, rank, recommend or route models.
- This layer itself delivers no command-line interface and no Hermes plugin.
  The `mpw` command described next reads its report.

### The `mpw` command (candidate interface, `api_version` 0.1)

`model_price_watcher.api` is the supported import surface, and the `mpw`
command prints what its functions return. Both are provisional. **Requires
Python 3.11 or newer** (use `python3.11` explicitly on systems where
`python3` points to an older release such as macOS system Python 3.9). After
`pip install -e .` the command is `mpw`; without installing, it is
`PYTHONPATH=src python3.11 -m model_price_watcher.cli`.

```text
mpw refresh            scan the OpenRouter catalog once and, if the scan
                       succeeds, store the snapshot
mpw price <text>       the offering with exactly this id, with its list
                       prices when it is current; if there is none, up to
                       20 ids of the latest snapshot that contain the text
mpw free               the offers the report assesses as free and
                       discoverable now, each with its warnings, and the
                       free runs that ended in the last 30 days
mpw deals              the deal candidates of the offers layer that have a
                       reason to be listed
mpw provider [<id>]    what is stored for each provider, or for one
mpw status             the same as mpw provider with no id
mpw discount           no supported source yet (also: mpw promo, mpw batch)
```

- These are published prices as they were observed. A free assessment is not
  a guarantee of free execution.
- On OpenRouter data today the only reason `deals` lists an offer for is a
  price decrease observed in the last 30 days between stored snapshots, so a
  database with one snapshot lists none. It is never called a discount or a
  promotion.
- Options: `--json` and `--db PATH`. With `--json`, standard output is one JSON
  envelope and one newline. Without it, an answer is printed as indented plain
  text, which is not a stable format, and a command line that cannot be read
  prints its reason and the usage to standard error.
- The database is the one named by `--db`, else by the environment variable
  `MPW_DB`, else `~/.model-price-watcher/mpw.sqlite3`. `refresh` is the only
  command that uses the network or writes, and it runs only when asked. Every
  other command is offline and opens the database for reading only, so it
  never creates or changes one.
- An offer's current prices are shown only when it was observed less than 24
  hours ago. When the latest snapshot has offers and none is that recent,
  `free` and `deals` list nothing and the answer says `stale`. Nothing is
  scanned on a schedule, so run `mpw refresh` again.
- **The OpenRouter key.** `mpw refresh` needs your own OpenRouter API key in the
  environment variable `OPENROUTER_API_KEY`, and reads it from nowhere else. On
  `refresh`, it first verifies `OPENROUTER_API_KEY` against
  `https://openrouter.ai/api/v1/key` (`key_verified`) before reading
  `/api/v1/models` (`key_sent`), sending the key to OpenRouter and to nowhere
  else. If `/api/v1/key` rejects the key with HTTP 401 or 403, `refresh` refuses
  with `credential_invalid` without storing a snapshot. OpenRouter filters
  `/api/v1/models` per authenticated account, so catalog counts reflect the
  offerings visible to that key. The key is never stored and never printed; the
  answer of `refresh` reports only `key_sent` and `key_verified`. Without a
  usable key, no request is made and nothing is created. No other command reads
  the key.

### Database compatibility

New empty databases initialize at schema version 2. Version-1 databases require
the explicit choice `open_database(path, migrate_v1=True)`. This transaction adds
the nullable advertised-quote column and preserves legacy records; it does not
reinterpret OpenRouter prices. Version-1 software cannot read the resulting
version-2 database. Backup creation and downgrade are not provided here.

Only the exact supported schema is accepted. Custom columns, constraints,
indexes, triggers, views, and SQLite `ANALYZE` statistics are refused, with no
automatic repair. Invalid stored evidence fails before selected-ID filtering.
If rollback fails, the original exception retains the rollback failure as
context; discard and reopen the indeterminate connection rather than reuse it.

Migration tests use disposable fixtures. Existing user data is not migrated as
part of installation or validation. Run the offline suite from the repository
(requires Python 3.11 or newer):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3.11 -m unittest discover -s tests -v
```

### Planned coverage

Model Price Watcher is intended to track:

- Standard input and output token pricing
- Cached-input pricing
- Free model routes
- Temporary provider promotions
- Percentage discounts
- Batch pricing
- Time-of-use pricing
- Provider-specific specials
- Price increases and decreases
- Promotion start and expiration dates when available

The goal is to make changing inference prices visible for models users have already selected.

## Example

Instead of displaying only:

```text
Model A
Input: $2.00 / 1M tokens
Output: $10.00 / 1M tokens
```

Model Price Watcher should eventually be able to report:

```text
🔥 MODEL DEAL
Model A
Provider: Example Provider
Input:  $2.00 / 1M tokens
Output: $10.00 / 1M tokens
Discount: 50%
Previous observed price:
Input:  $4.00 / 1M
Output: $20.00 / 1M
First observed: 2026-09-18
Promotion expiration: Unknown
```

For time-dependent pricing:

```text
⏰ OFF-PEAK PRICING
Model B
Provider: Example Provider
Off-peak pricing begins in 35 minutes.
Current output price: $1.00 / 1M
Off-peak output price: $0.50 / 1M
Potential savings: 50%
```

## Initial scope

Version 0.1 will intentionally be small.

The first release is planned to include:

- OpenRouter pricing support
- Detection of free and discounted routes
- Normalized input/output pricing
- Local price-history storage
- Meaningful price-change detection
- A simple current-deals view
- Current-price lookup by model name

Additional providers can be added through independent provider adapters.

## Planned provider support

Potential providers include:

- OpenRouter
- DeepSeek
- Cheaper Inference
- NanoGPT
- Nous Research
- Other inference providers with publicly accessible pricing

Provider support will be added incrementally.

## Commands

The initial interface is expected to include commands such as:

```text
/deals
```

Find notable current deals, including discounts and free routes. This command surfaces pricing opportunities; it does not recommend models based on quality or capability.

```text
/price <model>
```

Look up current pricing for a model across supported providers.

Future versions may include:

```text
/watch <model>
```

Monitor a selected model for meaningful future price changes.

```text
/compare <model>
```

Compare current pricing for the same model across supported providers.

## Local-first design

Model Price Watcher is intended to be local-first.

Where practical:

- Price history is stored locally.
- No Model Price Watcher account is required.
- No telemetry is required.
- No user API keys are uploaded to Model Price Watcher.
- Public pricing sources are preferred.
- Provider adapters remain modular and replaceable.

The initial local datastore is expected to use SQLite.

## Hermes integration

### Implemented Hermes Agent v2 plugin

The repository includes a Hermes Agent v2 plugin (`plugin.yaml`,
`integrations/hermes/`) providing the `model_price_watcher` toolset
(`mpw_status`, `mpw_price`, `mpw_free`, `mpw_deals`, `mpw_refresh`) and slash
commands (`/mpw`, `/price`, `/free`, `/deals`, `/provider`, `/discount`,
`/promo`, `/batch`). The plugin executes `mpw --json` as an isolated subprocess
and checks `OPENROUTER_API_KEY` via `agent.secret_scope` (or `os.environ` when
`agent.secret_scope` is absent) without storing or displaying the key.

### Planned cross-provider design

Beyond the implemented v2 plugin, Model Price Watcher is being designed with broader Hermes Agent integration in mind.

A Hermes plugin could expose tools such as:

```python
model_deals()
```

or:

```python
model_price("model-name")
```

This would allow an agent to ask questions such as:

Where is the model I use cheapest right now?

Is a model I use currently available through a free route?

Is this model discounted on another provider?

Would waiting for an off-peak window reduce the cost of this batch job?

Model Price Watcher reports pricing opportunities only. It does not:

- Choose a model
- Rank models by quality or intelligence
- Recommend a "best model"
- Automatically switch models or providers
- Route inference
- Change account settings
- Initiate paid inference

## Longer-term ideas

Possible future features include:

- Telegram or other notification alerts
- Historical price charts
- User-defined discount thresholds
- Promotion-expiration tracking
- Route capability metadata
- Route compatibility filters
- Context-window filtering
- Batch-price comparison
- Effective cost estimates for selected models
- Observed cost-per-successful-task for selected models
- Provider reliability history
- Scheduled price scans
- Cross-provider model aliases
- Web dashboard

Eventually, Model Price Watcher could combine price information with observed agent performance for models users have already selected.

That would help users distinguish between:

> the lowest price per token for a selected model

and

> the lowest effective cost when that model reliably completes the job.

This would provide cost context, not model-quality rankings or recommendations.

## Data accuracy

Model prices can change without notice. For each observed price, Model Price Watcher should record:

- The source of each price
- When that price was observed
- Whether a price appears standard, promotional, free, batch-only, or time-dependent

Users should verify provider pricing before making significant purchasing or routing decisions.

Model Price Watcher is an independent project and is not affiliated with, endorsed by, or operated by any model provider or inference platform.

## Contributing

Contributions will be welcome as the project develops.

Useful contributions may include:

- New provider adapters
- Pricing-source improvements
- Tests
- Model-name normalization
- Documentation
- Promotion detection
- Price-history tools

Provider adapters should remain isolated so that changes to one provider do not affect the rest of the system.

## License

MIT License.

See [LICENSE](LICENSE) for details.

---

Model Price Watcher

Because the best price for the model you already chose can change before you notice.
