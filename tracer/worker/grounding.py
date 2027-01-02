import re

WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[_.\-][A-Za-z0-9]+)*|\d+(?:[.:,]\d+)*")
NAMED_CHANGE = re.compile(r"(?i)\bchange\s+((?:chg|dep)-[\w.-]*\d[\w.-]*)")
NUMBER = re.compile(r"\d+(?:[.:,]\d+)*")
STOP_WORDS = """
job jobs report reported reports step steps happened occurred led lead leads resulted result due cause caused
causes reason explains explained explain certainly definitely clearly
a about above after again against all also an and any are as at be because been before being below
between both but by can could did do does during each either for from had has have having here how
if in into is it its itself just may might more most much must no nor not now of off on once only or
other our out over own same should so some such than that the their them then there these they this
those through to too under until up very was we were what when where which while who why will with
within would yet whose likely possibly probably appears appear seems seem shows show indicates
indicate suggests suggest evidence record records claim claims cited cite cites per via one two
three
"""
STOP = frozenset(STOP_WORDS.split())
LIMITS = frozenset({"not", "no", "never", "without", "nor", "only"})
ENDS = {"from": "from", "to": "to", "into": "to", "with": "with"}
NEAR = 3
SUPPORT = 0.6


def stem(word: str) -> str:
    word = word.lower()
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def number_form(value: str) -> str:
    return value.replace(",", "")


def vocabulary(haystack: str) -> tuple[set[str], str]:
    flat = haystack.replace("_", " ").replace("-", " ")
    words = {stem(w) for w in WORD.findall(flat)} | {w.lower() for w in WORD.findall(haystack)}
    numbers = " ".join(number_form(n) for n in NUMBER.findall(haystack))
    return words, f" {numbers} "


def same_meaning(text: str, draft: str, context: str) -> bool:
    said = {w.lower() for w in WORD.findall(text)}
    limits = {w.lower() for w in WORD.findall(draft)} & LIMITS
    return (
        limits <= said
        and not new_terms(text, f"{draft} {context}")
        and said & LIMITS <= limits
        and same_directions(text, draft)
        and same_limits(text, draft)
    )


def is_value(word: str) -> bool:
    return any(c.isdigit() or c in "_./" for c in word)


def directed(text: str) -> dict[str, set[str]]:
    tokens = [w.lower() for w in WORD.findall(text)]
    found: dict[str, set[str]] = {}
    for n, token in enumerate(tokens):
        if not is_value(token):
            continue
        ends = found.setdefault(number_form(token), set())
        for before in reversed(tokens[max(0, n - NEAR) : n]):
            if before in ENDS:
                ends.add(ENDS[before])
            if before in ENDS or is_value(before):
                break
    return found


def same_directions(text: str, draft: str) -> bool:
    said, meant = directed(text), directed(draft)
    return all(ends == meant[value] for value, ends in said.items() if value in meant)


def limited(text: str) -> list[tuple[str, set[str]]]:
    tokens = [w.lower() for w in WORD.findall(text)]
    found = []
    for n, token in enumerate(tokens):
        if token not in LIMITS:
            continue
        after = next((stem(w) for w in tokens[n + 1 :] if w not in STOP), "")
        before = next((stem(w) for w in reversed(tokens[:n]) if w not in STOP), "")
        found.append((token, {after, before} - {""} if token == "only" else {after}))
    return found


def same_limits(text: str, draft: str) -> bool:
    said, meant = limited(text), limited(draft)

    def covered(ours: list[tuple[str, set[str]]], theirs: list[tuple[str, set[str]]]) -> bool:
        return all(any(word == other and to & what for other, what in theirs) for word, to in ours)

    return covered(said, meant) and covered(meant, said)


def new_terms(text: str, draft: str) -> list[str]:
    words, _ = vocabulary(draft)
    lowered = draft.lower()
    found = []
    for token in WORD.findall(text):
        plain = token.lower()
        if plain in LIMITS:
            if plain not in words:
                found.append(token)
        elif len(token) > 2 and plain not in STOP and stem(token) not in words and plain not in lowered:
            found.append(token)
    return found


def sentences_of(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def unsupported(text: str, haystack: str) -> str | None:
    words, numbers = vocabulary(haystack)
    lowered = haystack.lower()
    for value in NUMBER.findall(text):
        if f" {number_form(value)} " not in numbers and value not in haystack:
            return f"the number {value} does not appear in the cited evidence"
    tokens = WORD.findall(text)
    for index, token in enumerate(tokens):
        if NUMBER.fullmatch(token):
            continue
        identifier = any(c in token for c in "_.-") or any(c.isdigit() for c in token)
        named = index > 0 and token[0].isupper() and token.lower() not in STOP
        if (identifier and token.lower() not in lowered) or (named and stem(token) not in words):
            return f"{token} does not appear in the cited evidence"
    content = [t for t in tokens if not NUMBER.fullmatch(t) and t.lower() not in STOP and len(t) > 2]
    if not content:
        return None
    missing = [t for t in content if stem(t) not in words and t.lower() not in lowered]
    if len(content) - len(missing) < SUPPORT * len(content):
        return f"most of its terms are not in the cited evidence ({', '.join(missing[:5])})"
    return None
