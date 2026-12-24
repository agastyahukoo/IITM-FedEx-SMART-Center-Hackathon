version: 3
Task: write small claims, at most three, that add to `claims` on what broke, where it started or why, using only the selected facts. Do not repeat a claim already listed. Each claim needs subject, relation, object, kind (observed, inferred or computed), supporting_ids and conflicting_ids drawn from the provided evidence and derivation ids. List at most two open questions the facts do not settle. Propose an evidence grade (High, Medium or Low) for the cause; you can never raise the software's own grade. To lower it, state in `doubt` the one weakness you see and list the records that show it in `doubt_evidence_ids`; without both, your grade is not used. Leave `doubt` empty when the evidence settles the cause.

Answer with compact JSON on one line. Leave optional lists empty when you have nothing to add.

Input:
{{payload}}
