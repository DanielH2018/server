"""`select` keeps every Secret, RBAC and admission object out of the dry run, and drops nothing else.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/validate/tests/renders/test_cluster_dry_run_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from validate.cluster_dry_run import select

GROUPS = (
    "",
    "apps",
    "rbac.authorization.k8s.io",
    "admissionregistration.k8s.io",
    "traefik.io",
)
KINDS = (
    "Secret",
    "ConfigMap",
    "Role",
    "ClusterRoleBinding",
    "Deployment",
    "ValidatingAdmissionPolicy",
)

docs = st.lists(
    st.tuples(
        st.sampled_from(GROUPS),
        st.sampled_from(KINDS),
        st.sampled_from(("v1", "v1beta1")),
    ).map(lambda t: {"apiVersion": f"{t[0]}/{t[2]}" if t[0] else t[2], "kind": t[1]})
)


def _forbidden(doc: dict) -> bool:
    api_version = doc["apiVersion"]
    return api_version.startswith(
        ("rbac.authorization.k8s.io/", "admissionregistration.k8s.io/")
    ) or (doc["kind"] == "Secret" and "/" not in api_version)


@given(docs)
def test_no_forbidden_object_is_applied(batch: list[dict]) -> None:
    assert not any(_forbidden(doc) for doc in select(batch).applied)


@given(docs)
def test_every_other_object_is_applied_in_order(batch: list[dict]) -> None:
    selection = select(batch)
    assert selection.applied == [doc for doc in batch if not _forbidden(doc)]
    assert selection.skipped.total() == sum(map(_forbidden, batch))
