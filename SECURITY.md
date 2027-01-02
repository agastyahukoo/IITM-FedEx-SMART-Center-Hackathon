# Security policy

## Report a vulnerability

Please don't open a public issue. On this repository, choose **Security**, then **Report a vulnerability**. Only the maintainers can read it.

Say which version or commit you used, how you run Tracer (desktop app, Docker or production profile), the steps, and what an attacker gains. Use made-up data. If you found real credentials or personal data, describe them without including them.

We aim to reply within 5 working days, and to fix or explain a confirmed report within 30 days. These are goals of a small team, not a contract. We credit you in the release notes unless you prefer not to be named.

## Supported versions

Fixes go into the latest release and `main`. Older releases don't get separate fixes.

## What we most want to hear about

- a way to make Tracer change, or send a command to, a system it reads
- a record, report or reply of one project that is visible in another
- a secret or personal detail that passes masking into a report, log, model request or notification
- text in a log or file that Tracer, or the model it uses, obeys as an instruction
- an outbound request to a host that is neither a service that is switched on nor an allowed domain
- a decision recorded without a signed-in reviewer
- a way for the page in the desktop app to run a program or read a file

Known limits are listed in the [design](docs/DESIGN.md#9-limits) and the [security page](docs/enterprise/security.md). A missing hardening header or an outdated dependency without a working attack is welcome as a normal issue.

## How Tracer protects your data

- **It only reads.** There is no code that applies a change, and no setting turns one on. A person decides, and the decision is recorded.
- **Only the gateway reads your sources.** It masks secrets and personal details before the investigation or a model sees a record.
- **Outbound requests are refused by default.** Only services that an administrator switches on, and domains an administrator allows, can be reached. Cloud metadata addresses can never be allowed.
- **The model is not trusted.** It can't read a source, raise a confidence grade, change a proposed edit or approve anything, and every statement it makes is checked against the records.
- **Secrets are encrypted or hashed.** Service keys and notification addresses are encrypted at rest. Passwords use Argon2. Sessions and access tokens are stored as hashes.

Nobody outside the project has audited or penetration-tested Tracer yet. Arrange your own review before you connect confidential systems.
