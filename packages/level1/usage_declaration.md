# Usage declaration

## What was run

- practice: 48 incidents
- challenge: 49 incidents
- independent: 32 incidents
- raw_folders: 20 incidents
- tool_exports: 12 incidents
- handover_files: 12 incidents
- nested_exports: 12 incidents
- kit: 12 incidents
- kit_two: 12 incidents
- test_platform: 35 incidents
- Local model: off (deterministic analysis only)
- Model mode requested: rules_only; verification: not requested
- Token counts: none (244)
- Models recorded in usage.json: disabled (244)
- External services contacted: none

## Totals across every incident

| Measure | Total |
|---|---:|
| investigation time, seconds | 757 |
| longest investigation, seconds | 28.6 |
| median investigation, seconds | 2.3 |
| processor time of the worker, seconds | 563 |
| peak memory of the worker, MB | 874 |
| model calls | 0 |
| model calls completed | 0 |
| model calls failed | 0 |
| input tokens | 0 |
| generated tokens | 0 |
| retries | 0 |
| repairs | 0 |
| denials | 0 |
| tool calls | 5266 |

## Tool calls by kind

Every tool is a read through the gateway.

| Tool | Calls |
|---|---:|
| alert.get | 244 |
| asset.get | 468 |
| asset.list | 3 |
| contract.get | 166 |
| data.profile.get | 224 |
| deploy.get | 562 |
| incidents.search | 235 |
| lineage.list | 1273 |
| logs.query | 303 |
| metrics.query | 134 |
| policy.get | 243 |
| quota.get | 165 |
| repo.file_at_revision | 191 |
| runs.list | 501 |
| service_health.list | 199 |
| warehouse.job.get | 121 |
| warehouse.schema.get | 234 |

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
