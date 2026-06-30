"""Custom item definitions.

Plain ``attrs`` dataclasses with no dependency on ``zyte_common_items`` — the
data model is kept lean and fully under project control.
"""

from typing import List, Optional

import attrs


@attrs.define
class Product:
    """A single product, extracted from a product detail page.

    ``url`` is required; every other field is optional and defaults to ``None``.
    """

    url: str
    name: Optional[str] = None
    price: Optional[str] = None
    regular_price: Optional[str] = None
    currency: Optional[str] = None
    currency_raw: Optional[str] = None
    sku: Optional[str] = None
    brand: Optional[str] = None
    description: Optional[str] = None
    availability: Optional[str] = None
    breadcrumbs: Optional[List[str]] = None
    images: Optional[List[str]] = None


@attrs.define
class ProductList:
    """A listing page, used purely to harvest URLs for crawling.

    Holds no product data — only crawl-control fields.
    """

    url: str
    product_urls: Optional[List[str]] = None
    next_page_url: Optional[str] = None
