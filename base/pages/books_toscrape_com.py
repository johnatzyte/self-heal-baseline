"""Page objects for books.toscrape.com.

List and detail pages on this site share the ``/catalogue/`` path (pagination,
categories, and products all live under it), so there is no obvious path prefix
to distinguish them. Both page objects therefore use the same domain wildcard
pattern — scrapy-poet selects the correct one based on the ``Returns[<Item>]``
type requested by the spider callback.
"""

from typing import List, Optional

from price_parser import Price
from web_poet import Returns, WebPage, field, handle_urls

from base.items import Product, ProductList

# Symbol -> ISO 4217 currency code.
_CURRENCY_BY_SYMBOL = {"£": "GBP", "$": "USD", "€": "EUR"}


@handle_urls("books.toscrape.com/*")
class BooksToscrapeProductListPage(WebPage, Returns[ProductList]):
    @field
    def url(self) -> str:
        return str(self.response.url)

    @field
    def product_urls(self) -> Optional[List[str]]:
        hrefs = self.css("article.product_pod h3 a::attr(href)").getall()
        if not hrefs:
            return None
        return [self.urljoin(href) for href in hrefs]

    @field
    def next_page_url(self) -> Optional[str]:
        href = self.css("li.next a::attr(href)").get()
        if href is None:
            return None
        return self.urljoin(href)


@handle_urls("books.toscrape.com/*")
class BooksToscrapeProductPage(WebPage, Returns[Product]):
    @field
    def url(self) -> str:
        return str(self.response.url)

    @field
    def name(self) -> Optional[str]:
        name = self.css("div.product_main h1::text").get()
        return name.strip() if name else None

    @field
    def price(self) -> Optional[str]:
        raw = self.css("p.price_color::text").get()
        if not raw:
            return None
        p = Price.fromstring(raw)
        return p.amount_text or (str(p.amount) if p.amount is not None else None)

    @field
    def regular_price(self) -> Optional[str]:
        # books.toscrape has no separate sale/regular price.
        return None

    @field
    def currency(self) -> Optional[str]:
        raw = self.css("p.price_color::text").get()
        if not raw:
            return None
        return _CURRENCY_BY_SYMBOL.get(Price.fromstring(raw).currency)

    @field
    def currency_raw(self) -> Optional[str]:
        raw = self.css("p.price_color::text").get()
        if not raw:
            return None
        return Price.fromstring(raw).currency

    @field
    def sku(self) -> Optional[str]:
        return self.xpath(
            '//table//th[normalize-space(text())="UPC"]/following-sibling::td/text()'
        ).get()

    @field
    def brand(self) -> Optional[str]:
        # Not present on this site.
        return None

    @field
    def description(self) -> Optional[str]:
        return self.css("#product_description ~ p::text").get()

    @field
    def availability(self) -> Optional[str]:
        text = " ".join(self.css("p.availability::text").getall()).strip()
        if not text:
            return None
        return "InStock" if "in stock" in text.lower() else "OutOfStock"

    @field
    def breadcrumbs(self) -> Optional[List[str]]:
        crumbs = [
            t.strip()
            for t in self.css("ul.breadcrumb li a::text").getall()
            if t.strip()
        ]
        active = self.css("ul.breadcrumb li.active::text").get()
        if active and active.strip():
            crumbs.append(active.strip())
        return crumbs or None

    @field
    def images(self) -> Optional[List[str]]:
        src = self.css("div#product_gallery img::attr(src)").get()
        if not src:
            src = self.css("div.item.active img::attr(src)").get()
        if not src:
            return None
        return [self.urljoin(src)]
