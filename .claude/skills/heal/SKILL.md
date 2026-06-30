---
name: heal
description: Repair broken Scrapy selectors / missing data for the books project by reading the latest Spidermon heal report and fixing the affected page objects. Use when a crawl's monitoring flags needs_heal, when field coverage drops, validation errors appear, or items regress. Triggers include "heal the spider", "fix the broken selectors", "the crawl is missing data".
---

## What I do

I close the self-healing loop. Spidermon monitors a crawl and `base/actions.py`
writes a structured diagnosis to `reports/heal-<spider>-<timestamp>.json`. I read
that report and repair the page objects it points at, then prove the fix with
tests and a re-crawl — without ever fetching pages outside the Scrapy project.

I do **not** auto-commit. I end by showing a diff for human review.

## Two ways to run

**1. Standalone script (recommended for automation):** `scripts/heal_agent.py` does
the whole loop programmatically via the Anthropic API — it reads the latest report,
lets Claude fix the selectors using a confined tool surface (`read_file`,
`write_file`, `savefixture`, `run_pytest`), then verifies with pytest and prints a
diff. No interactive agent needed.

```bash
python scripts/heal_agent.py                 # heal the latest report
python scripts/heal_agent.py --report PATH    # a specific report
python scripts/heal_agent.py --dry-run        # show the prompt; no API call, no edits
```

Requires `ANTHROPIC_API_KEY` (or an `ant auth login` profile) and `ZYTE_API_KEY`.

**2. Interactive (this skill):** when invoked as `/heal`, I run the same workflow
myself, using subagents for selector development. Use this when you want to watch
and steer the repair. The steps below describe that path.

## Hard rules (inherited from the project's openspec)

- **Never** fetch page HTML with `mcp__zyte__*`, `requests`, `httpx`, a browser, or
  any tool outside the Scrapy project. The **only** way to get fresh HTML is
  `scrapy savefixture` (see `scrapy-openspec/specs/fixture-testing/spec.md`).
- Page objects use `@field` (never `@property`), subclass `WebPage` + `Returns[Item]`
  (never `to_item()`), and `url` returns `str(self.response.url)`.
- Only switch a page object to `BrowserPage` if the data is confirmed absent from
  the raw HTTP HTML (see `scrapy-openspec/specs/project-settings/spec.md`).
- `output.json` must match selector output **exactly** (no truncation).

## Workflow

1. **Read the report.** Use the path given as an argument, else the newest
   `reports/heal-*.json`. If `needs_heal` is `false`, report that the crawl is
   healthy and stop. Otherwise note `monitors` (what failed), `field_coverage`
   (which fields are `below_threshold`), `validation.by_field` (type/format
   errors), `sample_offending_urls`, and `remediation` (the page objects, files,
   fixtures, and `savefixture_cmd` to use).

2. **Refresh fixtures.** For each entry in `remediation`, run its `savefixture_cmd`
   (it already contains the correct fully-qualified page object class and a
   representative URL). If `representative_url` is null, pick a concrete URL of the
   right page type from `sample_offending_urls` or `spider.urls`. Then clean each
   fixture: `python scripts/clean_fixture.py <fixture_dir>/test-1/inputs`.

3. **Diagnose against the fresh HTML.** Read `HttpResponse-body-clean.html`. Decide
   whether the site's structure changed (selectors need updating), the data is now
   JS-rendered (switch that page object to `BrowserPage`), or the field genuinely
   no longer exists on the page (then relax the coverage rule / schema in
   `base/settings.py` / `base/schemas/product.json` instead of forcing a selector).

4. **Fix selectors (subagents, one per page object, in parallel).** For each
   affected page object, spawn a subagent that: reads the fresh clean HTML, updates
   the field selectors in the page object's class, rewrites that fixture's
   `output.json` to exactly match the new selector output, and confirms its own
   fixture tests pass. Mirror the protocol the project was originally built with.
   (If two page objects share one file — as the books domain does — apply the
   merged edits sequentially to avoid a write race; develop in parallel.)

5. **Validate.** Run `pytest tests/`. All page-object and monitoring tests must
   pass. Iterate on selectors until green.

6. **Confirm recovery with a bounded crawl.**
   `scrapy crawl <spider> -s SQLITE_DB_PATH=heal-check.db -s CLOSESPIDER_ITEMCOUNT=40`
   then read the new `reports/heal-*.json` and confirm `needs_heal` is `false` and
   the previously-failing fields are now above threshold. Remove `heal-check.db`.

7. **Hand off.** Show `git diff` of the changed page objects / settings / schema and
   a short summary: what broke, what changed, and the before/after coverage. Do not
   commit unless explicitly asked.

## Notes

- The `remediation` list may include the **ProductList** page object when the report
  saw 0 items despite successful responses — that means the listing selectors
  (`product_urls` / `next_page_url`) broke, not the detail-page selectors.
- If the failure is a transport/site issue (high `scrapy-zyte-api/error_ratio`,
  many 4xx/5xx, `closespider`/blocking finish reasons) rather than a selector
  problem, say so and stop — that is an operational issue, not a selector fix.
