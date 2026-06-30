"""Data-quality checks that go beyond field coverage and JSONSchema validation.

Three layers, each catching a failure mode that coverage + schema miss:

* **Semantic / cross-field invariants** — well-formed but wrong values
  (e.g. ``name`` is the boilerplate "Product Description", or ``currency`` is set
  without ``currency_raw``).
* **Canary** — one stable product pinned to known-good values; any change means
  the site changed or extraction drifted.
* **Distribution drift** — a field expected to be near-unique across products
  whose distinct values collapse (the classic "every name is identical" bug).

All three operate on the persisted ``Product`` rows in the SQLite output. Reading
the committed rows at spider close is reliable and avoids depending on
item-pipeline signal ordering.
"""

import json
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Names that indicate a selector grabbed the wrong element rather than the title.
BOILERPLATE_NAMES = {
    "",
    "product description",
    "products",
    "books to scrape",
    "home",
}

# A stable product pinned to known-good values. If these stop matching, either
# the site changed or our extraction drifted — both warrant a look.
CANARY = {
    "url": "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html",
    "expected": {
        "name": "A Light in the Attic",
        "price": "51.77",
        "currency": "GBP",
        "currency_raw": "£",
        "availability": "InStock",
        "sku": "a897fe39b1053632",
    },
}

# Fields expected to be near-unique across products -> {field: min acceptable
# distinct-ratio}. A collapse below the ratio (with enough rows) signals drift.
# Deliberately excludes legitimately low-cardinality fields (currency,
# availability) so they don't false-positive.
HIGH_CARDINALITY_FIELDS = {"name": 0.5, "sku": 0.5}
MIN_ROWS_FOR_DRIFT = 20

# Product columns that hold JSON-serialised lists.
_LIST_FIELDS = ("images", "breadcrumbs")


def load_product_rows(db_path: str) -> List[dict]:
    """Return persisted Product rows as dicts (list fields deserialised)."""
    if not Path(db_path).exists():
        return []
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM products")]
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    for row in rows:
        for field in _LIST_FIELDS:
            value = row.get(field)
            if value:
                try:
                    row[field] = json.loads(value)
                except (TypeError, json.JSONDecodeError):
                    pass
    return rows


def semantic_violations(row: dict) -> List[Tuple[str, str]]:
    """Return ``(rule, field)`` violations for one product row."""
    violations = []
    name = (row.get("name") or "").strip()
    if name.lower() in BOILERPLATE_NAMES:
        violations.append(("boilerplate_name", "name"))
    elif len(name) < 2:
        violations.append(("name_too_short", "name"))

    # currency and currency_raw are complementary — present together or not at all.
    if bool(row.get("currency")) != bool(row.get("currency_raw")):
        violations.append(("currency_pair_mismatch", "currency"))

    # The breadcrumb trail should be rooted at "Home".
    crumbs = row.get("breadcrumbs")
    if isinstance(crumbs, list) and crumbs and crumbs[0] != "Home":
        violations.append(("breadcrumbs_not_rooted", "breadcrumbs"))

    # description should not be a copy of the name (selector grabbed the wrong block).
    description = (row.get("description") or "").strip()
    if description and description == name:
        violations.append(("description_equals_name", "description"))

    return violations


def canary_mismatches(rows: List[dict]) -> Optional[Dict[str, Tuple]]:
    """Return ``{field: (expected, actual)}`` for the canary, or None if not crawled."""
    canary = next((r for r in rows if r.get("url") == CANARY["url"]), None)
    if canary is None:
        return None
    mismatches = {}
    for field, expected in CANARY["expected"].items():
        actual = canary.get(field)
        if actual != expected:
            mismatches[field] = (expected, actual)
    return mismatches


def _distinct_ratio(rows: List[dict], field: str) -> Tuple[float, int]:
    values = [r.get(field) for r in rows if r.get(field) is not None]
    if not values:
        return 0.0, 0
    hashable = [tuple(v) if isinstance(v, list) else v for v in values]
    return len(set(hashable)) / len(hashable), len(hashable)


def drift_findings(rows: List[dict]) -> Dict[str, float]:
    """Return ``{field: distinct_ratio}`` for high-cardinality fields that collapsed."""
    findings = {}
    if len(rows) < MIN_ROWS_FOR_DRIFT:
        return findings
    for field, min_ratio in HIGH_CARDINALITY_FIELDS.items():
        ratio, n = _distinct_ratio(rows, field)
        if n >= MIN_ROWS_FOR_DRIFT and ratio < min_ratio:
            findings[field] = round(ratio, 4)
    return findings
