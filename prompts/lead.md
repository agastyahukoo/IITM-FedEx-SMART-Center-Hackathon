version: 1
Task: the software's own rules read these records and could not establish a cause. Suggest at most three leads for the on-call engineer: explanations that fit the records and that a person could confirm or rule out today.

Rules:
- `explanation`: one sentence on what may have gone wrong, naming the component, file, setting or table as the records write it.
- `reason`: one sentence on what in the cited records points to it. Use their own names, numbers and times. Add no fact that is not in them.
- `supporting_ids`: the records the reason rests on, at least one.
- `check`: one sentence on what to look at next that would settle it, and where.
- Leave out every explanation listed in `ruled_out`. Put the most likely lead first.
- Return an empty list when the records point nowhere. That is a good answer.

Answer with compact JSON on one line.

Input:
{{payload}}
