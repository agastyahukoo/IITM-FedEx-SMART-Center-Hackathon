# Usage declaration

> Recorded on the earlier source build. These ten model-assisted examples are retained for reproducibility and were not regenerated during the final deterministic checks.

## What was run

- practice: 1 incident
- raw_folders: 2 incidents
- kit: 1 incident
- kit_two: 1 incident
- test_platform: 5 incidents
- Local model: on
- Model mode requested: model; verification: passed
- Token counts: reported (10)
- Models recorded in usage.json: qwen3:4b-q4_K_M (10)
- External services contacted: none

## Totals across every incident

| Measure | Total |
|---|---:|
| investigation time, seconds | 1453 |
| longest investigation, seconds | 237.7 |
| median investigation, seconds | 163.0 |
| processor time of the worker, seconds | 21 |
| peak memory of the worker, MB | 868 |
| model calls | 36 |
| model calls completed | 36 |
| model calls failed | 0 |
| input tokens | 66949 |
| generated tokens | 4101 |
| retries | 0 |
| repairs | 0 |
| denials | 0 |
| tool calls | 230 |

## Tool calls by kind

Every tool is a read through the gateway.

| Tool | Calls |
|---|---:|
| alert.get | 10 |
| asset.get | 20 |
| contract.get | 5 |
| data.profile.get | 11 |
| deploy.get | 22 |
| incidents.search | 10 |
| lineage.list | 58 |
| logs.query | 14 |
| metrics.query | 5 |
| policy.get | 10 |
| quota.get | 5 |
| repo.file_at_revision | 6 |
| runs.list | 29 |
| service_health.list | 6 |
| warehouse.job.get | 5 |
| warehouse.schema.get | 14 |

## Models and tools in the product

| Part | Version | Role |
|---|---|---|
| Qwen3 8B, 4-bit (`qwen3:8b-q4_K_M`), or Qwen3 4B without a GPU (`qwen3:4b-q4_K_M`) | digest in each package | optional language model, on this machine |
| Ollama | 0.40.25 | serves the model |
| LangGraph | 1.3.5 | runs the stages |
| Presidio | 2.2.366 | finds personal data |
| spaCy with en_core_web_lg | 3.8.21 | names and places for Presidio |
| detect-secrets | 1.5.0 | finds credentials |
| sqlglot | 30.41.0 | parses SQL |
| NetworkX | 3.7 | walks the lineage graph |
| PostgreSQL | 16 or 17 | stores runs, evidence and packages |

No hosted model, paid service or cloud account is used. The main libraries and their licences are in
`docs/GUIDE.md`. That file also names the tools used to build the project.

## How the model is used

Tracer can call a local open-weight model through Ollama on the reviewer's own machine, in four
roles. The planner orders the checks the rules already permit. The diagnostician writes claims from
the selected facts. The adviser may add risks and checks to the proposed response, whose action the
rules fix. The narrator summarises validated claims. Every claim must cite evidence the gateway
returned. The model may lower a grade, only for a stated doubt grounded in a cited record, and never
raise one. With the model off, rules produce every result. Each package records the model name,
digest, prompt hashes, seed and sampling under `run_declaration`, and each role's status under
`ai_contribution`. No incident data leaves the machine and no hosted model is called.

## Human control

Every run ends at an approval package. Tracer has read-only access to sources and cannot apply a
recommendation; a named reviewer records each decision.
