# selfhealbaseline

A self-healing web-scraping baseline built on Scrapy. Scrapers rot silently — a
site tweaks its markup, renames a field, or changes pagination, and the crawl
keeps running "green" while the data quietly goes wrong. This project wraps a
standard Scrapy stack in a closed loop that **detects** those failures,
**diagnoses** them into a machine-readable report, and hands that report to an
**agent that repairs the selectors** — with a human gate before anything ships.

Built and validated against [`books.toscrape.com`](https://books.toscrape.com)
on Scrapy + scrapy-poet + scrapy-zyte-api, with Spidermon for monitoring.

## The loop: Detect → Diagnose → Fix → Verify

1. **Detect** — a crawl runs a Spidermon monitor suite at close.
2. **Diagnose** — if anything fails, an action writes
   `reports/heal-<spider>-<timestamp>.json`: which monitors failed, which fields,
   sample bad URLs, and a *remediation map* pointing at the exact page object,
   fixture, and `savefixture` command needed to fix it.
3. **Fix** — `scripts/heal_agent.py` (Claude via the Anthropic API) reads the
   report, re-saves a fresh fixture, repairs the selectors, and updates the
   expected-output fixtures — using only a confined toolset (read/write file,
   `savefixture`, pytest), never arbitrary access.
4. **Verify** — the script runs the test suite and a re-crawl, then prints a diff
   for review. **It never auto-commits.**

### What it catches

| Failure mode | How it's detected |
|---|---|
| **Layout / markup changes** (selectors break) | Field-coverage monitor — a field that goes null trips its threshold |
| **Silent data drift** (green job, wrong values) | JSONSchema validation + **semantic/cross-field rules**, a **canary product** pinned to known-good values, and a **distinct-value drift** check that catches "every record is identical" |
| **Schema drift** (fields renamed/moved) | Coverage + validation on the modelled fields; semantic/canary catch representation changes |
| **Pagination / navigation changes** | Item-count floor + run-to-run regression + a "0 items despite good responses → listing selector" heuristic |
| **Coverage drops** (partial catalogue) | Item count compared against the median of recent runs |

The standout result: the loop catches **silent drift that looks healthy**. When a
broken selector pulled the boilerplate "Product Description" heading into every
product's `name` — a valid, non-null, schema-passing value — field coverage stayed
green, but the canary, semantic, and drift monitors all fired, and the report
pinpointed `name` → the product page object. The fixing agent then restored the
correct selector and the tests went green, end to end.

## Requirements

- **Python ≥ 3.12**
- [`uv`](https://github.com/astral-sh/uv) for dependency management
- A **Zyte API key** (`ZYTE_API_KEY`) — used by scrapy-zyte-api and `savefixture`
- An **Anthropic API key** (`ANTHROPIC_API_KEY`) — only needed to run the
  self-healing agent

> Credentials are read from the environment. **Never commit them** — `.env` files
> and key material are gitignored.

```bash
export ZYTE_API_KEY="..."
export ANTHROPIC_API_KEY="..."   # only for scripts/heal_agent.py
```

## Setup

```bash
# Install dependencies into a local .venv
uv sync

# (Optional) clone the behaviour specs alongside the project — they live in a
# separate repo and are not vendored here.
git clone https://github.com/zytelabs/scrapy-openspec.git
```

## Usage

### Run a crawl

```bash
uv run scrapy crawl books
```

Items are written to `output.db` (SQLite, via `base/pipelines.py`). At spider
close, the Spidermon suite evaluates the run; on any failure it writes a heal
report to `reports/`.

Bound a run and tune monitor thresholds at the command line, e.g.:

```bash
uv run scrapy crawl books -s CLOSESPIDER_ITEMCOUNT=50 -s SPIDERMON_MIN_ITEMS=50
```

### Heal a broken crawl

```bash
# Heal the latest report
uv run python scripts/heal_agent.py

# Heal a specific report
uv run python scripts/heal_agent.py --report reports/heal-books-<ts>.json

# Preview the prompt without calling the API or editing anything
uv run python scripts/heal_agent.py --dry-run

# Tune the run
uv run python scripts/heal_agent.py --max-iterations 30 --model claude-opus-4-8
```

The agent repairs the page objects, verifies with pytest and a re-crawl, and
prints the working-tree diff. Review and commit the diff yourself.

Inside Claude Code, the `/heal` skill drives the same loop interactively.

### Run the tests

```bash
uv run pytest        # 36 tests covering monitoring + report/remediation logic
```

Tests run entirely against saved HTML fixtures under `tests/fixtures/` — no live
network calls.

## Project layout

| Path | Purpose |
|---|---|
| `base/spiders/books.py` | Domain-agnostic spider: follows listing → product, yields items |
| `base/pages/` | scrapy-poet page objects (one file per domain) with the `@field` selectors |
| `base/items.py` | Plain `attrs` item definitions (`Product`, `ProductList`) |
| `base/pipelines.py` | `SQLitePipeline` — persists items to `output.db` |
| `base/monitors.py` | Spidermon monitor suite (coverage, validation, regression, semantic, canary, drift) |
| `base/quality.py` | Quality rules: semantic / canary / distinct-value drift |
| `base/actions.py` | Heal-report action + remediation map |
| `base/schemas/product.json` | JSONSchema for item validation |
| `base/settings.py` | Scrapy + Spidermon config, coverage rules, thresholds, `HEAL_PAGE_OBJECTS` map |
| `scripts/heal_agent.py` | The self-healing agent (Anthropic API, confined toolset) |
| `scripts/clean_fixture.py` | Fixture HTML cleanup helper |
| `tests/` | pytest suite + saved HTML fixtures |
| `docs/self-healing.md` | Full internal write-up of the approach and its limits |
| `reports/` | Heal reports + run-to-run stats history (gitignored runtime output) |

## How it generalises

Detection thresholds, the canary, semantic rules, and the page-object →
remediation map are all configuration in `base/settings.py`. The behaviour is
captured as a spec (the `scrapy-openspec` `monitoring` spec), so the same pattern
drops onto any spider in the stack.

### Honest limits (today)

- **Unmodelled new fields are invisible** — a field the site adds that we don't
  already extract can't be flagged.
- **Regression/drift need a baseline** — the run-to-run checks need ≥2 prior runs
  before they engage.
- **Fixing is human-gated by design** — the agent proposes and verifies; a person
  reviews the diff and commits.

See [`docs/self-healing.md`](docs/self-healing.md) for the full write-up.
