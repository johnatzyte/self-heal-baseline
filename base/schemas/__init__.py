"""JSONSchema definitions used by Spidermon item validation.

The schema is kept as a `.json` file (so it is language-agnostic and easy for a
fixing agent to read/update) and loaded into a dict here. ``settings.py`` passes
``PRODUCT_SCHEMA`` to ``SPIDERMON_VALIDATION_SCHEMAS`` keyed by the ``Product``
class.
"""

import json
from pathlib import Path

PRODUCT_SCHEMA_PATH = Path(__file__).with_name("product.json")

with PRODUCT_SCHEMA_PATH.open(encoding="utf-8") as _f:
    PRODUCT_SCHEMA = json.load(_f)
