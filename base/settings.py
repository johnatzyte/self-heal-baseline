# Scrapy settings for base project
#
# For simplicity, this file contains only settings considered important or
# commonly used. You can find more settings consulting the documentation:
#
#     https://docs.scrapy.org/en/latest/topics/settings.html
#     https://docs.scrapy.org/en/latest/topics/downloader-middleware.html
#     https://docs.scrapy.org/en/latest/topics/spider-middleware.html

BOT_NAME = "base"

SPIDER_MODULES = ["base.spiders"]
NEWSPIDER_MODULE = "base.spiders"

# scrapy_poet.Addon MUST come before scrapy_zyte_api.Addon so that zyte-api can
# detect and wrap the poet request fingerprinter.
ADDONS = {
    "scrapy_poet.Addon": 300,
    "scrapy_zyte_api.Addon": 500,
}

# Register page object modules so scrapy-poet discovers them at startup.
SCRAPY_POET_DISCOVER = ["base.pages"]

# Save `scrapy savefixture` output under tests/ (the project keeps all fixtures
# there; everything else lives inside the base/ package).
SCRAPY_POET_TESTS_DIR = "tests/fixtures"

# Obey robots.txt rules
ROBOTSTXT_OBEY = True

# Concurrency and throttling settings.
# CONCURRENT_REQUESTS = 32 * <number of domains> so throughput scales linearly
# as new domains are added. Currently 1 domain (books.toscrape.com).
CONCURRENT_REQUESTS_PER_DOMAIN = 32
CONCURRENT_REQUESTS = 32 * 1
DOWNLOAD_DELAY = 0  # AutoThrottle manages pacing; a static delay is not needed.

# AutoThrottle
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 0.25
AUTOTHROTTLE_MAX_DELAY = 30
AUTOTHROTTLE_TARGET_CONCURRENCY = 32.0

# Configure item pipelines. Spidermon's validation pipeline runs first (100) so
# validation stats are recorded before items are persisted by SQLitePipeline (300).
ITEM_PIPELINES = {
    "spidermon.contrib.scrapy.pipelines.ItemValidationPipeline": 100,
    "base.pipelines.SQLitePipeline": 300,
}

# SQLite output database path (read by SQLitePipeline via from_crawler).
SQLITE_DB_PATH = "output.db"

# Set settings whose default value is deprecated to a future-proof value
FEED_EXPORT_ENCODING = "utf-8"


# --- Monitoring (Spidermon) ------------------------------------------------
# Detects broken selectors, missing/invalid data, and item-count regressions,
# then writes a structured heal report (base/actions.py) for the /heal agent.

from base.items import Product  # noqa: E402  (class key required by Spidermon)
from base.schemas import PRODUCT_SCHEMA  # noqa: E402

EXTENSIONS = {
    "spidermon.contrib.scrapy.extensions.Spidermon": 100,
}

SPIDERMON_ENABLED = True
SPIDERMON_SPIDER_CLOSE_MONITORS = ("base.monitors.SpiderCloseMonitorSuite",)

# JSONSchema item validation — stats only. ADD_ERRORS_TO_ITEMS must stay False:
# Product is a slotted @attrs.define class and cannot accept a `_validation` attr.
SPIDERMON_VALIDATION_SCHEMAS = {Product: PRODUCT_SCHEMA}
SPIDERMON_VALIDATION_ADD_ERRORS_TO_ITEMS = False
SPIDERMON_VALIDATION_DROP_ITEMS_WITH_ERRORS = False
SPIDERMON_MAX_ITEM_VALIDATION_ERRORS = 0

# Field coverage — the primary broken-selector signal. One rule per Product field
# we expect to be populated. brand/regular_price are not present on this site, so
# they have no rule (their absence must not fail the crawl).
#
# SKIP_NONE is essential here: items are attrs classes where every field key
# always exists, so without this a None value would still count as "covered" and
# a broken selector (returning None) would go undetected. With it, coverage
# reflects the share of items where the field was actually populated.
SPIDERMON_ADD_FIELD_COVERAGE = True
SPIDERMON_FIELD_COVERAGE_SKIP_NONE = True
SPIDERMON_FIELD_COVERAGE_RULES = {
    "Product/url": 1.0,
    "Product/name": 0.99,
    "Product/price": 0.95,
    "Product/currency": 0.95,
    "Product/currency_raw": 0.95,
    "Product/availability": 0.95,
    "Product/sku": 0.95,
    "Product/images": 0.95,
    "Product/breadcrumbs": 0.95,
    "Product/description": 0.90,
}

# Site-health thresholds. Each stat monitor requires its threshold setting to be
# present, or Spidermon raises NotConfigured. (These monitors do not fail when
# their stat is simply absent on a clean run.)
SPIDERMON_MIN_ITEMS = 1  # floor; override per bounded run with -s SPIDERMON_MIN_ITEMS=N
SPIDERMON_UNWANTED_HTTP_CODES_MAX_COUNT = 5
SPIDERMON_EXPECTED_FINISH_REASONS = ("finished",)
SPIDERMON_MAX_DOWNLOADER_EXCEPTIONS = 10
SPIDERMON_MAX_RETRIES = 10  # alert if many requests exhaust retries (data loss)
SPIDERMON_MAX_ERRORS = 0
SPIDERMON_MAX_CRITICALS = 0

# Custom-monitor thresholds (see base/monitors.py).
ZYTE_API_MAX_ERROR_RATIO = 0.2
SPIDERMON_ITEM_DROP_THRESHOLD = 0.3  # fail if items drop >30% vs recent median
SPIDERMON_ITEM_HISTORY_WINDOW = 5

# Where heal reports and the local stats history are written.
SPIDERMON_REPORT_DIR = "reports"

# Maps item type -> page object class paths that produce/control it. Used by the
# heal report to point the fixing agent at the exact page object and fixture.
HEAL_PAGE_OBJECTS = {
    "Product": ["base.pages.books_toscrape_com.BooksToscrapeProductPage"],
    "ProductList": ["base.pages.books_toscrape_com.BooksToscrapeProductListPage"],
}
