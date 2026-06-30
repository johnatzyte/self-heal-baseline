"""Item pipelines."""

import json
import sqlite3

import attrs

from base.items import Product


class SQLitePipeline:
    """Persist ``Product`` items to a SQLite database.

    Only ``Product`` items are stored; every other item type is passed through
    unchanged. The database path is read from the ``SQLITE_DB_PATH`` setting,
    defaulting to ``output.db``.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.conn = None

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.get("SQLITE_DB_PATH", "output.db"))

    def open_spider(self):
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT UNIQUE,
                name TEXT,
                price TEXT,
                regular_price TEXT,
                currency TEXT,
                currency_raw TEXT,
                sku TEXT,
                brand TEXT,
                description TEXT,
                availability TEXT,
                breadcrumbs TEXT,
                images TEXT
            )
            """
        )
        self.conn.commit()

    def close_spider(self):
        if self.conn is not None:
            self.conn.close()

    def process_item(self, item):
        # Only Product items are persisted; pass everything else through.
        if not isinstance(item, Product):
            return item

        row = attrs.asdict(item)
        # List fields are serialised to JSON strings for storage.
        for list_field in ("breadcrumbs", "images"):
            if row.get(list_field) is not None:
                row[list_field] = json.dumps(row[list_field])

        columns = list(row.keys())
        placeholders = ", ".join(["?"] * len(columns))
        self.conn.execute(
            f"INSERT OR REPLACE INTO products ({', '.join(columns)}) "
            f"VALUES ({placeholders})",
            [row[c] for c in columns],
        )
        self.conn.commit()
        return item
