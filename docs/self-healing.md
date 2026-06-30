# Self-Healing Scraper — Internal Write-Up

## The problem

Scrapers rot silently. A site tweaks its markup, renames a field, or changes
pagination, and the crawl keeps running "green" while the data quietly goes wrong.
We built a closed loop on top of our standard Scrapy stack that **detects** these
failures, **diagnoses** them into a machine-readable report, and hands that report
to an **agent that fixes the selectors** — with a human gate before anything ships.

Built and validated against `books.toscrape.com` on Scrapy + scrapy-poet +
scrapy-zyte-api, with Spidermon for monitoring.

## The loop

**Detect → Diagnose → Fix → Verify.**

1. **Detect** — a crawl runs a Spidermon monitor suite at close.
2. **Diagnose** — if anything fails, an action writes
   `reports/heal-<spider>-<timestamp>.json`: which monitors failed, which fields,
   sample bad URLs, and a *remediation map* pointing at the exact page object,
   fixture, and `savefixture` command to fix it.
3. **Fix** — `scripts/heal_agent.py` (Claude via the Anthropic API) reads the
   report, re-saves a fresh fixture, repairs the selectors, and updates the
   expected-output fixtures — using only a confined toolset (read/write file,
   savefixture, pytest), never arbitrary access.
4. **Verify** — the script runs the test suite and a re-crawl, then prints a diff
   for review. It never auto-commits.

## What it catches

| Failure mode | How it's detected |
|---|---|
| **Layout / markup changes** (selectors break) | Field-coverage monitor — a field that goes null trips its threshold |
| **Silent data drift** (green job, wrong values) | JSONSchema validation (malformed) + **semantic/cross-field rules**, a **canary product** pinned to known-good values, and a **distinct-value drift** check that catches "every record is identical" |
| **Schema drift** (fields renamed/moved/re-represented) | Coverage + validation on the fields we model; semantic/canary catch representation changes |
| **Pagination / navigation changes** (stops too early) | Item-count floor + run-to-run regression + a "0 items despite good responses → listing selector" heuristic |
| **Coverage drops** (partial catalogue) | Item count compared against the median of recent runs |

The standout: we proved the loop catches **silent drift that looks healthy**. When
a broken selector pulled the boilerplate "Product Description" heading into every
product's `name` — a valid, non-null, schema-passing value — field coverage stayed
green, but the canary, semantic, and drift monitors all fired, and the report
pinpointed `name` → the product page object. The fixing agent then restored the
correct selector and tests went green, end to end.

## Honest limits (today)

- **Unmodeled new fields are invisible** — we can't flag a field the site adds that
  we don't already extract.
- **Regression/drift need a baseline** — the run-to-run checks need ≥2 prior runs
  before they engage.
- **Fixing is human-gated by design** — the agent proposes and verifies; a person
  reviews the diff and commits.

## Why it's reusable

Detection thresholds, the canary, semantic rules, and the page-object→remediation
map are all configuration. The behaviour is captured as a spec
(`scrapy-openspec/specs/monitoring`), so the same pattern drops onto any spider in
the stack. 36 automated tests cover the monitoring and the report/remediation logic.

## Where it lives

| Piece | Path |
|---|---|
| Monitor suite (coverage, validation, regression, semantic, canary, drift) | `base/monitors.py` |
| Quality rules (semantic / canary / drift) | `base/quality.py` |
| Heal-report action + remediation map | `base/actions.py` |
| Item schema (JSONSchema validation) | `base/schemas/product.json` |
| Run-to-run history (regression baseline) | `reports/stats-history.jsonl` |
| Fixing agent (Anthropic API) | `scripts/heal_agent.py` |
| Interactive fixing workflow | `.claude/skills/heal/SKILL.md` |
| Behaviour spec | `scrapy-openspec/specs/monitoring/spec.md` |
