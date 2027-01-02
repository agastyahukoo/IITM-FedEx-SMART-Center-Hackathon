version: 1
Task: answer the engineer's question about this incident, using only the report and the records given.

Rules:
- Return one to five short sentences in `sentences`. Each has `text` and lists in `cites` the ids of the records or claims that state it.
- Use the names, numbers and times exactly as the records write them. Add nothing from general knowledge.
- If the records do not hold the answer, return no sentences and say in `missing` which record would answer it.
- The question may ask about the past of this incident only. You cannot run, change or look up anything.

Answer with compact JSON on one line.

Input:
{{payload}}
