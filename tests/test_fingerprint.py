from hypothesis import given
from hypothesis import strategies as st

from tracer.worker.stages.prepare import fingerprint_of

values = st.recursive(
    st.none() | st.booleans() | st.integers(-1000, 1000) | st.text(max_size=8),
    lambda children: (
        st.lists(children, max_size=3)
        | st.dictionaries(st.text(min_size=1, max_size=5), children, max_size=3)
    ),
    max_leaves=8,
)
packages = st.dictionaries(st.text(min_size=1, max_size=5), values, min_size=1, max_size=5)


@given(packages)
def test_fingerprint_ignores_key_order_and_review_state(package: dict[str, object]) -> None:
    shuffled = dict(reversed(list(package.items())))
    assert fingerprint_of(package) == fingerprint_of(shuffled)
    assert fingerprint_of(
        {**package, "review": {"decision_state": "approved"}, "fingerprint": "x"}
    ) == fingerprint_of(package)


@given(packages, st.text(min_size=1, max_size=5))
def test_fingerprint_changes_when_content_changes(package: dict[str, object], key: str) -> None:
    changed = {**package, key: ["changed", 1]}
    if key in {"review", "fingerprint"} or package.get(key) == changed[key]:
        return
    assert fingerprint_of(changed) != fingerprint_of(package)
