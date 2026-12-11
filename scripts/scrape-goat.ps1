# scrape-goat.ps1 — PowerShell wrapper for the scrape-goat CLI.
#
# Usage:
#     .\scrape-goat.ps1 scrape URL [--tier N] [--json]
#     .\scrape-goat.ps1 version
#     .\scrape-goat.ps1 engines
#
# Equivalent to:
#     uv run python -m scrape_goat @args
#
# Requires: Python 3.13+ on PATH and the scrape-goat project installed
# (or runnable via `uv` from the project root).

[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Arguments
)

& uv run python -m scrape_goat @Arguments
exit $LASTEXITCODE
