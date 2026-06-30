"""Local run-to-run stats history.

Because the project runs locally (not on Scrapy Cloud, where Spidermon's
``ZyteJobsComparisonMonitor`` would be used), item-count regression is tracked
by appending a small record of each crawl to ``<report_dir>/stats-history.jsonl``
and comparing the current run against the median of recent runs.
"""

import json
from pathlib import Path
from statistics import median
from typing import List, Optional

HISTORY_FILENAME = "stats-history.jsonl"


def history_path(report_dir: str) -> Path:
    return Path(report_dir) / HISTORY_FILENAME


def append_run(report_dir: str, record: dict) -> None:
    """Append one crawl's summary record as a JSON line."""
    path = history_path(report_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def load_history(report_dir: str, limit: Optional[int] = None) -> List[dict]:
    """Return past run records (oldest first), optionally limited to the last N."""
    path = history_path(report_dir)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if limit is not None:
        records = records[-limit:]
    return records


def median_item_count(records: List[dict]) -> Optional[float]:
    """Median ``item_scraped_count`` across the given records, or None if empty."""
    counts = [
        r["item_scraped_count"]
        for r in records
        if isinstance(r.get("item_scraped_count"), (int, float))
    ]
    if not counts:
        return None
    return float(median(counts))
