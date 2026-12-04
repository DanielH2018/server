"""`select` creates each admission policy, keeps Secrets, RBAC and bindings out, and drops nothing else.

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
    "ValidatingAdmissionPolicyBinding",
)

docs = st.lists(
    st.tuples(
        st.sampled_from(GROUPS),
        st.sampled_from(KINDS),
        st.sampled_from(("v1", "v1beta1")),
        st.from_regex(r"[a-z][a-z0-9-]{0,20}", fullmatch=True),
    ).map(
        lambda t: {
            "apiVersion": f"{t[0]}/{t[2]}" if t[0] else t[2],
            "kind": t[1],
            "metadata": {"name": t[3], "labels": {"app": t[3]}},
        }
    )
)


def _policy(doc: dict) -> bool:
    return doc["apiVersion"].startswith("admissionregistration.k8s.io/") and (
        doc["kind"] == "ValidatingAdmissionPolicy"
    )


def _forbidden(doc: dict) -> bool:
    api_version = doc["apiVersion"]
    return not _policy(doc) and (
        api_version.startswith(
            ("rbac.authorization.k8s.io/", "admissionregistration.k8s.io/")
        )
        or (doc["kind"] == "Secret" and "/" not in api_version)
    )


@given(docs)
def test_no_forbidden_object_is_applied_or_created(batch: list[dict]) -> None:
    selection = select(batch)
    assert not any(_forbidden(doc) for doc in selection.applied + selection.created)


@given(docs)
def test_every_other_object_is_applied_in_order(batch: list[dict]) -> None:
    selection = select(batch)
    assert selection.applied == [
        doc for doc in batch if not _forbidden(doc) and not _policy(doc)
    ]
    assert selection.skipped.total() == sum(map(_forbidden, batch))


@given(docs)
def test_every_policy_is_created_in_order_under_a_generated_name(
    batch: list[dict],
) -> None:
    policies = [doc for doc in batch if _policy(doc)]
    created = select(batch).created
    assert [doc["metadata"]["generateName"] for doc in created] == [
        f"{doc['metadata']['name']}-" for doc in policies
    ]
    for policy, doc in zip(policies, created, strict=True):
        assert "name" not in doc["metadata"]
        assert doc["metadata"]["labels"] == policy["metadata"]["labels"]
        assert {k: v for k, v in doc.items() if k != "metadata"} == {
            k: v for k, v in policy.items() if k != "metadata"
        }
