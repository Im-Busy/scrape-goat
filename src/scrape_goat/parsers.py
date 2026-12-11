"""HTML parser layer for scrape-goat.

Delegates parsing to Scrapling's Selector when available, falling back
to BeautifulSoup when it is not. This is "partial delegation" — only the
fields where Selector adds value (title, meta description, links, images)
are extracted via Scrapling; the rest use the BS4 fallback.

Public API:
    ParseResult  — dataclass returned by parse()
    parse(html: str) -> ParseResult
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from urllib.parse import urljoin

logger = logging.getLogger("scrape_goat.parsers")

# ---------------------------------------------------------------------------
# Scrapling availability guard
# ---------------------------------------------------------------------------
try:
    from scrapling.parser import Selector

    _ScraplingSelector: type[Selector] | None = Selector
    _HAS_SCRAPLING = True
except ImportError:
    _HAS_SCRAPLING = False
    _ScraplingSelector = None

# ---------------------------------------------------------------------------
# BeautifulSoup fallback
# ---------------------------------------------------------------------------
try:
    from bs4 import BeautifulSoup, Tag

    _BS4: type[BeautifulSoup] | None = BeautifulSoup
    _HAS_BS4 = True
except ImportError:
    _HAS_BS4 = False
    _BS4 = None


# ---------------------------------------------------------------------------
# ParseResult
# ---------------------------------------------------------------------------
@dataclass
class ParseResult:
    """Normalized HTML parse result.

    Attributes:
        title:       Page <title> text, or "" if absent.
        text:        Page visible text (Boilerplate-stripped via BS4, or
                     Scrapling get_all_text() fallback). May be "".
        links:       List of absolute href values from <a> tags.
        images:      List of absolute src values from <img> tags.
        meta_description: Content of <meta name="description">, or "".
    """

    title: str = ""
    text: str = ""
    links: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    meta_description: str = ""


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _strip_prefix(text: str) -> str:
    """Strip common CMS / site-name prefixes from title strings.

    Transforms "SiteName | Page Title" -> "Page Title"
    and "SiteName - Page Title" -> "Page Title".
    Leaves simple titles (no separator) unchanged.
    """
    separators = (" | ", " - ", " :: ", " — ")
    for sep in separators:
        if sep in text:
            parts = text.split(sep)
            if len(parts) > 1:
                # Keep the rightmost part (the page title), discard site name
                text = parts[-1].strip()
                break
    return text.strip()


# ---------------------------------------------------------------------------
# Scrapling path
# ---------------------------------------------------------------------------


def _parse_with_scrapling(html: str, url: str = "") -> ParseResult:
    """Parse HTML using Scrapling's Selector.

    Selector uses lxml under the hood with automatic encoding detection,
    which is more robust than BS4 for pages with non-UTF-8 encoding.
    """
    try:
        if _ScraplingSelector is None:
            return _parse_with_bs4(html, url=url)
        root = _ScraplingSelector(html, url=url)
    except Exception as exc:
        logger.debug("Scrapling Selector failed: %s — falling back to BS4", exc)
        return _parse_with_bs4(html, url=url)

    result = ParseResult()

    # -- Title (CSS selector is explicit and reliable across Scrapling versions) --
    title_el = root.css("title").first
    if title_el is not None:
        result.title = _strip_prefix(str(title_el.text).strip())

    # -- Meta description (CSS attribute selector) --
    meta_el = root.css('meta[name="description"]').first
    if meta_el is not None:
        result.meta_description = str(meta_el.attrib.get("content", "")).strip()

    # -- Links --
    for anchor in root.css("a"):
        href = anchor.attrib.get("href", "")
        if href:
            abs_href = anchor.urljoin(href)
            result.links.append(abs_href)

    # -- Images --
    for img in root.css("img"):
        src = img.attrib.get("src", "")
        if src:
            result.images.append(img.urljoin(src))

    # -- Visible text (Boilerplate-stripped) --
    try:
        result.text = str(root.get_all_text(separator=" ", strip=True, valid_values=True)).strip()
    except Exception as exc:
        logger.debug("Scrapling get_all_text failed: %s", exc)
        result.text = ""

    return result


# ---------------------------------------------------------------------------
# BS4 fallback path
# ---------------------------------------------------------------------------


def _parse_with_bs4(html: str, url: str = "") -> ParseResult:
    """Parse HTML using BeautifulSoup as a fallback when Scrapling is unavailable."""
    if not _HAS_BS4 or _BS4 is None:
        logger.warning("Neither Scrapling nor BeautifulSoup is available — returning empty result")
        return ParseResult()

    try:
        soup = _BS4(html, "lxml")
    except Exception:
        try:
            soup = _BS4(html, "html.parser")
        except Exception as exc:
            logger.debug("BeautifulSoup parsing failed: %s", exc)
            return ParseResult()

    result = ParseResult()

    # -- Title --
    title_tag = soup.find("title")
    if isinstance(title_tag, Tag) and title_tag.string:
        result.title = _strip_prefix(title_tag.string.strip())

    # -- Meta description --
    meta_tag = soup.find("meta", attrs={"name": "description"})
    if isinstance(meta_tag, Tag):
        content = meta_tag.get("content")
        if isinstance(content, str):
            result.meta_description = content.strip()

    # -- Links --
    for anchor in soup.find_all("a", href=True):
        if isinstance(anchor, Tag):
            href = anchor.get("href")
            if isinstance(href, str):
                result.links.append(urljoin(url, href))

    # -- Images --
    for img in soup.find_all("img", src=True):
        if isinstance(img, Tag):
            src = img.get("src")
            if isinstance(src, str):
                result.images.append(urljoin(url, src))

    # -- Visible text (Boilerplate-stripped via BS4) --
    try:
        # Remove script, style, and noise tags before extracting text
        for tag in soup(["script", "style", "nav", "header", "footer", "noscript"]):
            tag.decompose()
        result.text = " ".join(soup.stripped_strings)
    except Exception as exc:
        logger.debug("BS4 text extraction failed: %s", exc)
        result.text = ""

    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse(html: str, *, url: str = "", use_scrapling: bool = True) -> ParseResult:
    """Parse HTML and return a normalized ParseResult.

    Args:
        html:         Raw HTML string (may be empty or malformed).
        url:          Base URL for resolving relative links in either parser.
        use_scrapling:
                      If True (default), prefer Scrapling when available.
                      Set to False to force the BS4 fallback path.

    Returns:
        ParseResult with title, text, links, images, meta_description.
        All fields default to "" or [] on any parsing failure — this
        function never raises.
    """
    if not html or not html.strip():
        return ParseResult()

    if use_scrapling and _HAS_SCRAPLING:
        try:
            return _parse_with_scrapling(html, url=url)
        except Exception as exc:
            logger.debug("Scrapling parsing failed; trying BS4: %s", exc)

    try:
        return _parse_with_bs4(html, url=url)
    except Exception as exc:
        logger.debug("BS4 parsing failed: %s", exc)
        return ParseResult()


# ---------------------------------------------------------------------------
# Smoke tests — run with:  uv run python src/scrape_goat/parsers.py
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("=== parsers.py smoke tests ===\n")

    SAMPLE_HTML = """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="description" content="Sample page description">
        <title>SiteName | Page Title</title>
    </head>
    <body>
        <nav><a href="/nav1">Nav Link</a></nav>
        <main>
            <h1>Hello World</h1>
            <p>This is a paragraph.</p>
            <a href="/about">About Us</a>
            <a href="https://external.com/page">External</a>
            <img src="/images/logo.png" alt="Logo">
            <img src="https://cdn.example.com/banner.jpg" alt="Banner">
        </main>
    </body>
    </html>
    """

    # TC-1: parse() returns a ParseResult with expected fields
    result = parse(SAMPLE_HTML)
    assert hasattr(result, "title"), "ParseResult must have title field"
    assert hasattr(result, "text"), "ParseResult must have text field"
    assert hasattr(result, "links"), "ParseResult must have links field"
    assert hasattr(result, "images"), "ParseResult must have images field"
    assert hasattr(result, "meta_description"), "ParseResult must have meta_description field"
    print("[PASS] TC-1 parse() returns ParseResult with all fields")

    # TC-2: title is stripped of CMS prefix
    assert result.title == "Page Title", f"Expected 'Page Title', got {result.title!r}"
    print(f"[PASS] TC-2 title prefix stripping — got {result.title!r}")

    # TC-3: links are extracted
    assert len(result.links) >= 2, f"Expected at least 2 links, got {len(result.links)}"
    print(f"[PASS] TC-3 links extracted — {result.links}")

    # TC-4: meta_description is extracted
    assert result.meta_description == "Sample page description", f"Got {result.meta_description!r}"
    print(f"[PASS] TC-4 meta_description — {result.meta_description!r}")

    # TC-5: images are extracted
    assert len(result.images) >= 1, f"Expected at least 1 image, got {len(result.images)}"
    print(f"[PASS] TC-5 images extracted — {result.images}")

    # TC-6: empty HTML returns empty ParseResult (no exception)
    empty = parse("")
    assert empty.title == "" and empty.links == [] and empty.images == []
    print("[PASS] TC-6 empty HTML returns empty ParseResult without raising")

    # TC-7: malformed HTML returns empty ParseResult (no exception)
    bad = parse("<invalid\x00html><")
    assert bad.title == ""
    print("[PASS] TC-7 malformed HTML returns empty ParseResult without raising")

    # TC-8: use_scrapling=False forces BS4 path
    bs4_result = parse(SAMPLE_HTML, use_scrapling=False)
    assert bs4_result.title == "Page Title", f"BS4 path failed: {bs4_result.title!r}"
    print("[PASS] TC-8 use_scrapling=False forces BS4 path")

    # TC-9: verify Scrapling is available
    print(f"\nScrapling available: {_HAS_SCRAPLING}")
    print(f"BeautifulSoup available: {_HAS_BS4}")
    assert _HAS_SCRAPLING, "Scrapling should be installed in this environment"
    print("[PASS] TC-9 Scrapling is available in this environment")

    print("\nAll smoke tests PASSED.")
