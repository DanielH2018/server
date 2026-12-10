"""A builder writes a Traefik object exactly when its syntax spells the API or calls a writer.

The oracle is the construction: each source is generated from whether it spells a
`traefik.io/` apiVersion and which functions it calls. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/renderer/tests/builder/test_traefik_writers_properties.py
"""

import keyword

from hypothesis import given
from hypothesis import strategies as st

from renderer.builders.traefik_writers import traefik_writers, writes_traefik_crd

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
    assert writes_traefik_crd(source, writers) is expected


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
