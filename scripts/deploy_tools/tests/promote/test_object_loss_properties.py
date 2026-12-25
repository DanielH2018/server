"""Properties of how a declared name matches a lost object, in `decide` and in the PR gate.

The two render the same Job under different digests, so both must read a declaration by its
stem alone. The settings come from `tests/hypothesis_profiles.py`.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_object_loss_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.object_loss import undeclared_losses
from validate.render_diff_gates import Snapshot, removal_problems

_NAME = st.from_regex(r"app(-[a-z]{1,6}){0,3}", fullmatch=True)
_DIGEST = st.text(alphabet="0123456789abcdef", min_size=8, max_size=8)
_KIND = st.sampled_from(["Job", "ConfigMap"])


def _refusals(lost: str, declared: str) -> tuple[bool, bool]:
    """Whether `decide`, then the PR gate, refuses to lose `lost` when `declared` is declared."""
    kind, namespace, name = lost.split("/")
    manifest = f"kind: {kind}\nmetadata:\n  name: {name}\n  namespace: {namespace}\n"
    prod = {"cluster/app/object.yaml": manifest.encode()}
    base = Snapshot(renders={}, deps={"app": []}, objects={"app": {lost}})
    head = Snapshot(renders={}, deps={"app": []})
    return (
        bool(undeclared_losses(prod, {}, frozenset({declared}))),
        bool(removal_problems(base, head, {declared})),
    )


@given(_KIND, _NAME, _DIGEST, _DIGEST)
def test_a_declaration_covers_the_object_under_any_digest(kind, name, lost, declared):
    assert _refusals(
        f"{kind}/homelab/{name}-{lost}", f"{kind}/homelab/{name}-{declared}"
    ) == (False, False)


@given(
    st.lists(st.tuples(_KIND, _NAME), min_size=2, max_size=2, unique=True),
    _DIGEST,
)
def test_a_declaration_of_another_object_covers_nothing(objects, digest):
    lost, declared = (f"{kind}/homelab/{name}-{digest}" for kind, name in objects)
    assert _refusals(lost, declared) == (True, True)
