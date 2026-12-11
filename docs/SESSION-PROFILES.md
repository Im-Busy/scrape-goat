# Account Sessions

Session selection is shared by the library, argparse CLI and MCP `scrape`
tool. It does not grant permission to access an account or perform an action.
Use it only for sites and accounts you are authorized to read.

## Selection

| Selection | Behavior |
|---|---|
| `none` | Task-local cookie/rung state; no saved authentication profile is read or written. |
| `ask` | Interactive CLI selection/enrollment. Library/MCP/noninteractive calls return `interaction_required`; they never read stdin. |
| `auto` (default) | Reuse an exact, previously approved `session_scope` plus site binding. Otherwise use anonymous task-local state, unless `require_auth` is true. |
| Lowercase profile alias | Use that enrolled account and approved origin scope only. No account guessing, implicit enrollment or engine fallback. |

Anonymous cookie and rung caches live only for that router instance.
Robots-rule caching is separate. Existing legacy cookie files are neither
loaded, migrated nor deleted by the router. Direct legacy cache classes
retain their explicit standalone persistence API.

`--force-fresh` bypasses the anonymous cookie/rung fast paths. It does not
discard a deliberately selected authenticated profile or delete saved state.
To request anonymous work, use `--session=none`.

## Manual Login And MFA

Run in an interactive terminal on Windows with an already installed,
compatible Playwright Chromium binary:

```powershell
uv run --offline --no-sync --no-env-file scrape-goat session login https://portal.example/login `
  --session=work-portal --account=work-user `
  --allow-origin=https://identity.example `
  --remember-for=invoice-project
```

This command is an example, not an instruction to log into an arbitrary site.
Use the actual portal and explicitly permitted identity-provider/CDN origins.
Login URLs cannot contain credentials, query strings or fragments.

First enrollment asks for permission to retain protected session state.
The user enters credentials and handles MFA in a separate headed automation
browser. The terminal asks only for a non-secret account label and confirmation
that sign-in is complete. Do not put passwords, OTPs, cookies or tokens into
command arguments, prompts, logs or source files.

`--signed-in-selector` can record a visible signed-in marker. The selected
profile checks that marker on its recorded landing page before a later fetch.
Without it, the implementation detects HTTP 401 and common login redirects,
but cannot identify every site's logged-out HTTP-200 page. User confirmation
is not automatic verification of the account's identity.

An enrolled profile reuses its existing consent, account label and origins
during renewal. A different account or origin set needs a separate alias.
The site may expire/revoke the session or require MFA again; local storage
cannot bypass those requirements.

Fetch with a profile or a remembered binding:

```powershell
uv run --offline --no-sync --no-env-file scrape-goat scrape https://portal.example/invoices `
  --session=work-portal --json

uv run --offline --no-sync --no-env-file scrape-goat scrape https://portal.example/invoices `
  --session-scope=invoice-project --require-auth --json

uv run --offline --no-sync --no-env-file scrape-goat scrape https://portal.example/invoices `
  --session=ask --session-scope=invoice-project
```

No scope means no automatic scan of enrolled accounts. If more than one
profile has been approved for a scope/site pair, explicit selection is
required. The most recent login never silently wins.

## Storage And Isolation

The first protected-store backend is **Windows current-user DPAPI**.
Profile state, metadata and remembered bindings are encrypted before writing.
There is no plaintext fallback. On other operating systems, anonymous fetching
continues to work, but protected profile enrollment/reuse fails closed until
a supported protected backend is provided. This is not a cross-platform
keychain or hardware-backed secret-store implementation.

The default profile location is beneath local application data:
`scrape-goat/sessions`. `SCRAPE_GOAT_SESSION_DIR` selects another trusted,
local storage root. It is not a browser data directory. Do not put it in a
repository, shared directory, synced folder or untrusted user's directory.
The store rejects symbolic links and Windows reparse paths and uses atomic
protected-file replacement. Same-user malware/administrators are outside this
filesystem check's threat boundary.

Profiles record exact HTTPS origins (HTTP is permitted only for loopback
fixtures), an account label, consent, supported browser storage state and
optional signed-in verification. Cookies, local storage and supported
IndexedDB state stay in protected custody, not CLI/MCP JSON.
SessionStorage-only or device-bound authentication may require another
interactive login; universal login compatibility is not claimed.

One profile lease covers each login/fetch/update. Concurrent calls for the
same profile return `profile_busy`; separate browser contexts never share a
mutable browser user-data directory. A crash may leave an intentionally
fail-closed lock. Confirm the owner has stopped before any separately
authorized recovery; there is no age-based lock deletion.

## Authenticated Transport And Results

Named sessions use only the dedicated local Playwright transport. HTTP(S) requests and WebSockets
outside approved origins are blocked, service workers and downloads are
disabled, and no state is forwarded to proxy overrides, the six-tier engine
chain, Byparr or another account. Named sessions reject tier/proxy overrides.
Robots and configured crawl-delay policy still apply before fetching.

The result contains escaped visible text and title, not raw authenticated
DOM/scripts/hidden input fields. Known cookie/local-storage secret values
are redacted from that text. This reduces credential exposure; it is not
classification/redaction of every possible secret in a page. The visible
page content itself can be private and still needs recipient authorization.
Do not publish it merely because a fetch succeeded.

All CLI/MCP fetch results now expose `cookies: []` and a `cookie_count`,
never raw cookie values. Authenticated library results also contain no raw
cookie state. Public anonymous library results retain the existing Python
cookie field for trusted in-process callers. The `session.profile` alias is
non-secret status, not proof of identity or a new task authorization.

## Interaction And Failure

CLI exit **6** and a JSON `interaction_required: true` distinguish selection,
missing/ambiguous profile, scope mismatch, busy/unavailable protected storage,
and site reauthentication/refusal. JSON mode keeps the payload on stdout;
plain mode uses stderr. MFA/consent never blocks unattended MCP tools on stdin.
Interactive plain-terminal `auto --require-auth` prompts when selection is
missing or ambiguous. JSON mode, including `--session=ask --json`, never
prompts; choose the profile explicitly or enroll it in a separate terminal.

An HTTP 403/429 stops the named path rather than attempting another identity
or challenge-solving engine. An expired session is not silently refreshed by
logging in. Browser/storage errors expose generic non-secret diagnostics.
Failure before commit preserves the previous profile; pending/failed browser
state is not accepted as a successful new session.
Cleanup can fail after a successful protected write. That outcome reports
uncertain completion; it does not falsely claim no state was saved or
automatically roll back/retry.

No delete/export/sync operation, background refresh, retention sweep, real
account test or installed-consumer reload is part of this delivery.
Saving a profile and recording its optional scope binding are separate
commits. If binding fails after login, the enrolled profile may still exist;
select its alias explicitly or use `--session=ask --session-scope=LABEL`
after the owner finishes. Do not delete state or repeat login blindly.
