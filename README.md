# Tracer

Tracer investigates data incidents and proposes fixes for human review. It never applies changes.

Run **one command** from the repository root. Allow 8 GB RAM, 15 GB disk and internet access for the first build.

| Setup | Command |
|---|---|
| Windows, macOS or Linux without Docker (uv, Node.js 22 with npm, PostgreSQL 16 or 17) | `uv run --frozen --python 3.12 start.py` |
| Windows PowerShell with Docker Desktop | `.\Demo-Tracer.cmd` |
| macOS or Linux with Docker Compose v2 | `bash verify-tracer.sh --demo` |
| Docker and GNU Make with local Qwen3 | `make up CPU=1` |

**Parcel lab** (first three options) — Open [Tracer](http://127.0.0.1:8080) with the terminal credentials. Enter `break rename_field booking-api` at `lab>`. Review the diagnosis and SQL proposal. Enter `quit` to stop.

The lab defaults to rules only. For local AI without Docker, start Ollama with `qwen3:8b-q4_K_M` installed and append `--model` to the first command.

**Evaluate a folder** with `uv run --frozen --python 3.12 start.py --bundle eval/cases/golden_documented`. Replace the path with any [incident bundle](docs/BUNDLE_FORMAT.md). Find JSON, HTML, trace and usage files in `runs/local/`.

[Configuration and limitations](docs/USAGE.md) · [Design](docs/DESIGN.md) · [Evaluation](docs/EVALUATION_REPORT.md)
