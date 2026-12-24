# Attribution

## What is original and what is reused

| Original to this project | Reused, as published |
| --- | --- |
| The investigation method: mechanisms made of observations, and the rules that support, weaken or reject them (`playbooks/`, `tracer/worker/`) | LangGraph runs the stages and saves their state |
| The grade rules, the claim checks and the evidence IDs that every statement cites | Pydantic and JSON Schema define and check the package |
| The matching of changes to failures by resource, identity, operation, direction and time | sqlglot parses SQL; NetworkX walks the lineage graph |
| The importer that reads unfamiliar files by what their columns mean (`tracer/ingest/`) | the standard library and PyYAML open the files |
| The read-only gateway with its closed list of capabilities, and the scheduled check (`tracer/gateway/`) | FastAPI, SQLAlchemy and PostgreSQL serve and store |
| Rules for masking credentials and for setting instructions aside | Presidio, spaCy and detect-secrets find personal data and known secret formats |
| The prompts, the four limited model roles and the checks on their answers | Qwen3, served by Ollama, without fine-tuning |
| The test platform that can be broken, all test incidents and all evaluation code (`testplatform/`, `eval/`) | SQLite runs the platform's SQL |
| The review page | React, Radix UI and Lucide icons |

Claude Code assisted with the original code, tests, documents, slides and demo video. OpenAI Codex assisted with the subsequent review, regression tests, source changes and packaging. Neither development tool is called by Tracer at runtime.

## Libraries

The libraries below are installed at the versions in `uv.lock`. All are permissive except psycopg (LGPL-3.0, unmodified, dynamically imported). The licence test in `tests/test_licences.py` runs in CI.

## Model

| Item | Value |
| --- | --- |
| Model | Qwen3 8B, 4-bit quantised (`qwen3:8b-q4_K_M`) |
| Source | Alibaba Cloud, distributed through the Ollama library |
| Licence | Apache-2.0 |
| Serving | Ollama (MIT), run locally; no data leaves the host |
| Pin | The digest is set in `TRACER_MODEL__DIGEST`; the worker refuses to start on a mismatch |
| Contingency model | Qwen3 4B, 4-bit quantised (`qwen3:4b-q4_K_M`), Apache-2.0, chosen by measured capacity when the 8B model cannot answer its slowest role in time |
| Verifier pins | registry manifest digests `sha256:b3d9ba7c…48e7` (8B) and `sha256:2506fc96…6ce9` (4B), in `eval/capacity.py`; Ollama image `ollama/ollama:0.40.25` pinned by digest in `compose.verify.yaml` |

## Verification image

`docker/verifier/Dockerfile` builds a separate image for the one-click verifier from `mcr.microsoft.com/playwright:v1.63.0-noble` (Apache-2.0; Ubuntu 24.04 with Node and Chromium), pinned by digest, with PostgreSQL 16 from Ubuntu (PostgreSQL Licence) and uv (Apache-2.0 or MIT). Nothing from it is part of the application image.

Other catalogue entries the operator may download: Qwen3 (Apache-2.0), DeepSeek-R1 distills (MIT), Llama 3.x (Llama Community Licence), Gemma 3 (Gemma Terms of Use), Phi (MIT) and Mistral (Apache-2.0). Each entry's licence is listed in `config/model_catalog.toml`; nothing is bundled.

## Python libraries

| Library | Version | Licence |
| --- | --- | --- |
| alembic | 1.20.1 | MIT |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| argon2-cffi | 25.1.0 | MIT |
| argon2-cffi-bindings | 26.2.0 | MIT |
| ast_serialize | 0.13.1 | MIT |
| attrs | 26.1.0 | MIT |
| blis | 1.3.4 | BSD; BSD License |
| catalogue | 2.0.10 | MIT; MIT License |
| certifi | 2026.11.20 | MPL-2.0; Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.1.1 | MIT-0 |
| charset-normalizer | 3.5.3 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| cloudpathlib | 0.26.0 | MIT License |
| confection | 1.3.4 | MIT; MIT License |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| cymem | 2.0.16 | MIT; MIT License |
| detect-secrets | 1.5.0 | Apache Software License |
| distro | 1.9.0 | Apache License, Version 2.0; Apache Software License |
| en_core_web_lg | 3.8.0 | MIT |
| fastapi | 0.168.3 | MIT |
| filelock | 4.7.0 | MIT |
| h11 | 0.16.0 | MIT; MIT License |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.18.1 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| httpx2 | 2.18.1 | BSD-3-Clause |
| hypothesis | 6.177.1 | MPL-2.0 |
| idna | 3.22 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| itsdangerous | 2.2.0 | BSD License |
| Jinja2 | 3.1.6 | BSD License |
| jsonpatch | 1.49 | BSD-3-Clause |
| jsonpointer | 3.12 | BSD-3-Clause |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| langchain-core | 1.9.5 | MIT; MIT License |
| langchain-protocol | 0.0.22 | MIT; MIT License |
| langgraph | 1.3.5 | MIT |
| langgraph-checkpoint | 4.4.1 | MIT |
| langgraph-prebuilt | 1.2.0 | MIT |
| langgraph-sdk | 0.4.17 | MIT |
| langsmith | 0.18.0 | MIT |
| librt | 0.17.0 | MIT |
| Mako | 1.4.3 | MIT |
| markdown-it-py | 4.4.0 | MIT License |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| mdurl | 0.1.2 | MIT License |
| meteorjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) |
| murmurhash | 1.0.16 | MIT; MIT License |
| mypy | 2.5.0 | MIT |
| mypy_extensions | 1.2.0 | MIT |
| networkx | 3.7 | BSD-3-Clause |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| ormsgpack | 1.13.1 | Apache-2.0 OR MIT |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pathspec | 1.1.1 | Mozilla Public License 2.0 (MPL 2.0) |
| phonenumbers | 9.0.45 | Apache-2.0 |
| pluggy | 1.7.0 | MIT; MIT License |
| preshed | 3.0.13 | MIT; MIT License |
| presidio_analyzer | 2.2.366 | MIT |
| presidio_anonymizer | 2.2.366 | MIT |
| psycopg | 3.3.10 | LGPL-3.0-only |
| psycopg-binary | 3.3.10 | LGPL-3.0-only |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| Pygments | 2.21.0 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| pytest-asyncio | 1.5.0 | Apache-2.0 |
| python-dotenv | 1.2.4 | BSD-3-Clause |
| python-multipart | 0.0.37 | Apache-2.0 |
| python-ulid | 4.2.0 | MIT |
| PyYAML | 6.0.5 | MIT; MIT License |
| referencing | 0.37.0 | MIT |
| regex | 2026.12.19 | Apache-2.0 AND CNRI-Python |
| requests | 2.34.2 | Apache Software License; Apache-2.0 |
| requests-file | 3.0.1 | Apache 2.0; Apache Software License |
| requests-toolbelt | 1.0.0 | Apache 2.0; Apache Software License |
| respx | 0.23.1 | BSD License; BSD-3-Clause |
| rfc8785 | 0.1.4 | Apache Software License |
| rich | 15.0.0 | MIT; MIT License |
| rpds-py | 2026.9.1 | MIT |
| ruff | 0.17.8 | MIT |
| setuptools | 84.2.1 | MIT |
| shellingham | 1.5.4 | ISC License; ISC License (ISCL) |
| smart_open | 10.0.5 | MIT |
| sniffio | 1.3.1 | Apache Software License; MIT License; MIT OR Apache-2.0 |
| sortedcontainers | 2.4.0 | Apache 2.0; Apache Software License |
| spacy | 3.8.21 | MIT; MIT License |
| spacy-legacy | 3.0.12 | MIT; MIT License |
| spacy-loggers | 1.0.5 | MIT |
| SQLAlchemy | 2.1.10 | MIT |
| sqlglot | 30.41.0 | MIT |
| srsly | 2.5.6 | MIT; MIT License |
| starlette | 1.11.2 | BSD-3-Clause |
| structlog | 26.1.0 | MIT OR Apache-2.0 |
| tenacity | 9.2.1 | Apache-2.0 |
| thinc | 10.0.0 | MIT; MIT License |
| tldextract | 5.4.0 | BSD-3-Clause |
| tqdm | 4.70.2 | MPL-2.0 AND MIT |
| truststore | 0.10.5 | MIT |
| typer | 0.29.5 | MIT |
| types-networkx | 3.7.0.20261218 | Apache-2.0 |
| types-PyYAML | 6.0.12.20261217 | Apache-2.0 |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| urllib3 | 2.8.1 | MIT |
| uuid_utils | 1.3.0 | BSD-3-Clause |
| uvicorn | 0.58.0 | BSD-3-Clause |
| wasabi | 1.1.3 | MIT |
| weasel | 1.1.0 | MIT; MIT License |
| websockets | 17.4 | BSD-3-Clause |
| wrapt | 2.5.2 | BSD-2-Clause |
| xxhash | 4.1.0 | BSD-2-Clause |
| zstandard | 0.26.0 | BSD-3-Clause |

## Front end

React, react-dom (MIT), Radix UI primitives (MIT), lucide-react (ISC), Vite (MIT), TypeScript (Apache-2.0), Vitest (MIT), Playwright (Apache-2.0). Model logos come from `@lobehub/icons-static-svg` 1.107.0 (MIT), bundled into the build; no logo is fetched at run time. Exact versions are in `ui/package-lock.json`. `npm run licences` fails CI if a production dependency lacks a permissive licence.

### Build tools

`npm run design-pages` uses pandoc (GPL-2.0-or-later) as an external command to convert `docs/DESIGN.md` to HTML before Chromium prints it to PDF. Pandoc is installed separately, is never linked or shipped, and is not needed to build or run Tracer.

### Trademarks

Qwen is a trademark of Alibaba Cloud; DeepSeek of DeepSeek; Llama and Meta of Meta Platforms; Gemma and Google of Google LLC; Phi and Microsoft of Microsoft Corporation; Mistral of Mistral AI. The logos are shown only to identify which model a card describes. Their use implies no affiliation with or endorsement by the owners. A model without a known logo is shown with a lettered monogram.

## Data

All incidents are synthetic. They come from `eval/generator`, `eval/challenge`, the seven suites in `eval/blind*` and the test platform in `testplatform/lab`. No third-party dataset is bundled.
