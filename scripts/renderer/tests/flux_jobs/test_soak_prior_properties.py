"""Which changes to a pod template count as changes to what one of its containers runs from.

A change to another regular container never counts, and any other change does. The property
tests run under the profile `tests/hypothesis_profiles.py` loads.
"""

import copy

from hypothesis import given
from hypothesis import strategies as st

from soak_prior import changed_inputs

APP = "app"
_TEXT = st.text(max_size=3)
_CONTAINER = st.fixed_dictionaries(
    {"image": _TEXT, "args": st.lists(_TEXT, max_size=2)}
)
_CONTAINERS = st.dictionaries(st.sampled_from(["web", "db"]), _CONTAINER)
_REST = {
    "volumes": st.lists(_TEXT, max_size=2),
    "initContainers": st.lists(_CONTAINER, max_size=2),
    "securityContext": st.dictionaries(_TEXT, st.integers(), max_size=2),
}
_META = {
    "annotations": st.dictionaries(_TEXT, _TEXT, max_size=2),
    "labels": st.dictionaries(_TEXT, _TEXT, max_size=2),
}


def _named(others: dict) -> list[dict]:
    return [{"name": name, **spec} for name, spec in others.items()]


@st.composite
def _template(draw) -> dict:
    app = {"name": APP, **draw(_CONTAINER)}
    return {
        "metadata": {k: draw(v) for k, v in _META.items()},
        "spec": {k: draw(v) for k, v in _REST.items()}
        | {"containers": [app, *_named(draw(_CONTAINERS))]},
    }


@given(_template(), _CONTAINERS, _TEXT)
def test_a_change_to_the_other_containers_alone_is_no_change(old, others, digest):
    new = copy.deepcopy(old)
    new["spec"]["containers"] = [*_named(others), old["spec"]["containers"][0]]
    new["metadata"]["labels"]["pod-template-hash"] = digest
    assert changed_inputs(old, new, APP) == []


@given(_template(), st.data())
def test_a_change_to_anything_else_is_named(old, data):
    new = copy.deepcopy(old)
    field = data.draw(st.sampled_from(["containers", *_REST, *_META]))
    if field == "containers":
        part, key, values = new["spec"]["containers"][0], "image", _TEXT
    elif field in _REST:
        part, key, values = new["spec"], field, _REST[field]
    else:
        part, key, values = new["metadata"], field, _META[field]
    part[key] = data.draw(values.filter(lambda value: value != part[key]))
    assert changed_inputs(old, new, APP) == [field]
