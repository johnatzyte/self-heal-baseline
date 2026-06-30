"""Tests for the monitoring layer.

No network and no crawl: validates the Product JSONSchema, the schema's accept/
reject behaviour via Spidermon's validator, and that WriteHealReport produces a
correctly-shaped report plus a stats-history entry from synthetic crawl stats.
"""

import json
from types import SimpleNamespace

import attrs
import jsonschema
import pytest
from scrapy.settings import Settings
from spidermon.contrib.validation.jsonschema.validator import JSONSchemaValidator

from base.actions import WriteHealReport
from base.items import Product
from base.schemas import PRODUCT_SCHEMA


def test_product_schema_is_valid_jsonschema():
    # Raises SchemaError if the schema itself is malformed.
    jsonschema.Draft7Validator.check_schema(PRODUCT_SCHEMA)


def test_valid_product_passes_validation():
    item = Product(
        url="https://books.toscrape.com/catalogue/x_1/index.html",
        name="A Book",
        price="51.77",
        currency="GBP",
        currency_raw="£",
        availability="InStock",
        sku="abc123",
        images=["https://books.toscrape.com/media/x.jpg"],
        breadcrumbs=["Home", "Books"],
    )
    ok, errors = JSONSchemaValidator(PRODUCT_SCHEMA).validate(attrs.asdict(item))
    assert ok, errors


@pytest.mark.parametrize(
    "overrides",
    [
        {"price": "£5"},                 # price must be a bare decimal string
        {"currency": "pounds"},          # currency must be a 3-letter code
        {"availability": "weird"},       # availability must be an enum value
        {"images": ["not-a-url"]},       # image entries must be URLs
    ],
)
def test_invalid_product_fails_validation(overrides):
    item = Product(url="https://books.toscrape.com/x", **overrides)
    ok, _ = JSONSchemaValidator(PRODUCT_SCHEMA).validate(attrs.asdict(item))
    assert not ok


def test_missing_url_fails_validation():
    ok, _ = JSONSchemaValidator(PRODUCT_SCHEMA).validate({"name": "no url"})
    assert not ok


class _FakeMonitorResult:
    def __init__(self, name, reason=None):
        self.monitor = name
        self.reason = reason


class _FakeResult:
    def __init__(self, passed, failed):
        self.monitors_passed_results = passed
        self.monitors_failed_results = failed


class _FakeData:
    def __init__(self, stats, crawler):
        self._stats = stats
        self._crawler = crawler
        self.meta = {}

    @property
    def stats(self):
        return self._stats

    def get(self, key, default=None):
        return {"crawler": self._crawler, "stats": self._stats}.get(key, default)


def test_write_heal_report_on_failure(tmp_path):
    settings = Settings()
    settings.setdict(
        {
            "SPIDERMON_REPORT_DIR": str(tmp_path),
            "SPIDERMON_FIELD_COVERAGE_RULES": {
                "Product/url": 1.0,
                "Product/price": 0.95,
            },
            "HEAL_PAGE_OBJECTS": {
                "Product": ["base.pages.books_toscrape_com.BooksToscrapeProductPage"],
                "ProductList": [
                    "base.pages.books_toscrape_com.BooksToscrapeProductListPage"
                ],
            },
            "SQLITE_DB_PATH": str(tmp_path / "nonexistent.db"),
        },
        priority="cmdline",
    )
    crawler = SimpleNamespace(
        settings=settings,
        spider=SimpleNamespace(name="books", urls=["https://books.toscrape.com/"]),
    )
    stats = {
        "item_scraped_count": 20,
        "finish_reason": "finished",
        "spidermon_field_coverage/Product/url": 1.0,
        "spidermon_field_coverage/Product/price": 0.10,  # broken selector
        "spidermon/validation/items": 20,
        "spidermon/validation/fields/errors": 3,
        "spidermon/validation/fields/errors/value_does_not_match_pattern/price": 3,
        "downloader/response_status_count/200": 21,
    }

    action = WriteHealReport()
    action.result = _FakeResult(
        passed=[_FakeMonitorResult("Item count/Minimum items")],
        failed=[_FakeMonitorResult("Field coverage", "Product/price below threshold")],
    )
    action.data = _FakeData(stats, crawler)
    action.run_action()

    reports = list(tmp_path.glob("heal-books-*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text())

    assert report["needs_heal"] is True
    assert report["spider"] == "books"
    assert report["field_coverage"]["Product/price"]["status"] == "below_threshold"
    assert report["field_coverage"]["Product/url"]["status"] == "ok"
    assert "price" in report["validation"]["by_field"]

    # Remediation points at the Product page object with a runnable savefixture cmd.
    product_targets = [
        r for r in report["remediation"]
        if r["page_object_class"].endswith("BooksToscrapeProductPage")
    ]
    assert product_targets, report["remediation"]
    target = product_targets[0]
    assert target["page_object_file"] == "base/pages/books_toscrape_com.py"
    assert target["savefixture_cmd"].startswith(
        "scrapy savefixture base.pages.books_toscrape_com.BooksToscrapeProductPage "
    )
    assert "books.toscrape.com" in (target["representative_url"] or "")

    # A stats-history line was appended for regression tracking.
    history = (tmp_path / "stats-history.jsonl").read_text().splitlines()
    assert len(history) == 1
    assert json.loads(history[0])["item_scraped_count"] == 20


def _good_row(**overrides):
    row = {
        "url": "https://books.toscrape.com/catalogue/x_1/index.html",
        "name": "Some Real Title",
        "price": "12.34",
        "regular_price": None,
        "currency": "GBP",
        "currency_raw": "£",
        "sku": "abc123",
        "brand": None,
        "description": "A real description that differs from the name.",
        "availability": "InStock",
        "breadcrumbs": ["Home", "Books", "Travel", "Some Real Title"],
        "images": ["https://books.toscrape.com/media/x.jpg"],
    }
    row.update(overrides)
    return row


def test_semantic_violations_clean_row():
    from base import quality
    assert quality.semantic_violations(_good_row()) == []


@pytest.mark.parametrize(
    "overrides,expected_rule",
    [
        ({"name": "Product Description"}, "boilerplate_name"),
        ({"name": "x"}, "name_too_short"),
        ({"currency_raw": None}, "currency_pair_mismatch"),
        ({"breadcrumbs": ["Books", "Travel"]}, "breadcrumbs_not_rooted"),
        ({"description": "Some Real Title"}, "description_equals_name"),
    ],
)
def test_semantic_violations_detected(overrides, expected_rule):
    from base import quality
    rules = [r for r, _ in quality.semantic_violations(_good_row(**overrides))]
    assert expected_rule in rules


def test_canary_match_and_mismatch():
    from base import quality
    good = {**_good_row(url=quality.CANARY["url"]), **quality.CANARY["expected"]}
    assert quality.canary_mismatches([good]) == {}

    drifted = dict(good, name="Product Description")
    mm = quality.canary_mismatches([drifted])
    assert "name" in mm and mm["name"][0] == "A Light in the Attic"

    assert quality.canary_mismatches([_good_row()]) is None  # canary not crawled


def test_drift_detects_distinct_collapse():
    from base import quality
    # 30 rows, all identical name -> distinct ratio collapses; sku stays unique.
    rows = [
        _good_row(url=f"https://books.toscrape.com/catalogue/b_{i}/index.html",
                  name="Product Description", sku=f"sku{i}")
        for i in range(30)
    ]
    findings = quality.drift_findings(rows)
    assert "name" in findings and findings["name"] < 0.5
    assert "sku" not in findings  # sku is still fully distinct

    # Healthy: distinct names -> no drift.
    healthy = [
        _good_row(url=f"https://books.toscrape.com/catalogue/b_{i}/index.html",
                  name=f"Title {i}", sku=f"sku{i}")
        for i in range(30)
    ]
    assert quality.drift_findings(healthy) == {}


def test_write_heal_report_flags_listing_breakage(tmp_path):
    settings = Settings()
    settings.setdict(
        {
            "SPIDERMON_REPORT_DIR": str(tmp_path),
            "SPIDERMON_FIELD_COVERAGE_RULES": {},
            "HEAL_PAGE_OBJECTS": {
                "ProductList": [
                    "base.pages.books_toscrape_com.BooksToscrapeProductListPage"
                ],
            },
            "SQLITE_DB_PATH": str(tmp_path / "nonexistent.db"),
        },
        priority="cmdline",
    )
    crawler = SimpleNamespace(
        settings=settings,
        spider=SimpleNamespace(name="books", urls=["https://books.toscrape.com/"]),
    )
    # Zero items despite successful responses -> listing selectors suspected.
    stats = {
        "item_scraped_count": 0,
        "finish_reason": "finished",
        "downloader/response_status_count/200": 5,
    }

    action = WriteHealReport()
    action.result = _FakeResult(
        passed=[],
        failed=[_FakeMonitorResult("Item count", "0 items")],
    )
    action.data = _FakeData(stats, crawler)
    action.run_action()

    report = json.loads(next(tmp_path.glob("heal-books-*.json")).read_text())
    listing = [
        r for r in report["remediation"]
        if r["page_object_class"].endswith("BooksToscrapeProductListPage")
    ]
    assert listing, report["remediation"]
    assert "listing selectors" in listing[0]["reason"]
