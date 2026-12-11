"""scrape-goat package entry point.

Invoked by ``python -m scrape_goat`` or by the
``scripts/scrape-goat.bat`` / ``scripts/scrape-goat.ps1`` wrappers.
"""

from scrape_goat.cli import cli_main

raise SystemExit(cli_main())
