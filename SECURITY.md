# Security policy

## Release status

scrape-goat is currently a source-checkout project. A version in package
metadata is not evidence of a published release. No supported-release matrix,
security-fix schedule, or response-time commitment is established here.

## Report a vulnerability

Do not post vulnerabilities, credentials, cookies, or private target data in a
public issue. Contact **joeycychiu@gmail.com**, the maintainer address listed in
[package metadata](pyproject.toml).

Include:

- A summary and the affected source version or checkout identifier.
- Minimal reproduction steps, including relevant options and engine names.
- Observed impact, such as unintended network access or disclosure of data.
- Redacted logs and a safe example URL, where possible.

Do not attach live tokens, session caches, or sensitive response bodies.
Acknowledgment, remediation dates, CVE assignment, and publication of an advisory
are not guaranteed. Coordinate disclosure privately before sharing exploit
details.

## Trust boundaries

scrape-goat fetches caller-supplied URLs through HTTP clients, browser engines,
and an optional external Byparr service. URLs, proxy settings, request headers,
responses, and cookies cross trust boundaries. The library does not provide a
process sandbox or a network-access policy for the engines it invokes.

Run it with only the permissions and network access required for the task.
Restrict access to private services and protect session-cache files, which can
contain cookies. Treat fetched pages as untrusted data. Robots.txt handling is
not authorization to access a site and is not a security boundary.

For a vulnerability in an upstream engine, use that project's private reporting
channel. If it affects scrape-goat, send the maintainer a link to the published
advisory or privately describe the dependency impact. No dependency-update
timeline is promised. A site rejecting a fetch is not, by itself, a security
vulnerability in scrape-goat.

## Local checks

The [quality-gate guide](quality-gate/README.md) describes local checks and their
limits. After installing the development dependencies, run the security gate:

```bash
uv run quality-gate/scripts/run-eval.py --skip lint typecheck structure coverage
```

The gate invokes Bandit and reports medium/high findings or execution failures.
This is not a security audit, proof that dependencies are safe, or a claim that
checks run automatically on every commit.
