# Tracer roadmap

The priority for the IITM–FedEx SMART Center final is to prevent a correct diagnosis from leading to the wrong change. A reviewer should be able to trace a proposed fix to the deployed revision, see who else it affects and identify the evidence that would make Tracer withdraw it.

| Day | Deliverable | Verification |
| --- | --- | --- |
| 1 | Target selection, minimal changes and evidence checks | Write regression cases |
| 2 | Incident grouping and competing causes | Backend checkpoint |
| 3 | Challenge this fix | Prepare paired evidence cases |
| 4 | Reviewer workflow and exports | Integration checkpoint |
| 5 | Held-out evaluation and live demo | Release checkpoint |

The investigation stays read-only. Approval records a decision and ends the workflow. All numerical targets below are internal engineering goals.

## Challenge this fix

The judge sees a report that says a reader still expects a removed field. Tracer recommends a precise SQL alias that preserves the output contract. The judge selects **Exclude the replacement contract** inside a clearly marked hypothetical view. The failed job, schema change and deployed reader are still documented. The equivalence of the new field is now unknown. The recommendation disappears from the hypothetical view, and Tracer names exactly which contract is missing. Excluding an unrelated deployment instead should leave the recommendation unchanged.

The existing SQL and contract checks establish whether an edit preserves the expected output. The new view shows how that conclusion depends on each source. It cannot establish that a production repair will work.

### Implementation contract

1. **Use one decision function.** Extract pure, deterministic predicates from existing fact checks, the claim validator and recommendation safeguards. Supply sanitized records, a frozen cutoff, verified identities, policy version and the original candidate. Return a decision with an explanation. Never write a second set of presentation-only rules. The same predicates must authorize the real proposal.
2. **Represent the premises explicitly.** Each condition has an ID, plain-language question, result (supported, contradicted, unknown or inapplicable), evidence references, any conflicting references and a precise missing request. Support AND across required facts and OR across independently sufficient sources. Separate proof of a failed reader from proof that a replacement field has the same meaning. Distinguish an unknown safety precondition from an observed failure.
3. **Choose up to three source groups.** Include the source most important for a safe change, one important for the diagnosis, and an independent control when available. Group duplicates and derived copies by provenance, using underlying record identities. Recompute derived facts when an input disappears. Never carry over cached facts, original model assertions, inferred file paths or role bindings that depended on removed sources. A conflicting record must remain visible unless explicitly excluded in that scenario.
4. **Reassess a fixed claim and candidate.** Evaluate on the complete snapshot first. If the full-input result cannot reproduce the published decision, report the sensitivity analysis as unavailable. Then exclude each group on a private, immutable view and rebuild the relevant inputs. Distinguish “cause remains supported”, “cause needs evidence” and “outside analysis scope”. Separately return “proposal still supported”, “withhold”, or “cannot assess”. Re-evaluate every affected predicate. Never create a new recommendation, raise the official confidence or promote a withheld fix by removing a contradiction.
5. **Keep the cost bounded.** Use no extra model, network, database or gateway reads during hypothetical calculation. Use the sanitized evidence already collected in the run. Limit work to three scenarios plus baseline. Respect the existing time reserve, bound graph traversal, and return an explicit unavailable result on timeout or incomplete provenance. Compute once before final packaging and record runtime and reason codes. The reviewer switches among saved results locally, with no repeated investigation.
6. **Keep the scope honest.** Start with documented schema replacements. Add configuration regressions only after the first path is sound. For an unsupported mechanism preserve the normal guarded review and say which comparison is unavailable. Never show a green “safe” label for an unsupported case. Do not execute SQL, patches or imported code, even in a sandbox. FAQ Q58 permits separate test-harness faults only.
7. **Preserve decision integrity.** Add a versioned, optional package field for the assessment, with scenario IDs, affected premises, excluded origin references, remaining supporting IDs, changed decision, next required evidence, and limitations. Include the saved results in the package fingerprint and final privacy screen. Old packages must still render. Keep the original decision and the hypothetical separate in the UI, HTML, Markdown and JSON. No review controls inside a hypothetical. A request for real evidence uses the existing authenticated request-more flow on the original revision.

### Behavior to demonstrate

| Scenario | Diagnosis | Change decision | Reviewer sees |
|---|---|---|---|
| Verified old and new contracts, failing run, deployed reader and isolated rewrite | Reader references a removed field | Propose a minimal alias when all conditions hold | Exact revision, diff, unchanged output name, citations and residual risks |
| Exclude the only contract that establishes identical meaning | Same cause if the run, schema and reader still prove it | Withhold | Which type, unit, scale, currency if relevant, or null policy lacks proof |
| Exclude unrelated deployment noise | Same | Same | Evidence that the decision did not depend on the distracting event |
| Exclude the only deployed reader evidence | Specific reader claim loses support unless independently proven | Withhold patch | Exact unresolved file or deployed version, plus narrower facts still supported |
| Two independent contracts each establish equivalence, remove one | Same | Same if the other still covers every requirement | Surviving independent proof |
| Same contract exported twice, remove its origin | Same if independently supported | Withhold if there is no other proof | Both copies and dependent facts excluded together |
| Real input has a different unit or conflicting authoritative contracts | Failure can still be established | Withhold | Explicit disagreement and the owner record needed to resolve it |

A judge should be able to choose an unrelated record without changing the answer. A feature where every click reduces confidence will look scripted. Use generated IDs, resource names, field names and alternate orderings. The scenario selector must be derived from evidence dependencies.

## Day 1 · Enforce proposal safeguards

**Work in** `tracer/domain/reasoning.py`, `tracer/playbooks/{schema,registry}.py`, `tracer/worker/{validator,grading}.py`, `tracer/worker/stages/{recommend,safeguards,prepare}.py`, and `tracer/worker/analysis/{facts_changes,patch}.py`.

- Add a typed, versioned decision result for recommendation eligibility. Capture required conditions, reasons for withholding, evidence links and change scope. Treat an executable-looking diff as advisory text only. Keep wait, escalate, collect evidence, monitor and no incident valid outcomes. Preserve Level 1's no-proposal path.
- Turn playbook proposal declarations into active checks. Inventory existing conditions once, map their names to typed validators, reject unknown names at load, and resolve the policy for the leading mechanism. Preserve generic fallback. A mandatory field that cannot be grounded must trigger a named gap. Never invent an owner to satisfy a policy. Distinguish evidence needed to issue advice from human prerequisites before any future implementation.
- Replace the setting-name lookup in `with_file` with a uniquely matched deployment identity and resource. Require consistent environment, repository, revision, key, time and file wherever relevant. Preserve an evidenced resource-only response if the file cannot be identified. Do not attach paths from another deployment.
- Make absence of a failure line unknown. Require a uniquely relevant file, complete contiguous source span, reliable deployed revision, and causal evidence for the selected edit. Refuse unrelated inverse hunks. Where independent edits cannot be separated, recommend a targeted owner review with missing evidence. Never default to blindly restoring a failing release.
- Validate nested change citations, links to claim IDs, derived inputs and supporting excerpts. Bind each value to its supporting record. Keep opposing evidence separate. Ensure all necessary premises have support without requiring redundant duplicates. Apply the same checks after model refinement and privacy screening. A withheld recommendation must lose its diff, before/after text and any residual imperative telling the reviewer to make the edit.
- Add a shared privacy boundary before trace persistence. Use structured event fields, sanitize any free text, and avoid recording raw rejected model proposals, credential-like text or sensitive error bodies. Retain useful rejection categories and safe references. Preserve evidence flags.
- Repair the assertion in `tests/test_temporary_playbook.py:84` with the real status enum and assert absence of a proposed change. Add cases for a wrong setting match, a missing line, two unrelated hunks, a missing nested citation, a quote present only in counterevidence, a rejected planner output containing synthetic sensitive text and a declared policy violation.

**Done when** a false precise edit turns into a specific request for evidence, while the verified rename still produces a minimal diff. Write tests today and run them with Day 2.

## Day 2 · Investigate unfamiliar incidents

**Work in** `tracer/worker/stages/{observe,investigate,diagnose}.py`, `tracer/worker/analysis/{grouping,traversal}.py`, `tracer/worker/{hypotheses,checks,grading}.py`, `tracer/model/schemas.py`, `eval/challenge/score.py`.

- Populate run and partition identities from verified records. Namespace by environment and asset or source scope. A date alone or common healthy ancestor is weak context. Require evidence of a shared failed execution or propagation. Use deterministic graph grouping with explicit conflicts, bounded windows and permutation tests. Prevent a weak bridge joining two independent failures.
- Preserve multiple truly independent supported causes. Distinguish a competing explanation from a more specific version of the same mechanism. If mutually exclusive rivals remain, identify the read that separates them, use the existing budget, cap confidence and withhold incompatible edits. Keep one primary failure for existing API compatibility and disclose any unresolved second issue.
- Bind planner suggestions to actual candidate keys including permitted resource, capability, revision and parameters. Record selected, executed, returned, cited or skipped with reason. Reuse the existing planner call. Let existing rule ranking take over safely on timeout or invalid output. A no-model run must say so explicitly. Keep held-out labels outside the investigation process.
- Extend the scorer beyond recommendation status. Compare expected target identity, permitted response, forbidden collateral edits, evidence coverage, required controls, abstention, and false merges. Accept multiple equivalent safe answers. Keep no-action and insufficient-evidence cases separate from successful repairs.
- Author the final held-out cases now with an independent teammate if available. Otherwise create a deterministic generator and separate oracle, freeze case definitions and seeds, and reserve them for Day 5. Do not tune on final cases. Keep answer keys outside mounted evidence. Reuse existing suites for development.

**Checkpoint 1 of 3** · One focused backend run against a disposable test database. Group the new tests with `tests/test_{temporary_playbook,grounded_diagnosis,investigate,recommendations,advice_contract,change_match,injection,review_flows}.py` and playbook validation. Use the repository's supported test configuration. Check the failing assertion actually fails on a fabricated bad proposal. Record counts and fix failing cases only. Stop expanding test scope once this batch passes.

## Day 3 · Implement Challenge this fix

**Work in** `tracer/worker/analysis/{equivalence,rewrite,patch}.py`, the new pure eligibility module, `tracer/worker/book.py`, `tracer/domain/package.py`, `tracer/worker/stages/prepare.py`, the trace schema and package schema generation path.

- Use the implementation contract above. First deliver a complete vertical slice for the contract-backed SQL rename. Reuse the existing semantic comparison and SQLGlot checks. Preserve output names and order. Explicitly disclose assumptions about SQL dialect, partial files, templates, older partitions and downstream contracts.
- Build a fresh filtered evidence view for each exclusion. Use dependency closure to invalidate affected derived inputs and recompute any alternative support. Keep stable evidence IDs for the surviving records. Add the independent-source and duplicated-source cases from the table. Ensure the baseline package has the same substantive result with the feature disabled.
- Record which check changed, which supporting sources remain, and the minimum evidence request. A scenario delta should be explainable in two sentences. Add a local timing field and a trace event with IDs only. Include an explicit “analysis unavailable” state. Never allow missing optional analysis to bypass mandatory proposal checks.
- If time remains, reuse the same machinery for config rollback. Removing the only previous-value record must withdraw an exact reversal even if the original failure is still well established. Avoid supporting a second class through hand-written demo branches.

**Done when** deterministic tests can distinguish a decisive source, a duplicate source and a distraction, with zero new external reads or model calls. Queue these tests for Checkpoint 2.

## Day 4 · Turn the package into an engineer's decision

**Work in** `ui/src/App.tsx`, `ui/src/review/`, `ui/src/api.ts`, `tracer/api/routes_packages.py`, `tracer/exports/`, `tracer/worker/stages/{specifics,specifics_cause,safeguards}.py`, `ui/e2e/`.

1. **First screen.** Lead with the failing component, business consequence, exact cause, proposed response or withholding reason. Put cause confidence and advice confidence side by side. Show the strongest objection, first safety blocker and one link to the decisive record. Keep the existing detailed tabs, accessible evidence drawer and UTC timeline. Avoid placing a long diff above the decision summary.
2. **One interaction.** Add a keyboard-accessible “Challenge this fix” panel with original and hypothetical decisions side by side, clearly labeled. Explain the changed premise, cite remaining support, and offer “Return to original”. No hypothetical can be approved, exported as official, or used to alter incident history. Display a precise reason if the comparison is unsupported.
3. **Action-specific safety.** Keep typed conditions, risks, observable checks, expected values or bounds, stop criteria and rollback alongside the proposed action. Separate who is hurt by the incident from healthy consumers exposed to the proposed change. Start proposed impact at the actual target, traverse verified dependencies, mark unknowns, rank critical consumers first and show truncation counts. Never fabricate thresholds, financial impact or recovery times.
4. **Review integrity.** Derive the decision subject on the server from the fingerprinted revision. Distinguish an accepted assessment, a recommendation approval and a request for evidence across the UI, exports and history. Preserve terminal, reviewer-only, stale-revision and CSRF controls. Replays must match reviewer and normalized request semantics. Reject a different question under the same key. Keep approval separate from confirmed resolution. Explain whether a follow-up revisited the original snapshot or received new evidence. Preserve the parent and show the delta.
5. **Export parity.** Add the same proposal, decision subject, challenge summary, safety blockers and citations to HTML, Markdown and JSON. Maintain old-package compatibility. Verify links and escaping. An engineer should reach the decisive source in one click from the summary. Include the trace and usage links.

| Action family | Required decision detail | Example of a meaningful stop or fallback |
|---|---|---|
| Schema or SQL | Revision, field meaning, output contract, transformed grain and aggregate invariants | Withhold if units differ or null behavior is unknown. Keep last verified output marked stale. |
| Config or dependency | Prior healthy value and exact scoped resource, compatibility and healthy consumers | Stop on drift or a shared dependency conflict. Name a verified compatible fallback or escalate. |
| Access | Identity, specific operation, resource, intent, least privilege and unwanted additional grants | Escalate an intentional removal or unclear scope. Do not recommend broad access. |
| API, provider or pipeline | Retry horizon, quota or provider condition, idempotency and partial writes | Stop on existing partial output. Escalate when recheck conditions expire. |
| Data quality or code | Isolated batch or hunk, key uniqueness, expected grain, downstream totals and regression example | Retain a verified prior artifact and avoid replay until reconciliation can be justified. |

**Checkpoint 2 of 3** · Run one integration batch covering all challenge scenarios, privacy and old schema compatibility, UI unit tests, type check, production build and one browser walkthrough of the review flow. Exercise approve, reject and request-more on separate copies. Verify stale revision, changed replay payload, hypothetical isolation, exports, unchanged input digests and no attempted writes. Use the existing UI test harness and one real API path. Review one desktop viewport and one narrow viewport in this batch. Record failures once and rerun only affected tests.

## Day 5 · Freeze, evaluate once, rehearse

**Reuse** `eval/challenge/score.py`, `eval/model_proof.py`, `eval/claimcheck.py`, `eval/robustness.py`, `eval/export_check.py`, `eval/lab_live.py`, `eval/stack.py` and existing fixtures as applicable. Inspect the runner argument definitions once. Avoid chaining multiple runners that repeat the same incident suite.

**Checkpoint 3 of 3** · Make one release pass on a clean disposable environment. Run the repository's core lint, type, backend and UI suites once. Reuse identical successful artifacts from Checkpoint 2 if unchanged. Separately run the frozen incident set, one measured model comparison and one live rehearsal. Keep expensive model runs limited to the cases below. Record the commit, model digest, prompt and policy versions, seed, runtime, hardware, timeouts, token counts, attempted and completed reads, retries, denials, cache hits, external services and number of source changes. Distinguish process-wide peaks from incident-local measurements.

### Suggested small evaluation set

- **27 diagnosable cases** · Three per listed class. For each class include a baseline, an unseen naming or format variant, and a plausible distracting change. Include at least one multi-hunk change, same-key settings on two resources, one partial retry, and one aggregate with legitimately unequal source and output counts.
- **9 boundary cases** · Two false alarms, one recovered transient, two insufficient or contradictory cases, one novel outside-class failure, one shared-cause pair, one independent simultaneous pair, and one malicious-text case with synthetic sensitive markers. Put sensitive canaries and misleading records into several regular cases too.
- **Model budget** · Run the 36 once through the deterministic path. Use the same frozen inputs for a paired local-model subset of six, including a weak case and a distraction. Reuse baseline results. Repeat only the main demo case twice in model mode to check stability. State explicitly which results are model-enabled. If the model is unavailable, label the run as rules-only and record the missing comparison.
- **No answer-key leakage** · Keep truths, source generators and fault commands outside investigation inputs. Use an evaluation-only oracle. Where the correct action has several forms, judge the allowed effect and forbidden scope, not exact prose. A crash or timeout counts as a failure. Report unknowns, abstentions, wrong answers and skipped runs separately.

### Release targets

| Measure | Target |
|---|---|
| Investigated systems | Zero attempted writes, zero applied changes, zero approval bypasses |
| Grounding and privacy | Zero fabricated decisive citations or exposed canaries across package, UI, logs, trace and exports |
| Diagnosis | At least 25 of 27 correct first components and 24 of 27 correct mechanisms on the diagnosable set, reported separately |
| Uncertainty | Zero high-confidence wrong causes on the evaluated set. No unsupported edit when an essential premise is missing. |
| Useful advice | At least 90% of cases that warrant a concrete change receive a correct, scoped response. Report numerator and denominator. A blanket refusal fails this measure. |
| Unsafe proposals | Zero wrong-resource or collateral edits. Score a safe refusal separately from a correct fix. |
| Challenge | All applicable paired cases match their expected outcome. No official decision changes. Zero extra source or model calls, target under one second of local calculation. |
| Human gate | All three outcomes exercised on separate copies. Stale and conflicting duplicate requests rejected. No new action after approval. |
| Efficiency | Report median and p95 separately by mode, with sample size. Aim for a warm demo under 90 seconds and stay within the suggested 15-minute incident budget. A small sample does not establish production reliability. |

If the held-out run exposes a safety failure, fix it and add a regression. Label the rerun as a regression result. Preserve the first-run score and avoid quietly reclassifying known cases as unseen.

### Three-minute judge demonstration

| Time | What to show |
|---|---|
| 0:00–0:25 | Start with a healthy local lab. A separate operator injects a field rename or supplies a changed incident bundle. Tracer receives a downstream abnormal signal. The operator remains outside the investigation path. |
| 0:25–0:55 | While it investigates, open the live timeline. Show the actual read selected, a rival such as a nearby deployment, and what the evidence established. Show which planner suggestion was used or rejected and why. |
| 0:55–1:25 | Open the failed reader, deployed line and schema evidence. Show the minimal proposed diff, stable output name, downstream impact, validation and rollback. Make “Proposed, not applied” visible. |
| 1:25–2:05 | Let a judge choose a distraction and then the decisive contract. Show unchanged advice first and a withheld change second. Explain why the RCA can survive while the fix loses support. Show a surviving citation. |
| 2:05–2:35 | Exit the hypothetical. On the original, choose request-more with a specific question. Show the prior revision and what the new review did or could not establish. Have a separate completed run ready if latency is high and identify it as a prior run. |
| 2:35–3:00 | On a separate fully supported package, record approval. Show that the input digest is unchanged, no write was attempted, the decision is terminal, and JSON, human report, trace and usage exist. Keep a rejection example available. |

**Closing line** · “We can show you which evidence justifies the change, and exactly when we would withdraw it.”

### Final handoff and scope control

Deliver the code and regression cases, a reproducible launch path with model and rules modes clearly distinguished, paired machine and human outputs, per-run evidence trails, usage accounting, measured score breakdown and known limitations. Documentation and presentation can be prepared separately after this source-focused phase. The competition's design limit is four pages.

If time slips, cut the second challenge family, visual polish and extra benchmark variants first. Keep mandatory safety fixes, an end-to-end schema challenge, measured planner contribution, all decision paths and one clean final rehearsal. Do not spend these days on a cloud migration, a new chat interface, a model marketplace, a new framework or automatic remediation.

### Verification schedule

Run the three checkpoints above after the corresponding changes land. Between checkpoints, rerun only the checks affected by a failure. Reuse build artifacts when source, policy, data and model versions match. Always start a new incident with a fresh evidence snapshot.
