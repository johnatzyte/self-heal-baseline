#!/usr/bin/env python
"""Produce noise-free HTML and plain text from a saved Scrapy fixture.

``scrapy savefixture`` writes the raw HTTP body to
``<fixture-dir>/HttpResponse-body.html``. That body is often 100-700KB of markup
that is expensive to feed to an LLM when developing selectors or populating
``output.json``.

This helper reads that body and writes two sibling files next to it:

* ``HttpResponse-body-clean.html`` — the HTML with script/style/SVG/comment
  noise stripped out, for selector development.
* ``HttpResponse-body.txt`` — the visible text only, for reading expected field
  values into ``output.json``.

Usage::

    python scripts/clean_fixture.py tests/fixtures/<ClassPath>/test-1
    python scripts/clean_fixture.py tests/fixtures/<ClassPath>/test-1/HttpResponse-body.html
"""

import sys
from pathlib import Path

from lxml import etree, html

# Tags that carry no content useful for selector development.
NOISE_TAGS = ("script", "style", "noscript", "svg", "iframe", "link", "meta")


def clean(body_path: Path) -> None:
    raw = body_path.read_bytes()
    tree = html.fromstring(raw)

    # Drop comments.
    for comment in tree.xpath("//comment()"):
        parent = comment.getparent()
        if parent is not None:
            parent.remove(comment)

    # Drop noise tags.
    for tag in NOISE_TAGS:
        for node in tree.iter(tag):
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)

    clean_html = html.tostring(tree, encoding="unicode", pretty_print=True)
    clean_path = body_path.with_name("HttpResponse-body-clean.html")
    clean_path.write_text(clean_html, encoding="utf-8")

    # Plain visible text, collapsing blank lines.
    text = tree.text_content()
    lines = [ln.strip() for ln in text.splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    text_path = body_path.with_name("HttpResponse-body.txt")
    text_path.write_text(text, encoding="utf-8")

    print(
        f"{body_path}: {len(raw):,} bytes -> "
        f"clean {len(clean_html.encode()):,} bytes, "
        f"text {len(text.encode()):,} bytes"
    )


def main(argv: list) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 1

    target = Path(argv[1])
    body_path = target if target.is_file() else target / "HttpResponse-body.html"
    if not body_path.exists():
        print(f"error: {body_path} does not exist")
        return 1

    clean(body_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
