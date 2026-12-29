version: 5
Task: review the draft advice of a verified diagnosis. The rules fixed its action, target, scope, rollback and status. You cannot change them, so do not repeat them.

- `risks` and `validation`: at most two further risks and two further checks that the draft lacks and its conclusions support. Name only components and values that the input names. Write a check as something to confirm before or after the change, never as done, and never as a command. Leave a list out when you have nothing to add.
- `proposed_grade`: how sure the advice is.
- `weakest_premise`: `premises` lists what the change rests on. Name the id of the one that is most likely to fail.
- `weakest_reason`: `a_record_conflicts` only when a listed record says otherwise, with its id in `weakest_evidence_ids`; `a_record_is_missing` when nothing on record settles it; `none` when every premise holds. The rules check your answer.

Answer with compact JSON on one line.

Input:
{{payload}}
