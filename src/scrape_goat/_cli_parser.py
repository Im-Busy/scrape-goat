"""Private parser definitions used by the scrape-goat CLI."""

from __future__ import annotations

import argparse
from collections.abc import Callable


def _add_command_parsers(
    subparsers: argparse._SubParsersAction, get_suppress: Callable[[], str]
) -> None:
    # -- scrape -------------------------------------------------------------
    p_scrape = subparsers.add_parser(
        "scrape",
        help="Fetch a URL through the escalation chain.",
        description=(
            "Fetch a URL through the 6-tier escalation chain. "
            "By default returns the raw HTML on stdout. With --json, "
            "returns a JSON envelope (machine-readable contract)."
        ),
    )
    p_scrape.add_argument("url", help="Target URL (http:// or https://).")
    p_scrape.add_argument(
        "--session",
        default="auto",
        help="none (task-only), ask (interactive), auto (approved scope binding), or profile alias",
    )
    p_scrape.add_argument(
        "--session-scope", help="Explicit task/project label for approved bindings"
    )
    p_scrape.add_argument(
        "--require-auth", action="store_true", help="Refuse an unbound anonymous request"
    )
    p_scrape.add_argument(
        "--verbose",
        action="store_true",
        default=get_suppress(),
        help="Emit debug logs to stderr (also accepted before the subcommand).",
    )
    p_scrape.add_argument(
        "--tier",
        type=int,
        choices=range(1, 7),
        default=None,
        help="Set the strict engine ceiling (1-6), including cached engines.",
    )
    p_scrape.add_argument("--max-tier", type=int, choices=(1, 2), default=None)
    p_scrape.add_argument("--max-requests", type=int, help="Total bounded HTTP sends (default 2)")
    p_scrape.add_argument("--max-redirects", type=int, help="Bounded redirect hops (default 0)")
    p_scrape.add_argument("--max-retries", type=int, help="Bounded fallback attempts (default 0)")
    p_scrape.add_argument("--cache-dir", default=None)
    p_scrape.add_argument(
        "--force-fresh",
        action="store_true",
        help="Skip the rung cache and the cached-session fast path.",
    )
    p_scrape.add_argument(
        "--no-respect-robots",
        action="store_true",
        help="Bypass the robots.txt gate (default: respect it).",
    )
    p_scrape.add_argument(
        "--no-respect-crawl-delay",
        action="store_true",
        help="Skip the Crawl-delay throttle (default: do not honour it).",
    )
    p_scrape.add_argument(
        "--classifier-level",
        type=int,
        choices=range(1, 7),
        default=None,
        help="Override the classifier and force this starting tier.",
    )
    p_scrape.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Per-engine timeout in seconds (default: 30).",
    )
    p_scrape.add_argument(
        "--json",
        action="store_true",
        help="Emit a JSON envelope on stdout (machine-readable).",
    )

    # -- version ------------------------------------------------------------
    subparsers.add_parser(
        "version",
        help="Print the scrape-goat version and exit.",
        description="Print the scrape-goat version and exit 0.",
    )

    # -- engines ------------------------------------------------------------
    p_engines = subparsers.add_parser(
        "engines",
        help="List the six engines with their tier and availability.",
        description=(
            "List the six engines with their tier number and whether "
            "the optional dependency is installed in this environment."
        ),
    )
    p_engines.add_argument(
        "--json",
        action="store_true",
        help="Emit a JSON envelope on stdout.",
    )
