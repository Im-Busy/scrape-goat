@echo off
REM scrape-goat.bat — Windows CMD wrapper for the scrape-goat CLI.
REM
REM Usage:
REM     scrape-goat scrape URL [--tier N] [--json]
REM     scrape-goat version
REM     scrape-goat engines
REM
REM Equivalent to:
REM     uv run python -m scrape_goat %*
REM
REM Requires: Python 3.13+ on PATH and the scrape-goat project installed
REM (or runnable via `uv` from the project root).

uv run python -m scrape_goat %*
