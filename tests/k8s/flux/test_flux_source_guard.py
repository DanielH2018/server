"""The `flux-source-guard` policy: which bundle a followed OCIRepository may store.

Each case is one status update source-controller sends, judged by the CEL evaluator in
`tests/_admission_cel.py`. `flux-deletion-drill.yml` proves the same rules against the real
API server and controllers (`scripts/deploy_tools/source_guard_drill.py`).

Run: uv run pytest tests/k8s/flux/test_flux_source_guard.py
"""

import re

import pytest
from _admission_cel import negated, verdicts
from _helpers import REPO
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object

POLICY = "flux-source-guard"
POSITION = "io.homelab.position"
REVISION = "org.opencontainers.image.revision"


def _docs(template: str, **overrides: str) -> dict[tuple[str, str], dict]:
    docs: list[dict] = [
        as_object(d, template)
        for d in yaml_fast.safe_load_all(
            render_role_template("flux", template, overrides)
        )
        if d
    ]
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


@pytest.fixture(scope="module")
def policy() -> dict:
    return _docs("admission-policy.yaml")["ValidatingAdmissionPolicy", POLICY]


def _holding(position: int | None, *, commit: str = "", name: str = "homelab") -> dict:
    """The rendered OCIRepository `name`, storing the bundle at `position`, or none at 0."""
    source = _docs("sync.yaml")["OCIRepository", name]
    if position == 0:
        return source
    metadata = {REVISION: f"master@sha1:{commit or position}"}
    if position is not None:
        metadata[POSITION] = str(position)
    return {**source, "status": {"artifact": {"metadata": metadata}}}


def _admits(policy: dict, stored: dict, new: dict, good: dict) -> bool:
    results = verdicts(policy, {"operation": "UPDATE"}, new, stored, good)
    assert results, "the update met no match condition"
    return all(results.values())


ADMITTED = {
    "a newer bundle": (_holding(10), _holding(12), _holding(10)),
    "the same bundle": (_holding(12), _holding(12), _holding(10)),
    "a reset to last-good": (_holding(12), _holding(10), _holding(10)),
    "the first bundle": (_holding(0), _holding(10), _holding(0)),
    "the first stamped one": (_holding(None), _holding(10), _holding(None)),
    "a reset to an unstamped last-good": (
        _holding(12),
        _holding(None, commit="old"),
        _holding(None, commit="old"),
    ),
}
REFUSED = {
    "older than last-good": (_holding(12), _holding(5), _holding(10)),
    "between last-good and the stored one": (_holding(12), _holding(11), _holding(10)),
    "older than last-good, with none stored": (_holding(0), _holding(5), _holding(10)),
    "an unstamped one": (_holding(12), _holding(None, commit="old"), _holding(10)),
}


@pytest.mark.parametrize("case", ADMITTED)
def test_a_newer_bundle_and_a_reset_pass(policy, case):
    assert _admits(policy, *ADMITTED[case])
    assert not _admits(negated(policy), *ADMITTED[case])


@pytest.mark.parametrize("case", REFUSED)
def test_an_older_bundle_is_refused(policy, case):
    assert not _admits(policy, *REFUSED[case])


def test_last_good_never_moves_back(policy):
    stored = _holding(12, name="last-good")
    # The parameter is the object under update, as the API server still holds it.
    assert not _admits(policy, stored, _holding(10, name="last-good"), stored)
    assert _admits(policy, stored, _holding(14, name="last-good"), stored)


def _other_name() -> dict:
    drill = _holding(5)
    return {**drill, "metadata": {**drill["metadata"], "name": "verify-drill"}}


def _break_glass() -> dict:
    source = _docs(
        "sync.yaml",
        flux_break_glass="true",
        flux_break_glass_url="oci://zot.homelab.svc.cluster.local:5000/homelab-manifests",
        flux_break_glass_tag="prod",
        flux_break_glass_public_key="key",
    )["OCIRepository", "homelab"]
    return {**source, "status": _holding(5)["status"]}


@pytest.mark.parametrize("new", [_holding(0), _other_name(), _break_glass()])
def test_a_status_with_no_bundle_and_every_other_source_pass_unjudged(policy, new):
    assert (
        verdicts(policy, {"operation": "UPDATE"}, new, _holding(12), _holding(10)) == {}
    )


def test_a_fault_in_the_policy_or_a_missing_last_good_stops_no_deploy(policy):
    binding = _docs("admission-policy.yaml")["ValidatingAdmissionPolicyBinding", POLICY]
    assert policy["spec"]["failurePolicy"] == "Ignore"
    assert binding["spec"]["validationActions"] == ["Deny"]
    assert binding["spec"]["paramRef"] == {
        "name": "last-good",
        "namespace": "flux-system",
        "parameterNotFoundAction": "Allow",
    }


def test_the_policy_reads_the_annotation_promote_writes(policy):
    workflow = (REPO / ".github/workflows/promote.yml").read_text()
    written = re.findall(r'--annotations="([^=]+)=\$POSITION"', workflow)
    assert written == [POSITION]
    (validation,) = policy["spec"]["validations"]
    assert f"'{POSITION}'" in validation["expression"]
