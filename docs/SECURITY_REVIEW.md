# Security review

Scope: the application (`tracer/`), its container and Compose files, the UI, the verification harness and launchers, and their dependencies. Method:
- reading the code at each trust boundary;
- `bandit` (medium and high severity);
- `pip-audit` on the locked runtime dependencies;
- `npm audit` on the UI;
- the existing boundary tests;
- new failing-first tests for every fix.

## Result

No high-severity issue was found in the application. The application's runtime dependencies have no known vulnerabilities. Five issues were fixed, each with a test or a verifier check. On the final release `bandit` reports 0 medium and 0 high findings, `pip-audit` and `npm audit` report 0 known vulnerabilities, and a scan of the release ZIP finds no credentials other than the planted fake canaries that the masking tests use.

| # | Finding | Severity | Status |
|---|---|---|---|
| 1 | Session secret, webhook secret, gateway token and internal token fell back to built-in development values even when the API was reachable beyond 127.0.0.1 (only default passwords were refused). | Medium | Fixed: startup refuses any of them off loopback (`tests/test_auth.py`). |
| 2 | Gateway and model manager always listened on 0.0.0.0. Inside Compose they sit on internal networks; started directly on a host, they were reachable from the LAN. | Medium | Fixed: both default to 127.0.0.1; `compose.yaml` opts in on its internal networks (`tests/test_settings.py`). |
| 3 | API and UI responses carried no browser protections. | Low | Fixed: CSP without inline or evaluated scripts, `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff`, `no-referrer` on every response (`tests/test_api_core.py`). |
| 4 | UI build and test tools (vite 5, vitest 2) had published advisories for their development servers and test runner. | Low (development only; nothing ships in the app image) | Fixed: vite 6.4 and vitest 4.1; `npm audit` reports 0. |
| 5 | The verification harness could print a generated database password in a test traceback. | Low (verifier logs only) | Fixed: short tracebacks, and logs are scrubbed of generated secrets before the privacy check, which then scans every result file. |

## What was checked and holds

- **Read-only boundary.**
  - Only the gateway reads sources, through a closed catalogue of read capabilities, with scope checks before any access.
  - Symlinks, archives, oversize files, bad encodings and files named like answer keys are refused (`tests/test_gateway.py`).
  - Source folders are mounted read-only.
  - The verifier fingerprints every evidence input before and after the run.
- **Database roles.** Each service has its own role and network.
  - The worker cannot write evidence or reviews.
  - The gateway cannot touch packages.
  - Packages are immutable.
  - There is one terminal decision per revision (`tests/test_db_roles.py`).
- **Authentication.**
  - Argon2 password hashes and strict, HttpOnly session cookies.
  - CSRF tokens on every state change.
  - Per-user and per-address sign-in limits, idle timeout, default passwords refused off loopback.
  - Stale fingerprints (409) and duplicate decisions (idempotency key) are rejected (`tests/test_review_flows.py`).
- **Signed alerts.** HMAC-SHA256 over timestamp and body, constant-time comparison, a five-minute window, a size limit, and deduplication by source event id.
- **Injection.**
  - SQL uses bound parameters. The one formatted statement sets role passwords from operator configuration during migration.
  - HTML reports autoescape.
  - The UI inserts no data as HTML; its only `dangerouslySetInnerHTML` renders bundled vendor logo SVGs.
  - Incident text is sanitised and flagged in the gateway and never becomes an instruction (`tests/test_injection.py`, `tests/test_review4.py`).
- **Secrets and personal data.** Credentials, cookies, tokens and personal values are masked in evidence, packages, reports, traces and logs (`tests/test_privacy.py`). The verifier fails if a raw canary or a generated secret appears in any result file.
- **Model.**
  - Local only, at a pinned digest, with no tools and no credentials.
  - Its output is validated before use; it can only lower a grade, and its assertions cannot prove themselves.
  - Ollama reaches the internet only through an allowlisting proxy in the production Compose file.
- **Containers.** The application image runs as an unprivileged user. The verifier publishes no ports. Inside the verifier, the stack services run as a separate unprivileged user that cannot read the answer files.

## Residual risks

- Compose still supplies development defaults when no `.env` exists. They are refused off loopback (finding 1), and the services that use them sit on internal networks; set real values before exposing the API.
- Cookies are not marked `Secure` by default because the API is served over plain HTTP on loopback; set `TRACER_SECURE_COOKIES=true` behind TLS.
- The verifier container runs its harness as root inside a disposable container so it can start its own database. It has no published ports and only the results folder is mounted from the host.
- The narrator grounding check is lexical (see `docs/DESIGN.md`, Limits).
- Bandit's remaining low findings are `assert` statements and `subprocess` use in migrations and tooling; none reach request handling.
