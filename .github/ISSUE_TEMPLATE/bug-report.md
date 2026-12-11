---
name: Bug report
about: Something that worked now fails, or never worked as documented.
title: "[bug] "
labels: []
assignees: []
---

## Describe the bug

A clear and concise description of what the bug is.

This template can also be used for an email report while the public repository
is unavailable. See [Support](../../SUPPORT.md). For a vulnerability, use the
private contact in [Security](../../SECURITY.md), not a public issue.

## Reproduction

```python
from scrape_goat import ScrapeRouter
router = ScrapeRouter()
result = router.get("https://example.com/path")
```

or

```bash
uv run scrape-goat scrape https://example.com/path --json
```

## Expected behavior

What you expected to happen.

## Actual behavior

What actually happened. Include the exit code and relevant `retry_history`
from the JSON output. Redact credentials, cookies, proxy passwords, private
URLs, and sensitive response content. Do not attach a session cache.

## Environment

- `scrape-goat` version (`uv run scrape-goat version`)
- Source checkout identifier or archive date
- Python version (`uv run python -c "import sys; print(sys.version)"`)
- Output of `uv run scrape-goat engines --json` (import inventory, not a readiness check)
- OS (Windows / macOS / Linux + version)

## Additional context

Anything else — proxy configuration, reverse-proxy in front of the target,
whether tier 1 worked and tier 2 failed, etc.
