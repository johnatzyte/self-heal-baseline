import scrapy

from base.items import Product, ProductList


class BooksSpider(scrapy.Spider):
    """Crawl listing pages, follow product links, and yield Product items.

    The spider is domain-agnostic: callbacks are type-hinted with item classes
    only, and scrapy-poet resolves the correct page object via the
    ``handle_urls`` registry. Adding a new domain or category requires only
    appending to ``urls`` (and ``allowed_domains``) — no callback changes.
    """

    name = "books"
    allowed_domains = ["books.toscrape.com"]

    urls = [
        "https://books.toscrape.com/",
    ]

    async def start(self):
        for url in self.urls:
            yield scrapy.Request(url, callback=self.parse)

    async def parse(self, response, product_list: ProductList):
        for product_url in product_list.product_urls or []:
            yield response.follow(product_url, callback=self.parse_product)

        if product_list.next_page_url:
            yield response.follow(product_list.next_page_url, callback=self.parse)

    async def parse_product(self, _, product: Product):
        yield product
