"""scrape-goat — multi-engine web scraping orchestrator.

ScrapeRouter: one unified API that routes through 6 bypass engines,
trying the fastest approach first and escalating only when needed.
"""

# `__version__` MUST be defined before any submodule import below.
# Otherwise, any submodule that does `from scrape_goat import __version__`
# (or any other attribute set later in this file) hits a circular-import
# ImportError when the package is loaded via `python -m scrape_goat`.
# The single source of truth is `scrape_goat.cli.__version__`; this line
# mirrors it for callers that import from the package namespace.
__version__ = "0.1.0"

from scrape_goat.classifier import TierClassifier
from scrape_goat.cli import cli_main, run
from scrape_goat.errors import (
    BlockedError,
    EngineNotAvailableError,
    HttpError,
    JsRequiredError,
    NetworkError,
    ProxyError,
    RateLimitError,
    RetryInfo,
    ScrapeError,
    ScrapeResultError,
)
from scrape_goat.mcp_server import create_mcp_server
from scrape_goat.parsers import ParseResult, parse
from scrape_goat.profiles import ProfileStore, SessionInteractionRequired
from scrape_goat.router import ScrapeResult, ScrapeRouter
from scrape_goat.session import RobotsCache, RungCache

__all__ = [
    "BlockedError",
    "EngineNotAvailableError",
    "HttpError",
    "JsRequiredError",
    "NetworkError",
    "ParseResult",
    "ProfileStore",
    "ProxyError",
    "RateLimitError",
    "RetryInfo",
    "RobotsCache",
    "RungCache",
    "ScrapeError",
    "ScrapeResult",
    "ScrapeResultError",
    "ScrapeRouter",
    "SessionInteractionRequired",
    "TierClassifier",
    "__version__",
    "cli_main",
    "create_mcp_server",
    "parse",
    "run",
]
