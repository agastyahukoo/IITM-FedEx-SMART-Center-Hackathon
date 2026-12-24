from importlib.metadata import distributions

REVIEWED_EXCEPTIONS = {"psycopg", "psycopg-binary", "tracer"}
FORBIDDEN = ("AGPL", "GPL-2", "GPL-3", "SSPL", "BUSL", "Commons Clause")


def licence_text(dist) -> str:
    meta = dist.metadata
    classifiers = [c for c in meta.get_all("Classifier", []) if c.startswith("License")]
    return " ".join([meta.get("License-Expression", "") or "", meta.get("License", "") or "", *classifiers])


def test_no_copyleft_runtime_dependency_beyond_reviewed_exceptions() -> None:
    offenders = []
    for dist in distributions():
        name = dist.metadata["Name"]
        text = licence_text(dist)
        if name in REVIEWED_EXCEPTIONS:
            continue
        flagged = any(f in text for f in FORBIDDEN) or ("GPL" in text and "LGPL" not in text)
        if flagged:
            offenders.append((name, text[:80]))
    assert not offenders
