"""Spidermon actions.

``WriteHealReport`` runs after every monitor suite and writes a structured,
machine-readable diagnostic to ``<report_dir>/heal-<spider>-<timestamp>.json``.
The report is the contract between monitoring and the ``/heal`` agent: it says
what failed, which fields lost coverage or failed validation, sample offending
URLs, and — crucially — the exact page object / fixture / ``savefixture`` command
needed to fix each problem.
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from spidermon.core.actions import Action

from base import quality, stats_history

logger = logging.getLogger(__name__)

# Product columns that may be queried for sample offending (NULL) rows.
_PRODUCT_COLUMNS = {
    "name", "price", "regular_price", "currency", "currency_raw", "sku",
    "brand", "description", "availability", "breadcrumbs", "images",
}
# If item count is at/below this and responses succeeded, suspect listing selectors.
_LISTING_BREAKAGE_ITEM_FLOOR = 0

# `scrapy savefixture` boots the crawler with an internal spider named "injectable".
# Those runs are not real crawls, so they must not write heal reports or pollute the
# item-count regression history.
_IGNORED_SPIDERS = {"injectable"}


def _class_path_to_file(class_path: str) -> str:
    """`base.pages.books_toscrape_com.BooksToscrapeProductPage` -> the .py path."""
    module = class_path.rsplit(".", 1)[0]
    return module.replace(".", "/") + ".py"


def _fixture_dir(class_path: str) -> str:
    return f"tests/fixtures/{class_path}"


def _representative_url(class_path: str):
    """Read a saved fixture's captured URL, for re-running `scrapy savefixture`."""
    base = Path(_fixture_dir(class_path))
    if not base.exists():
        return None
    for test_dir in sorted(base.glob("test-*")):
        info = test_dir / "inputs" / "HttpResponse-info.json"
        if info.exists():
            try:
                return json.load(info.open(encoding="utf-8")).get("url")
            except (json.JSONDecodeError, OSError):
                continue
    return None


class WriteHealReport(Action):
    """Write a heal/health report after a monitor suite finishes."""

    def run_action(self):
        crawler = self.data.get("crawler")
        stats = dict(self.data.stats) if self.data.stats else {}
        settings = crawler.settings
        spider = getattr(crawler, "spider", None)

        report_dir = settings.get("SPIDERMON_REPORT_DIR", "reports")
        spider_name = getattr(spider, "name", "spider")

        # Skip internal/non-crawl spiders (e.g. scrapy savefixture's "injectable").
        if spider_name in _IGNORED_SPIDERS:
            return

        now = datetime.now(timezone.utc)
        timestamp = now.strftime("%Y%m%dT%H%M%SZ")

        monitors = self._collect_monitor_results()
        coverage = self._collect_field_coverage(settings, stats)
        validation = self._collect_validation(stats)
        quality_findings = self._collect_quality(settings)
        item_count = int(stats.get("item_scraped_count", 0) or 0)

        affected = self._affected_page_objects(
            settings, coverage, validation, quality_findings, stats, item_count
        )
        remediation = [self._remediation_entry(cp, reason) for cp, reason in affected]
        sample_urls = self._sample_offending_urls(settings, coverage, validation)

        needs_heal = self.monitors_failed

        report = {
            "needs_heal": needs_heal,
            "spider": spider_name,
            "urls": list(getattr(spider, "urls", []) or []),
            "timestamp": now.isoformat(),
            "finish_reason": stats.get("finish_reason"),
            "item_scraped_count": item_count,
            "stats_summary": self._stats_summary(stats),
            "monitors": monitors,
            "field_coverage": coverage,
            "validation": validation,
            "quality": quality_findings,
            "sample_offending_urls": sample_urls,
            "remediation": remediation,
        }

        Path(report_dir).mkdir(parents=True, exist_ok=True)
        report_path = Path(report_dir) / f"heal-{spider_name}-{timestamp}.json"
        report_path.write_text(json.dumps(report, indent=2, sort_keys=True), "utf-8")

        # Record this run for local item-count regression detection.
        try:
            stats_history.append_run(
                report_dir,
                {
                    "timestamp": now.isoformat(),
                    "spider": spider_name,
                    "item_scraped_count": item_count,
                    "finish_reason": stats.get("finish_reason"),
                    "needs_heal": needs_heal,
                    "field_coverage": {k: v["coverage"] for k, v in coverage.items()},
                },
            )
        except OSError as exc:  # pragma: no cover - defensive
            logger.warning("Could not append stats history: %s", exc)

        level = logging.WARNING if needs_heal else logging.INFO
        logger.log(
            level,
            "Heal report written to %s (needs_heal=%s, items=%s)",
            report_path, needs_heal, item_count,
        )

    # --- collectors -------------------------------------------------------

    def _collect_monitor_results(self):
        results = []
        for status, items in (
            ("passed", self.result.monitors_passed_results),
            ("failed", self.result.monitors_failed_results),
        ):
            for r in items:
                results.append(
                    {
                        "monitor": str(getattr(r, "monitor", r)),
                        "status": status,
                        "reason": getattr(r, "reason", None),
                    }
                )
        return results

    def _collect_field_coverage(self, settings, stats):
        rules = settings.getdict("SPIDERMON_FIELD_COVERAGE_RULES")
        coverage = {}
        for field, expected in rules.items():
            actual = stats.get(f"spidermon_field_coverage/{field}", 0) or 0
            coverage[field] = {
                "coverage": round(float(actual), 4),
                "threshold": expected,
                "status": "ok" if actual >= expected else "below_threshold",
            }
        return coverage

    def _collect_validation(self, stats):
        prefix = "spidermon/validation/fields/errors/"
        per_field = {}
        for key, value in stats.items():
            if not key.startswith(prefix):
                continue
            remainder = key[len(prefix):]
            # keys look like "<error>" or "<error>/<field>"; the field is last.
            if "/" not in remainder:
                continue
            error, field = remainder.split("/", 1)
            per_field.setdefault(field, {})[error] = value
        return {
            "total_errors": stats.get("spidermon/validation/fields/errors", 0),
            "items_validated": stats.get("spidermon/validation/items", 0),
            "by_field": per_field,
        }

    def _collect_quality(self, settings):
        """Recompute semantic / canary / drift findings from the persisted rows.

        Computed here (not read from monitor-written stats) because the stats a
        monitor writes mid-suite are not reliably visible in this action's stats
        snapshot. Reading the SQLite output is deterministic and matches what the
        quality monitors saw.
        """
        db_path = settings.get("SQLITE_DB_PATH", "output.db")
        rows = quality.load_product_rows(db_path)

        semantic_fields = {}
        semantic_rules = {}
        for row in rows:
            for rule, field in quality.semantic_violations(row):
                semantic_fields[field] = semantic_fields.get(field, 0) + 1
                semantic_rules[rule] = semantic_rules.get(rule, 0) + 1

        canary = quality.canary_mismatches(rows)  # None if not crawled
        canary_detail = (
            {f: {"expected": exp, "actual": act} for f, (exp, act) in canary.items()}
            if canary
            else {}
        )

        return {
            "rows_checked": len(rows),
            "semantic_errors": sum(semantic_rules.values()),
            "semantic_rules": semantic_rules,
            "semantic_fields": semantic_fields,
            "canary_checked": canary is not None,
            "canary_mismatches": list(canary_detail),
            "canary_detail": canary_detail,
            "drift_fields": quality.drift_findings(rows),
        }

    def _stats_summary(self, stats):
        keys = [
            "finish_reason", "elapsed_time_seconds", "item_scraped_count",
            "response_received_count", "downloader/request_count",
            "log_count/ERROR", "log_count/WARNING", "retry/max_reached",
            "downloader/exception_count",
            "scrapy-zyte-api/error_ratio", "scrapy-zyte-api/errors",
        ]
        summary = {k: stats[k] for k in keys if k in stats}
        # HTTP status code breakdown.
        summary["status_codes"] = {
            k.rsplit("/", 1)[-1]: v
            for k, v in stats.items()
            if k.startswith("downloader/response_status_count/")
        }
        return summary

    # --- remediation ------------------------------------------------------

    def _affected_page_objects(self, settings, coverage, validation, quality, stats, item_count):
        """Return [(class_path, reason), ...] for page objects needing a fix."""
        heal_map = settings.getdict("HEAL_PAGE_OBJECTS")
        affected = {}  # class_path -> reason

        def add(item_type, reason):
            for cp in heal_map.get(item_type, []):
                affected.setdefault(cp, reason)

        # Fields below coverage threshold, with validation errors, or flagged by
        # the quality monitors (semantic / canary / drift).
        bad_fields = {
            f for f, c in coverage.items() if c["status"] != "ok"
        }
        bad_fields |= {f"Product/{f}" for f in validation["by_field"]}
        bad_fields |= {f"Product/{f}" for f in quality["semantic_fields"]}
        bad_fields |= {f"Product/{f}" for f in quality["canary_mismatches"]}
        bad_fields |= {f"Product/{f}" for f in quality["drift_fields"]}
        for rule_key in bad_fields:
            item_type = rule_key.split("/", 1)[0]
            add(item_type, f"field issues: {rule_key}")

        # Listing heuristic: (near-)zero items but responses came back OK.
        ok_responses = stats.get("downloader/response_status_count/200", 0)
        if item_count <= _LISTING_BREAKAGE_ITEM_FLOOR and ok_responses:
            add(
                "ProductList",
                f"0 items scraped despite {ok_responses} successful responses "
                "— listing selectors (product_urls/next_page_url) likely broken",
            )
        return sorted(affected.items())

    def _remediation_entry(self, class_path, reason):
        url = _representative_url(class_path)
        cmd = (
            f"scrapy savefixture {class_path} {url}" if url
            else f"scrapy savefixture {class_path} <url>"
        )
        return {
            "page_object_class": class_path,
            "page_object_file": _class_path_to_file(class_path),
            "fixture_dir": _fixture_dir(class_path),
            "representative_url": url,
            "savefixture_cmd": cmd,
            "reason": reason,
        }

    def _sample_offending_urls(self, settings, coverage, validation, limit=5):
        """Query the SQLite DB for example product URLs missing a failing field."""
        bad_columns = {
            f.split("/", 1)[1]
            for f, c in coverage.items()
            if c["status"] != "ok" and f.startswith("Product/")
        }
        bad_columns |= set(validation["by_field"])
        bad_columns &= _PRODUCT_COLUMNS
        if not bad_columns:
            return {}

        db_path = settings.get("SQLITE_DB_PATH", "output.db")
        if not Path(db_path).exists():
            return {}

        samples = {}
        try:
            conn = sqlite3.connect(db_path)
            for column in sorted(bad_columns):
                rows = conn.execute(
                    f"SELECT url FROM products WHERE {column} IS NULL LIMIT ?",
                    (limit,),
                ).fetchall()
                if rows:
                    samples[column] = [r[0] for r in rows]
            conn.close()
        except sqlite3.Error as exc:  # pragma: no cover - defensive
            logger.warning("Could not query sample offending URLs: %s", exc)
        return samples
