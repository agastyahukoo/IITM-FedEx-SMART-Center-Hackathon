# Tracer

Tracer investigates data pipeline failures and gives you an evidence-backed report. You review the suggested fix before anyone acts on it.

## Try the demo

Install [uv](https://docs.astral.sh/uv/), Node.js 22, and PostgreSQL 16 or 17. From this folder, run:

```bash
uv run --frozen --python 3.12 start.py
```

1. Open [Tracer](http://127.0.0.1:8080) and sign in with the credentials printed in your terminal.
2. Choose **Run a recorded case** and start **Renamed field with an agreed meaning**. The result takes a few seconds.
3. To see Tracer notice a failure by itself, type `break rename_field booking-api` at the `lab>` prompt, then open the new incident.
4. In the incident, open **Change**, then **Code**, to read the whole file, edit the suggested fix and test your version on made-up rows.
5. Download any reports you want to keep, then type `quit` to stop the demo.

## How it works

1. **Notice.** An alert arrives, or Tracer sees a run fail or arrive late.
2. **Collect.** It reads logs, runs, schemas, deployments and code through a read-only gateway.
3. **Explain.** Fixed rules test each possible cause against those records and drop the ones that don't fit. An AI model, if you use one, helps choose what to read next and adds risks to the advice.
4. **Suggest.** It proposes a small edit only when the records support one, and tries it on made-up rows first. Otherwise it says what is missing.
5. **Decide.** You approve, reject or ask for more. Tracer records the decision and changes nothing itself.

## Use your own exports

```bash
uv run --frozen --python 3.12 start.py --bundle path/to/exports
```

Reports go to `runs/local/`. See the [Guide](docs/GUIDE.md) for Docker, supported formats, and local models, and the [Design](docs/DESIGN.md) for how an investigation works. To install it for an organisation, start with [Running Tracer in an organisation](docs/enterprise/README.md).

## Other ways to start

| Where | Command |
| --- | --- |
| Windows, as an installed app | [Tracer for Windows](desktop/app/README.md) |
| Windows demo | `.\Demo-Tracer.cmd` |
| Linux or macOS demo | `bash verify-tracer.sh --demo` |
| Docker without a graphics card | `make up CPU=1` |
