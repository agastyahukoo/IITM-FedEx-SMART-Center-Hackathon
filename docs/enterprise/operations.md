# Operations

## Watch the service

| Address | Shows |
| --- | --- |
| `/api/v1/healthz` | the process answers |
| `/api/v1/readyz` | the database answers and has the right schema |
| `/api/v1/operations?hours=24` | queue, runs, failures, model and source use, for administrators |
| `/api/v1/metrics` | the same in Prometheus format. Needs the token in `secrets/metrics_token` and is not served by the ingress, so the collector must join the `front` network |

| Alert when | Likely reason | First step |
| --- | --- | --- |
| `tracer_queue_oldest_seconds` above 300 | too few workers, or none | check the worker logs, raise the number of workers |
| `tracer_runs_stalled` above 0 for 5 minutes | a worker died and no other took over | restart the workers. Runs resume from their last step |
| `tracer_window_runs_degraded` rises | the model or a source is down | open one report and read its limits |
| `tracer_window_runs_failed` above 0 | see the run's error | open the incident as an operator |
| `tracer_window_source_retries` rises | a provider limits or refuses requests | check the provider status and the credential |

## Limits

| Limit | Default | Setting |
| --- | --- | --- |
| Runs at once per worker | 2 | `WORKER_SLOTS` |
| Runs at once per project | 2 | `RUNS_PER_PROJECT` |
| Model requests at once per worker | 1 | `MODEL_CALLS_AT_ONCE` |
| Memory of the model server | 16 GB | `MODEL_MEMORY` |
| Reads at once per investigation | 8 | `READS_AT_ONCE` |
| Attempts before a run is given up | 5 | `TRACER_WORKER__MAX_CLAIMS` |
| One snapshot | 2,000 files, 50 MB | `TRACER_LIVE__MAX_FILES`, `TRACER_LIVE__MAX_BYTES` |

Add workers with `--scale worker=3`. Raise `RUNS_PER_PROJECT` too if one project has most of the incidents.

## Measured load

Measured on 28 December 2026 with `make load` on one machine with four cores of an Intel Xeon at 2.10 GHz and 15.7 GB of memory. The incidents were synthetic, the services ran as processes and the model was off.

| Test | All reports ready | Reports a minute | Longest queue | Wait, median and 95th | Run, median and 95th |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 alert | 2.8 s | – | 1 | 0.4 s, 0.4 s | 2.3 s, 2.3 s |
| 10 alerts, one worker with one slot | 18.1 s | 33 | 9 | 8.4 s, 15.2 s | 1.7 s, 2.0 s |
| 10 alerts, three workers with two slots | 9.4 s | 64 | 10 | 0.3 s, 5.7 s | 5.3 s, 5.5 s |
| 50 alerts, three workers with two slots | 49.5 s | 61 | 44 | 22.9 s, 40.5 s | 5.8 s, 6.4 s |

An investigation made 28 source calls. Peak memory was 880 MB for the API, 854 MB for the gateway and 241 MB for a worker. Four cores were busy at three workers, so more workers on the same machine would not help.

| Fault, with 10 alerts waiting | Result |
| --- | --- |
| Every alert delivered five times | 10 incidents, no duplicates |
| A worker killed | all 10 finished 15 s later, 2 resumed from their last step |
| Gateway restarted | all 10 finished, no wrong diagnosis |
| Database away for 5 seconds | all 10 finished 17 s later |
| Model unreachable | 10 reports, each marked as degraded |

No test lost an incident, published twice or showed one project's data in another's report. The worker test used a 12 second lease. With the default of 90 seconds, another worker takes over later.

### With the model

By default the model is asked only where the rules leave something open. Measured on 2 January 2027 on a machine with four cores and no graphics card, with Qwen3 4B on llama.cpp at 5 tokens a second:

| Incident | Time | What the model did |
| --- | ---: | --- |
| the rules found the cause | 4 s | it was not asked |
| no cause in the records, a failing service | 2 min | suggested three leads. One held: the service had refused requests as too frequent. Two were discarded because the records did not support them |
| no cause in the records, a failed row count | 1 min 44 s | suggested leads. All were discarded |

Three incidents say nothing about how often a lead is right. They show that most runs no longer wait for the model, and that a small model guesses, which is why its words are checked. The setting is `use` under `[model]` in `config/tracer.toml`. With `full`, the model takes part in every step, as in the measurements below.

Those were made on the machine above, without a graphics card, on six frozen incidents run one after another with `python -m eval.run_final --model`:

| Measure | Rules only | With Qwen3 8B |
| --- | ---: | ---: |
| Median time for one incident | 2 s | 4 min 31 s |
| Longest | 3 s | 6 min 43 s |
| Model calls, and calls that failed | – | 22, 1 |
| Tokens for one incident, on average | – | 7,900 |
| Correct outcome | 6 of 6 | 6 of 6 |

The model changed no verdict, cause or confidence grade in these six incidents. It chose checks, added risks and wrote the summary. Six incidents are too few to say whether it helps. At this speed one model slot handles about 13 incidents an hour, so on this hardware keep the default, or use the rules alone.

A second measurement ran three of the frozen incidents three times each, in pairs with and without the model, using `python -m eval.compare_frozen`. Nothing else ran on the machine.

| Incident | Rules only | With the model, first run | Repeats | Conclusion or advice changed |
| --- | ---: | ---: | ---: | --- |
| `f01`, renamed field | 3 s | 6 min 49 s | 112 s, 106 s | no |
| `f17`, uncertain permission | 2 s | 3 min 47 s | 64 s, 40 s | no |
| `b04`, unexplained failure | 2 s | 2 min 54 s | 39 s, 35 s | no |

All 30 calls finished. Repeats are faster because the model server had already read most of the same text, so plan with the first run. In all nine runs the model only changed the order of the checks. In `f01` that reached the decisive record one read sooner, after 30 reads instead of 31, and read one more deployment record, which did not change the report's conclusion. In the other two incidents it saved no reads. These runs give no evidence that the model improves a diagnosis. The command writes every package, call, selected check and difference to its output folder, so the same comparison can be repeated on faster hardware.

In the first measurement the model server grew to 12.7 GB of memory, and the operating system stopped it once. Ollama started it again, the rules replaced the one lost step and the report said so. `MODEL_MEMORY` limits the server to 16 GB by default, so that it cannot take memory from the other services.

## Cost

Tracer calls no paid service. A run costs machine time, plus the API quota of the sources it reads. At the measured rate one 4-core machine handles about 60 reports a minute without the model and about 13 an hour with a model that takes part in every step on a CPU, so the machine's fixed price dominates. Divide it by your number of incidents for a cost per incident. BigQuery job listing and Cloud Logging reads count against your quotas.

## Service objectives

These are proposals to agree with the first customer. They are not commitments, and nothing has been measured in production.

| Objective | Proposed target | Measured by |
| --- | --- | --- |
| Reports ready within 5 minutes of the alert | 95% in a month | queue wait plus run time |
| Alerts that end in a report or a named failure | 100% | accepted alerts against finished runs |
| API available | 99.5% in a month | `readyz` from outside |
| Recovery point and recovery time | 24 hours and 4 hours | backup age, quarterly rehearsal |

## When something goes wrong

| Situation | Do this |
| --- | --- |
| A record of one project appears in another | Stop the ingress. Keep the database and logs. Export the audit trail, tell the owners of both projects and do not restart until the cause is fixed |
| A credential may have leaked | Revoke it at the provider first, then [rotate it](security.md#rotate-a-secret). Check the provider's audit log for its use |
| An account is misused | Disable it. Its sessions end at once. Review its decisions in the incident history |
| A report is confidently wrong | Reject it with a comment, keep its snapshot with a legal hold and report the case. Do not act on similar reports until it is explained |
| The database is damaged | Stop the services and [restore](records.md#restore) |
| The model misbehaves | Set `MODEL_ENABLED=false` and restart the workers. Investigations go on with the rules |

Write down when it started, who decided what, and which reports were affected.

## Who owns what

Name a person for each before going live.

| Role | Responsible for |
| --- | --- |
| Service owner | service objectives, upgrades, incident response |
| Platform operator | host, disk encryption, certificates, backups, restore rehearsals |
| Security owner | secrets, scans, outbound destinations, access reviews every quarter |
| Project owner | members of the project, the sources it exposes, retention and holds |
| Source owner | the read-only identity and its approval |
| Reviewer | decisions on reports and any change made outside Tracer |
