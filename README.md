# Tracer

When a data pipeline breaks, Tracer works out what failed first, why it failed and what to change. It then hands you a report to approve or reject. It only reads your data and never changes anything on its own.

## Get started

You need [uv](https://docs.astral.sh/uv/), Node.js 22 and PostgreSQL 16 or 17, plus about 8 GB of RAM and 15 GB of disk space.

**1. Start the app.** Run this from the project folder:

```bash
uv run --frozen --python 3.12 start.py
```

The first run takes a while because it downloads everything it needs. You don't have to set up a database. Run it as a normal user, not as root.

**2. Open it.** Go to http://127.0.0.1:8080 and sign in with the username and password shown in your terminal.

**3. Break something.** The app starts with a small, healthy parcel delivery system. At the `lab>` prompt in your terminal, type:

```text
break rename_field booking-api
```

This renames a field that a later step still depends on.

**4. See what Tracer found.** An incident appears in the browser within a few seconds. Open it to see what broke, the evidence and the suggested fix, then approve it, reject it or ask for more investigation.

**5. Stop the app.** Type `quit` at the `lab>` prompt. This also deletes the temporary database, so download any reports you want first.

## Prefer Docker?

Start Docker, then run one of these instead. The other steps stay the same.

On Windows:

```powershell
.\Demo-Tracer.cmd
```

On macOS or Linux:

```bash
bash verify-tracer.sh --demo
```

## Try it on your own incident

Put your logs, run history and other exports in a folder, then run:

```bash
uv run --frozen --python 3.12 start.py --bundle path/to/folder
```

The report is saved in `runs/local/`. To see an example first, use `eval/cases/golden_documented` as the folder.

## Use a local AI model

Tracer runs on rules alone by default. To add a model that runs on your own machine, install [Ollama](https://ollama.com), then run:

```bash
ollama pull qwen3:8b-q4_K_M
```

```bash
uv run --frozen --python 3.12 start.py --model
```

If you have Docker and Make, `make up CPU=1` starts the full app with a smaller model. Sign in with `reviewer` / `change-me-now`.

## If something goes wrong

- **It can't find PostgreSQL:** set `PG_BIN` to the PostgreSQL `bin` folder.
- **A port is in use:** free ports 8080 and 8081.
- **The model is slow:** leave out `--model`. The rules still produce a full report.

## Good to know

Tracer reads exported files and does not connect to a live cloud project yet. All the sample data is made up.

## Read more

- [Guide](docs/GUIDE.md): file formats, reports, settings and credits
- [Design](docs/DESIGN.md): how it works, how it stays safe and how well it does
