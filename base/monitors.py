"""Spidermon monitor suite for the project.

Runs at spider close. Combines Spidermon's built-in monitors (item count, schema
validation, field coverage, finish reason, HTTP errors, downloader exceptions,
retries, log errors) with two custom monitors tailored to this stack:

* ``ZyteApiErrorRatioMonitor`` — Zyte API transport health.
* ``ItemCountRegressionMonitor`` — local run-to-run item-count drop detection
  (replaces Scrapy Cloud's ``ZyteJobsComparisonMonitor`` for local runs).

On finish, ``WriteHealReport`` writes the structured diagnostic consumed by the
``/heal`` agent.
"""

from spidermon import MonitorSuite, monitors
from spidermon.contrib.scrapy.monitors import (
    CriticalCountMonitor,
    DownloaderExceptionMonitor,
    ErrorCountMonitor,
    FieldCoverageMonitor,
    FinishReasonMonitor,
    ItemCountMonitor,
    ItemValidationMonitor,
    RetryCountMonitor,
    UnwantedHTTPCodesMonitor,
)
from spidermon.contrib.scrapy.monitors.base import BaseScrapyMonitor

from base import quality, stats_history
from base.actions import WriteHealReport

DEFAULT_ZYTE_API_MAX_ERROR_RATIO = 0.2
DEFAULT_ITEM_DROP_THRESHOLD = 0.3
DEFAULT_ITEM_HISTORY_WINDOW = 5


@monitors.name("Zyte API error ratio")
class ZyteApiErrorRatioMonitor(BaseScrapyMonitor):
    """Fail if the Zyte API error ratio exceeds the configured maximum."""

    @monitors.name("Zyte API error ratio is acceptable")
    def test_zyte_api_error_ratio(self):
        ratio = self.stats.get("scrapy-zyte-api/error_ratio")
        if ratio is None:
            self.skipTest("No scrapy-zyte-api stats present.")
        threshold = self.crawler.settings.getfloat(
            "ZYTE_API_MAX_ERROR_RATIO", DEFAULT_ZYTE_API_MAX_ERROR_RATIO
        )
        self.assertLessEqual(
            ratio,
            threshold,
            msg=f"Zyte API error ratio {ratio:.3f} exceeds max {threshold}",
        )


@monitors.name("Item count regression")
class ItemCountRegressionMonitor(BaseScrapyMonitor):
    """Fail if item count dropped sharply versus recent local runs.

    Compares this run's ``item_scraped_count`` against the median of the last
    ``SPIDERMON_ITEM_HISTORY_WINDOW`` recorded runs. History is written by
    ``WriteHealReport`` after monitors run, so this only ever sees prior runs.
    """

    @monitors.name("Item count has not regressed")
    def test_item_count_regression(self):
        settings = self.crawler.settings
        report_dir = settings.get("SPIDERMON_REPORT_DIR", "reports")
        window = settings.getint(
            "SPIDERMON_ITEM_HISTORY_WINDOW", DEFAULT_ITEM_HISTORY_WINDOW
        )
        drop_threshold = settings.getfloat(
            "SPIDERMON_ITEM_DROP_THRESHOLD", DEFAULT_ITEM_DROP_THRESHOLD
        )

        history = stats_history.load_history(report_dir, limit=window)
        if len(history) < 2:
            self.skipTest("Not enough history for regression comparison.")

        baseline = stats_history.median_item_count(history)
        if not baseline:
            self.skipTest("No usable item counts in history.")

        current = self.stats.get("item_scraped_count", 0)
        floor = baseline * (1 - drop_threshold)
        self.assertGreaterEqual(
            current,
            floor,
            msg=(
                f"Item count {current} dropped below {1 - drop_threshold:.0%} of "
                f"the recent median ({baseline:.0f}); expected >= {floor:.0f}"
            ),
        )


def _db_path(monitor):
    return monitor.crawler.settings.get("SQLITE_DB_PATH", "output.db")


@monitors.name("Semantic validation")
class SemanticValidationMonitor(BaseScrapyMonitor):
    """Cross-field / boilerplate checks that catch well-formed but wrong values."""

    @monitors.name("No semantic violations")
    def test_semantic(self):
        rows = quality.load_product_rows(_db_path(self))
        if not rows:
            self.skipTest("No product rows to check.")

        total = 0
        by_field = {}
        by_rule = {}
        for row in rows:
            for rule, field in quality.semantic_violations(row):
                total += 1
                by_field[field] = by_field.get(field, 0) + 1
                by_rule[rule] = by_rule.get(rule, 0) + 1

        for field, count in by_field.items():
            self.crawler.stats.set_value(f"quality/semantic/fields/{field}", count)
        for rule, count in by_rule.items():
            self.crawler.stats.set_value(f"quality/semantic/rules/{rule}", count)
        self.crawler.stats.set_value("quality/semantic/errors", total)

        self.assertEqual(
            total, 0, msg=f"{total} semantic violations across {len(rows)} rows: {by_rule}"
        )


@monitors.name("Canary product")
class CanaryMonitor(BaseScrapyMonitor):
    """Pin a known product to known-good values; fail on any drift."""

    @monitors.name("Canary matches known-good values")
    def test_canary(self):
        rows = quality.load_product_rows(_db_path(self))
        mismatches = quality.canary_mismatches(rows)
        if mismatches is None:
            self.skipTest("Canary product was not crawled this run.")
        for field in mismatches:
            self.crawler.stats.set_value(f"quality/canary/mismatch/{field}", 1)
        self.crawler.stats.set_value("quality/canary/mismatches", len(mismatches))
        self.assertEqual(
            len(mismatches),
            0,
            msg="Canary mismatches: "
            + "; ".join(
                f"{f}: expected {exp!r}, got {act!r}"
                for f, (exp, act) in mismatches.items()
            ),
        )


@monitors.name("Data drift")
class DataDriftMonitor(BaseScrapyMonitor):
    """Fail if a near-unique field's distinct values collapse (silent drift)."""

    @monitors.name("High-cardinality fields have not collapsed")
    def test_distribution(self):
        rows = quality.load_product_rows(_db_path(self))
        if len(rows) < quality.MIN_ROWS_FOR_DRIFT:
            self.skipTest(
                f"Only {len(rows)} rows; need >= {quality.MIN_ROWS_FOR_DRIFT} for drift check."
            )
        findings = quality.drift_findings(rows)
        for field, ratio in findings.items():
            self.crawler.stats.set_value(f"quality/drift/{field}", ratio)
        self.assertEqual(
            len(findings),
            0,
            msg="Distinct-value collapse (likely identical/boilerplate values): "
            + ", ".join(f"{f} ratio={r}" for f, r in findings.items()),
        )


class SpiderCloseMonitorSuite(MonitorSuite):
    """Monitors evaluated when the spider closes."""

    monitors = [
        ItemCountMonitor,
        ItemValidationMonitor,
        FieldCoverageMonitor,
        FinishReasonMonitor,
        UnwantedHTTPCodesMonitor,
        DownloaderExceptionMonitor,
        RetryCountMonitor,
        ErrorCountMonitor,
        CriticalCountMonitor,
        ZyteApiErrorRatioMonitor,
        ItemCountRegressionMonitor,
        SemanticValidationMonitor,
        CanaryMonitor,
        DataDriftMonitor,
    ]

    # Always write the heal/health report, whether monitors passed or failed.
    # Spidermon requires the action class/instance here (not a dotted string).
    monitors_finished_actions = [WriteHealReport]
