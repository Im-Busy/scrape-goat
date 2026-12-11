# Support

Start with the [README](README.md) and [installation guide](docs/INSTALL.md).
Use a source checkout; a package version in metadata does not establish that a
release is available from PyPI.

The intended public repository is `Im-Busy/scrape-goat`. It has not been created
yet. Repository creation and publication await owner approval. There is no
confirmed public issue tracker, discussion forum, or sponsorship page to link
to. The [MCP registry metadata](server.json) is a draft, not a published listing
or an installable package descriptor.

## Prepare a report

From the checkout root after installing its dependencies:

```bash
uv run scrape-goat version
uv run scrape-goat engines --json
```

The engine inventory reports importable Python clients, not browser or service
readiness. Include the checkout identifier or source archive date, Python
version, operating system, and the command or minimal code that reproduces the
problem.

For a target you have permission to access, capture a CLI reproduction:

```bash
uv run scrape-goat scrape https://example.com --json
```

Include the exit code, relevant `retry_history`, expected result, and actual
result. Redact credentials, cookies, proxy passwords, private URLs, and response
content before sharing. Do not send a full session cache. Missing browser
binaries and an unreachable Byparr service require separate checks; see
[installation](docs/INSTALL.md).

## Contact

Send questions, bug reports, and feature requests to **joeycychiu@gmail.com**,
the address in [package metadata](pyproject.toml). The templates under
[`.github/ISSUE_TEMPLATE/`](.github/ISSUE_TEMPLATE/) can help structure a report;
their presence does not mean a public tracker is available.

For vulnerabilities, follow the [security policy](SECURITY.md) instead of posting
publicly. For conduct concerns, see the [code of conduct](CODE_OF_CONDUCT.md).

No response deadline, fix date, release schedule, commercial support service, or
service-level agreement is offered by this document. See [funding status](FUNDING.md)
for the current sponsorship status.
