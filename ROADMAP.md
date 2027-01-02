# Roadmap

What we want to do next, in order. Nothing here is a promise of a date.

## Prove it outside our own tests

- Read one real account of every connector, with its owner's permission, and record what differs from the simulated responses.
- Run a [pilot](docs/enterprise/pilot.md) on incidents that someone else wrote and scored.
- Have someone outside the project test the security.
- Measure vLLM on a graphics card, and Codex with a signed-in account.

## Make it easier to install

- Sign the Windows installer, and sign and notarise the Mac app.
- Try both apps on real computers, with a screen reader and at every display scale.
- Publish signed container images and a Helm chart.

## Explain more

- Follow lineage across several projects.
- Learn a schedule from more than days and hours, such as month ends and public holidays.
- Expand dbt macros and Jinja templates, so that more edits can be tried on made-up rows.
- Explain two unrelated failures in one report.

## What we don't plan

Tracer will not apply changes, restart jobs or write to the systems it reads, even with approval.
