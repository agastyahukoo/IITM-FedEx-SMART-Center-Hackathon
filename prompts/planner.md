version: 3
Task: help choose what to read next. You never decide the cause.

1. Order the permitted checks. `checks` lists every check the investigation may run now, each with a key, a capability, a resource and the hypotheses it informs. Return the three to five most useful keys in `check_order`, best first: prefer checks that separate the open hypotheses, then cheap ones. Use only keys from the list. A key you leave out keeps its place after the ones you order.
2. Only when no open hypothesis fits the error, propose one or two further mechanisms; otherwise return an empty `hypotheses` list. Expected and contradicting observations must be observation ids from `known_facts`. A check must name a capability from the permitted checks and a resource from `resources`. A proposal stays an open question for the reviewer; it cannot become the diagnosis.

Answer with compact JSON on one line, without explanations.

Input:
{{payload}}
