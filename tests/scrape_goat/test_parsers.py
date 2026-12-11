"""Smoke tests for the parsers module and router integration.

Run with:  uv run pytest src/scrape_goat/test_parsers.py -v

Covers:
    - parse() returns a ParseResult with title, links, images, meta_description
    - Malformed HTML is handled gracefully (no exception, empty fields)
    - Scrapling path is taken when available
    - BS4 fallback is exercised when use_scrapling=False
    - Router wires in parsed field on successful fetch
"""

from __future__ import annotations

import unittest.mock

import pytest

from scrape_goat import errors as errors_module
from scrape_goat import parsers as parsers_module
from scrape_goat.parsers import _HAS_SCRAPLING, ParseResult, parse

# ---------------------------------------------------------------------------
# Test data
# ---------------------------------------------------------------------------
MINIMAL_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="description" content="Test meta description">
    <title>TestSite | Test Page</title>
</head>
<body>
    <nav><a href="/nav-link">Nav</a></nav>
    <main>
        <h1>Hello</h1>
        <a href="/about">About</a>
        <a href="https://example.com/external">External</a>
        <img src="/static/logo.png" alt="Logo">
        <img src="https://cdn.example.com/banner.jpg" alt="Banner">
    </main>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# parse() unit tests
# ---------------------------------------------------------------------------


class TestParseResult:
    """ParseResult is a proper dataclass with all expected fields."""

    def test_parse_result_has_all_fields(self):
        result = parse("<html></html>")
        assert hasattr(result, "title")
        assert hasattr(result, "text")
        assert hasattr(result, "links")
        assert hasattr(result, "images")
        assert hasattr(result, "meta_description")

    def test_parse_result_is_dataclass(self):
        result = parse("<html></html>")
        assert isinstance(result, ParseResult)


class TestParseScraplingPath:
    """Tests for the Scrapling selector path (default when available)."""

    def test_title_extracted(self):
        result = parse(MINIMAL_HTML)
        assert result.title == "Test Page", f"Got {result.title!r}"

    def test_meta_description_extracted(self):
        result = parse(MINIMAL_HTML)
        assert result.meta_description == "Test meta description"

    def test_links_extracted(self):
        result = parse(MINIMAL_HTML)
        assert len(result.links) >= 2
        assert "/about" in result.links

    def test_absolute_links_preserved(self):
        result = parse(MINIMAL_HTML)
        assert "https://example.com/external" in result.links

    def test_images_extracted(self):
        result = parse(MINIMAL_HTML)
        assert len(result.images) >= 1
        assert "/static/logo.png" in result.images

    def test_absolute_images_preserved(self):
        result = parse(MINIMAL_HTML)
        assert "https://cdn.example.com/banner.jpg" in result.images

    def test_empty_html_returns_empty_result(self):
        result = parse("")
        assert result.title == ""
        assert result.links == []
        assert result.images == []
        assert result.meta_description == ""

    def test_malformed_html_returns_empty_result_no_exception(self):
        result = parse("<invalid\x00html><>")
        assert result.title == ""
        assert result.links == []
        # Must not raise
        assert True

    def test_unicode_html_parsed(self):
        result = parse("<html><head><title>日本語タイトル</title></head></html>")
        assert result.title == "日本語タイトル"


class TestParseBS4Fallback:
    """BS4 fallback is exercised when use_scrapling=False."""

    def test_use_scrapling_false_returns_result(self):
        result = parse(MINIMAL_HTML, use_scrapling=False)
        assert isinstance(result, ParseResult)
        assert result.title == "Test Page"

    def test_title_prefix_stripped_via_bs4(self):
        result = parse(MINIMAL_HTML, use_scrapling=False)
        assert result.title == "Test Page"


class TestScraplingAvailability:
    """Scrapling availability is detected at import time."""

    def test_scrapling_available_in_environment(self):
        assert _HAS_SCRAPLING, "scrapling should be installed in this environment"


# ---------------------------------------------------------------------------
# Router integration tests
# ---------------------------------------------------------------------------


class TestRouterParsedField:
    """Router.get() populates ScrapeResult.parsed on successful fetch."""

    def test_parsed_field_on_successful_result(self):
        import tempfile
        from pathlib import Path

        from scrape_goat import ScrapeRouter

        router = ScrapeRouter(respect_robots=False, cache_dir=Path(tempfile.mkdtemp()))
        # Use a dummy result to avoid real network call
        dummy_html = MINIMAL_HTML

        # Patch the engine registry to return our dummy HTML. This avoids
        # mocking _call_engine (which has a complex signature with _record,
        # t0, attempt_counter kwargs) and instead short-circuits at the
        # engine level.
        import scrape_goat.engines as engines_module

        def fake_engine(**_config):
            return {
                "html": dummy_html,
                "status_code": 200,
                "cookies_raw": [],
            }

        original = list(engines_module.ENGINES)
        engines_module.ENGINES[:] = [(name, fake_engine) for name, _ in original]
        try:
            result = router.get("https://example.com/", force_fresh=True)
        finally:
            engines_module.ENGINES[:] = original

        assert result.parsed is not None, "parsed should be populated on success"
        assert isinstance(result.parsed, ParseResult)
        assert result.parsed.title == "Test Page"
        assert result.parsed.meta_description == "Test meta description"
        assert len(result.parsed.links) >= 2

    def test_parsed_field_none_when_blocked(self):
        import tempfile
        from pathlib import Path

        from scrape_goat import ScrapeRouter

        router = ScrapeRouter(respect_robots=True, cache_dir=Path(tempfile.mkdtemp()))

        with unittest.mock.patch(
            "scrape_goat.session.RobotsCache.can_fetch",
            return_value=False,
        ):
            result = router.get("https://blocked.example.com/", force_fresh=True)

        assert result.status_code == 403
        assert result.source == "blocked-by-robots"
        assert result.parsed is None, "parsed should be None for blocked results"

    def test_parse_result_fields_accessible(self):
        import tempfile
        from pathlib import Path

        from scrape_goat import ScrapeRouter

        router = ScrapeRouter(respect_robots=False, cache_dir=Path(tempfile.mkdtemp()))

        import scrape_goat.engines as engines_module

        def fake_engine(**_config):
            return {
                "html": MINIMAL_HTML,
                "status_code": 200,
                "cookies_raw": [],
            }

        original = list(engines_module.ENGINES)
        engines_module.ENGINES[:] = [(name, fake_engine) for name, _ in original]
        try:
            result = router.get("https://example.com/", force_fresh=True)
        finally:
            engines_module.ENGINES[:] = original

        assert result.parsed.title == "Test Page"
        assert result.parsed.meta_description == "Test meta description"
        assert "https://example.com/about" in result.parsed.links
        assert "https://cdn.example.com/banner.jpg" in result.parsed.images


# ---------------------------------------------------------------------------
# Mock unavailable scrapling tests
# ---------------------------------------------------------------------------


class TestBS4FallbackWhenScraplingUnavailable:
    """When Scrapling is unavailable the BS4 path is used without exception."""

    def test_bs4_fallback_with_mocked_scrapling_unavailable(self):
        # Patch the availability flag before parse is called
        with unittest.mock.patch("scrape_goat.parsers._HAS_SCRAPLING", False):
            result = parse(MINIMAL_HTML, use_scrapling=True)
        # BS4 should still extract the title
        assert result.title == "Test Page"
        assert result.meta_description == "Test meta description"


# ---------------------------------------------------------------------------
# Parser/error contract regressions
# ---------------------------------------------------------------------------


class TestParserFailureContract:
    @pytest.mark.parametrize("use_scrapling", [False, True])
    @pytest.mark.parametrize(
        ("html", "url"),
        [
            ('<p>Visible</p><a href="https://[broken">Link</a>', "https://example.com/"),
            ('<p>Visible</p><img src="https://[broken">', "https://example.com/"),
            ('<p>Visible</p><a href="/next">Link</a>', "https://[broken"),
        ],
    )
    def test_malformed_urls_return_defaults_without_raising(self, html, url, use_scrapling):
        assert parse(html, url=url, use_scrapling=use_scrapling) == ParseResult()

    @pytest.mark.parametrize("use_scrapling", [False, True])
    def test_bs4_field_extraction_failure_returns_defaults(self, monkeypatch, use_scrapling):
        soup = unittest.mock.Mock()
        soup.find.side_effect = RuntimeError("synthetic field extraction failure")
        monkeypatch.setattr(parsers_module, "_HAS_SCRAPLING", False)
        monkeypatch.setattr(parsers_module, "_BS4", lambda *_args: soup)
        assert parse(MINIMAL_HTML, use_scrapling=use_scrapling) == ParseResult()

    def test_bs4_both_constructors_fail_without_raising(self, monkeypatch):
        features = []

        def unavailable_parser(_html, feature):
            features.append(feature)
            raise RuntimeError("synthetic parser failure")

        monkeypatch.setattr(parsers_module, "_BS4", unavailable_parser)
        assert parse(MINIMAL_HTML, use_scrapling=False) == ParseResult()
        assert features == ["lxml", "html.parser"]

    def test_bs4_recovers_with_stdlib_parser(self, monkeypatch):
        original = parsers_module._BS4
        features = []

        def fallback_parser(html, feature):
            features.append(feature)
            if feature == "lxml":
                raise RuntimeError("synthetic lxml failure")
            return original(html, feature)

        monkeypatch.setattr(parsers_module, "_BS4", fallback_parser)
        result = parse(MINIMAL_HTML, url="https://example.com/", use_scrapling=False)
        assert features == ["lxml", "html.parser"]
        assert result.title == "Test Page"
        assert result.meta_description == "Test meta description"
        assert "https://example.com/about" in result.links

    def test_missing_both_backends_returns_defaults(self, monkeypatch):
        monkeypatch.setattr(parsers_module, "_HAS_SCRAPLING", False)
        monkeypatch.setattr(parsers_module, "_HAS_BS4", False)
        assert parse(MINIMAL_HTML) == ParseResult()

    def test_scrapling_field_failure_recovers_with_real_bs4(self, monkeypatch):
        root = unittest.mock.Mock()
        root.css.side_effect = RuntimeError("synthetic selector failure")
        monkeypatch.setattr(parsers_module, "_HAS_SCRAPLING", True)
        monkeypatch.setattr(parsers_module, "_ScraplingSelector", lambda *_args, **_kw: root)
        result = parse(MINIMAL_HTML, url="https://example.com/")
        assert result.title == "Test Page"
        assert result.meta_description == "Test meta description"
        assert "https://example.com/about" in result.links
        assert "https://example.com/static/logo.png" in result.images

    def test_scrapling_text_failure_preserves_existing_fields(self, monkeypatch):
        if not _HAS_SCRAPLING:
            pytest.skip("Scrapling is unavailable")
        root = unittest.mock.Mock(
            wraps=parsers_module._ScraplingSelector(MINIMAL_HTML, url="https://example.com/")
        )
        root.get_all_text.side_effect = RuntimeError("synthetic text failure")
        monkeypatch.setattr(parsers_module, "_ScraplingSelector", lambda *_args, **_kw: root)
        result = parse(MINIMAL_HTML, url="https://example.com/")
        assert result.text == ""
        assert result.title == "Test Page"
        assert result.meta_description == "Test meta description"
        assert "https://example.com/about" in result.links

    @pytest.mark.parametrize("use_scrapling", [False, True])
    @pytest.mark.parametrize("html", ["", " \n\t ", "<", "<invalid\x00html><>", "<p>Unclosed"])
    def test_empty_and_malformed_html_keep_normalized_field_types(self, html, use_scrapling):
        result = parse(html, use_scrapling=use_scrapling)
        assert isinstance(result, ParseResult)
        assert isinstance(result.title, str)
        assert isinstance(result.text, str)
        assert isinstance(result.meta_description, str)
        assert all(isinstance(link, str) for link in result.links)
        assert all(isinstance(image, str) for image in result.images)
        if not html.strip():
            assert result == ParseResult()

    def test_result_collections_are_not_shared(self):
        first, second = ParseResult(), ParseResult()
        first.links.append("https://example.com/")
        first.images.append("https://example.com/image.png")
        assert second.links == []
        assert second.images == []


class TestVisibleTextContract:
    @pytest.mark.parametrize("use_scrapling", [False, True])
    @pytest.mark.parametrize("prefix", ["<!--Invisible comment-->", "<!doctype html>"])
    def test_comments_and_doctypes_are_not_visible_text(self, prefix, use_scrapling):
        html = prefix + "<html><body><main><p>Visible text</p></main></body></html>"
        assert parse(html, use_scrapling=use_scrapling).text == "Visible text"

    @pytest.mark.parametrize("use_scrapling", [False, True])
    def test_nested_comment_preserves_surrounding_visible_text(self, use_scrapling):
        html = "<main>Before <!--Invisible comment--> After</main>"
        assert parse(html, use_scrapling=use_scrapling).text.split() == ["Before", "After"]

    @pytest.mark.parametrize("tag", ["script", "style", "nav", "header", "footer", "noscript"])
    def test_bs4_existing_noise_tag_exclusions_remain(self, tag):
        html = f"<html><body><{tag}>Invisible</{tag}><p>Visible</p></body></html>"
        assert parse(html, use_scrapling=False).text == "Visible"

    @pytest.mark.parametrize("use_scrapling", [False, True])
    def test_existing_metadata_and_url_resolution_remain(self, use_scrapling):
        result = parse(MINIMAL_HTML, url="https://example.com/", use_scrapling=use_scrapling)
        assert result.title == "Test Page"
        assert result.meta_description == "Test meta description"
        assert result.links == [
            "https://example.com/nav-link",
            "https://example.com/about",
            "https://example.com/external",
        ]
        assert result.images == [
            "https://example.com/static/logo.png",
            "https://cdn.example.com/banner.jpg",
        ]


class TestStructuredErrorContracts:
    @pytest.mark.parametrize(
        "error_class",
        [
            errors_module.ScrapeError,
            errors_module.NetworkError,
            errors_module.ProxyError,
            errors_module.HttpError,
            errors_module.BlockedError,
            errors_module.RateLimitError,
            errors_module.JsRequiredError,
            errors_module.EngineNotAvailableError,
        ],
    )
    def test_errors_preserve_exception_identity_and_context(self, error_class):
        extra = {"status_code": 500} if error_class is errors_module.HttpError else {}
        error = error_class(
            url="https://example.com/", tier=2, engine="synthetic", message="failure", **extra
        )
        assert isinstance(error, errors_module.ScrapeError)
        assert isinstance(error, Exception)
        assert str(error) == "failure"
        assert error.args == ("failure",)
        assert error.url == "https://example.com/"
        assert error.tier == 2
        assert error.engine == "synthetic"
        assert error.message == "failure"
        assert error_class.__name__ in repr(error)

    def test_http_error_metadata_and_defaults(self):
        blocked = errors_module.BlockedError(
            url="https://example.com/",
            tier=1,
            engine="synthetic",
            message="blocked",
            block_type="captcha",
        )
        limited = errors_module.RateLimitError(
            url="https://example.com/",
            tier=2,
            engine="synthetic",
            message="limited",
            retry_after=7,
        )
        assert isinstance(blocked, errors_module.HttpError)
        assert isinstance(limited, errors_module.HttpError)
        assert blocked.status_code == 403
        assert blocked.block_type == "captcha"
        assert limited.status_code == 429
        assert limited.retry_after == 7

    def test_exception_chaining_is_preserved(self):
        cause = ValueError("synthetic upstream failure")
        error = errors_module.NetworkError(
            url="https://example.com/", tier=1, engine="synthetic", message="failure"
        )
        with pytest.raises(errors_module.ScrapeError) as caught:
            raise error from cause
        assert caught.value is error
        assert caught.value.__cause__ is cause

    def test_failure_containers_keep_independent_history_and_error_context(self):
        first = errors_module.ScrapeResultError()
        second = errors_module.ScrapeResultError()
        assert first.ok is False
        assert first.url == ""
        assert first.tier == 0
        error = errors_module.HttpError(
            url="https://example.com/",
            tier=2,
            engine="synthetic",
            message="failure",
            status_code=500,
        )
        retry = errors_module.RetryInfo(
            attempt=1, engine="synthetic", tier=2, error=error, elapsed_ms=0.5
        )
        first.error = error
        first.retry_history.append(retry)
        assert first.url == error.url
        assert first.retry_history[0].error is error
        assert second.retry_history == []
        assert second.error is None
        assert "HttpError" in repr(retry)
        assert "retry_history" in repr(first)


# ---------------------------------------------------------------------------
# Test runner availability
# ---------------------------------------------------------------------------


def test_pytest_available():
    """pytest must be available for these tests to run."""
    assert True


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
