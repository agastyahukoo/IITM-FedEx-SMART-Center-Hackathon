version: 6
Task: help choose what to read next. You never decide the cause.

1. Order the permitted checks. `checks` lists every check the investigation may run now, each with a key, a capability, a resource and the ids of the open hypotheses it informs. Return the three to five most useful keys in `check_order`, best first: prefer checks that separate the open hypotheses, then cheap ones. Use only keys from the list. A key you leave out keeps its place after the ones you order.
2. Only when no open hypothesis fits the error, propose one or two further mechanisms; otherwise return an empty `hypotheses` list. Expected and contradicting observations must be observation ids from `known_facts`. Its `check` must repeat the key, the capability and the resource of one permitted check. A proposal stays an open question for the reviewer; it cannot become the diagnosis.

Answer with compact JSON on one line, without explanations.

Input:
{{payload}}

--- second decision ---
Task: help choose what to read next, a second time. New records speak against the explanation the rules were following. You never decide the cause.

Pick one open rival from `rivals` and the one check from `checks` whose answer could rule that rival out.

- `rival`: the id of the rival.
- `cited_evidence`: one to four ids from `evidence` that show why the earlier explanation is in doubt. At least one must be listed in `contradicted_by`.
- `check`: the key of one permitted check. The rival must be in that check's `informs`.
- `disproved_by`: one observation from the rival's `disproving` list that is also in that check's `settles` list.

Prefer the check that separates the rival from the other explanations. Use only ids and keys from the input. The rules judge the answer.

Answer with compact JSON on one line, without explanations.

Input:
{{payload}}
