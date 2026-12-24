# Adding a failure class

A class is a playbook file in `playbooks/`. It names mechanisms in general terms and never names a real table, service or pipeline: a CI test fails if any fixture identifier appears in `tracer/`, `prompts/` or `playbooks/`.

1. Copy `playbooks/_template.yaml` to `playbooks/<class>.yaml`.
2. Fill in `routing` with symptom tags. The tags are produced by `routing_tags` in `tracer/worker/stages/investigate.py` from observed facts (for example `failed_task`, `permission_error`, `late_partition`).
3. List the mechanisms. Each has `expected_observations`, the first being the defining one, optional `contradicting_observations`, and optional `corroborating_observations`, which strengthen the case when they hold and count for nothing when they do not. These are fact ids from `tracer/worker/analysis/facts.py`. A new observation needs a new registered fact: a small function that reads evidence already in the book and returns `holds` (true, false or unknown) with the evidence ids it used.
4. List `confirming_checks` and `disconfirming_checks` as gateway capabilities with roles (`input_table`, `producer`, `failing_job`, ...). Roles are resolved from the verified graph. Only capabilities in the closed catalogue can be named.
5. Add a `proposal` block: allowed response types, required fields and safety conditions.
6. Run `make validate-playbooks`, then add a bundle for the class in `eval/generator` and an expected answer under `eval/answers`.

A failure that no mechanism explains stays `other`, with the symptom, the component and the observations that would tell the known mechanisms apart. Two rules keep it there:

- **A mechanism needs an observation of its own.** What only places the failure in time or in the graph (`CONTEXT_FACTS`), says that something was changed (`CHANGE_FACTS`) or describes the form of a message (`FORM_FACTS`) never supports a mechanism by itself. At least one expected or corroborating observation must be about the mechanism, or the class can be listed but never named.
- **The trigger is separate from the cause.** An observation about who or what set the cause off belongs under `trigger_observations`. It is reported with its own standing, and the mechanism stands or falls without it.

Status rules are the same for every class: supported when every expected observation holds and none of the contradicting ones does; rejected when a contradicting observation holds or the defining one is false; weakened when another expected observation is false; unresolved when it cannot be tested.

## When a playbook is enough, and when it is not

A playbook alone is enough when every observation its mechanism needs is already a registered fact. `tests/test_temporary_playbook.py` adds a lease-loss class this way, in a copied playbook folder, with no change to routing or graph code. Such a class can be listed and tested, but its rank cannot rise above the facts it reuses.

Add a fact when the mechanism needs an observation no fact computes, for example "the error says a coordination lease expired". The registry refuses a playbook that names an unregistered observation.

Add an adapter when the evidence is in a format `tracer/ingest` cannot read, or comes from a source the gateway has no capability for. The adapter must record provenance for every record and report the files it skipped.
