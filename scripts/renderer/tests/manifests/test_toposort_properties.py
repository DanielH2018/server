"""`toposort_containers` matches a naive stable sort, or refuses a repeated name, and a
builder writes a Traefik object exactly when its syntax says so.

Names come from a small pool so edges collide and close cycles, and some deps name no
entry. The property tests run under the profile `tests/hypothesis_profiles.py` loads.
"""

import keyword

import pytest
from hypothesis import given
from hypothesis import strategies as st

from renderer.template_filters.toposort import (
    DependencyCycle,
    builder_writes_traefik_crd,
    toposort_containers,
    traefik_writers,
)

_POOL = ("a", "b", "c", "d", "e", "f")
_names = st.sampled_from(_POOL)
# The unique branch keeps most longer lists reaching the order comparison.
_name_lists = st.one_of(st.lists(_names, unique=True), st.lists(_names))
_deps = st.dictionaries(_names, st.lists(st.sampled_from((*_POOL, "ghost", "gone"))))


def _naive_order(names: list[str], deps: dict[str, list[str]]) -> list[str] | None:
    """Place the earliest entry whose listed deps are all placed; None on a cycle."""
    placed: list[str] = []
    waiting = list(names)
    while waiting:
        for name in waiting:
            if all(d in placed or d not in names for d in deps.get(name, [])):
                placed.append(name)
                waiting.remove(name)
                break
        else:
            return None
    return placed


@given(names=_name_lists, deps=_deps)
def test_output_is_the_stable_topological_order_or_a_refusal(names, deps):
    entries = [{"name": name} for name in names]
    if repeated := sorted({n for n in names if names.count(n) > 1}):
        with pytest.raises(
            ValueError, match=f"Duplicate names.*: {', '.join(repeated)}$"
        ):
            toposort_containers(entries, deps)
    elif (expected := _naive_order(names, deps)) is None:
        with pytest.raises(DependencyCycle):
            toposort_containers(entries, deps)
    else:
        assert toposort_containers(entries, deps) == [{"name": n} for n in expected]


_identifiers = st.from_regex(r"[a-z][a-z_]{0,8}", fullmatch=True).filter(
    lambda name: not keyword.iskeyword(name)
)
_api_versions = st.sampled_from(("v1", "apps/v1", "traefik.io/v1alpha1", "batch/v1"))


@given(
    fn=_identifiers,
    called=st.lists(_identifiers, max_size=3),
    writers=st.frozensets(_identifiers, max_size=3),
    api=_api_versions,
    nested=st.booleans(),
)
def test_a_builder_writes_traefik_when_it_spells_the_api_or_calls_a_writer(
    fn, called, writers, api, nested
):
    document = f'{{"apiVersion": "{api}", "kind": "X"}}'
    if nested:
        document = f'{{"items": [{document}]}}'
    calls = "".join(f"    edge.{name}(ctx)\n" for name in called)
    source = f"def {fn}(ctx):\n{calls}    return {document}\n"
    expected = api.startswith("traefik.io/") or bool(set(called) & writers)
    assert builder_writes_traefik_crd(source, writers) is expected


@given(chain=st.lists(_identifiers, min_size=1, max_size=5, unique=True))
def test_a_library_function_that_calls_a_writer_is_a_writer(chain):
    """A chain f0 -> f1 -> ... -> fn, where only the last spells the traefik.io API."""
    sources = [
        f"def {name}(ctx):\n    return {callee}(ctx)\n"
        for name, callee in zip(chain, chain[1:], strict=False)
    ]
    sources.append(
        f'def {chain[-1]}(ctx):\n    return {{"apiVersion": "traefik.io/v1alpha1"}}\n'
    )
    sources.append("def bystander_0(ctx):\n    return {'apiVersion': 'v1'}\n")
    assert traefik_writers(sources) == frozenset(chain)
