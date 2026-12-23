#!/usr/bin/env python3
"""Guard the cosign release pin in three workflows and in homelab-tools.

The promote, prune and flux-deletion-drill workflows pin cosign in env as `COSIGN_VERSION` and
`COSIGN_SHA256`, and their jobs fetch that release through a cache keyed on the pin. The
homelab-tools package ships the same release to the hosts. A custom manager reads each pin from
the `# renovate:` comment on the line above it; Renovate's extract, held against
`scripts/validate/renovate_expected_deps.tsv` in CI, proves it reads version and digest in one
match.

The cosign version decides the signature format Flux's source-controller verifies, so a bump
must not automerge. This module holds every pin in the table with its digest and equal to
promote.yml's, homelab-tools' amd64 pin included. The `cosign-` rows of _renovate_rule_rows.py
hold each pin in the one manual cosign group, and the rule off any other `sigstore/` dep.

Run: uv run pytest scripts/tests/test_renovate_cosign_release.py
"""

import pytest

from _renovate import (
    _REPO,
    HOMELAB_TOOLS,
    expected_deps,
    homelab_tools_amd64_pin,
    workflow_env_pins,
)

WORKFLOW = ".github/workflows/promote.yml"
# Named rather than derived: a workflow that lost its pin fails here instead of shrinking the
# census.
COSIGN_PINS = {
    WORKFLOW: 3,
    ".github/workflows/prune-artifacts.yml": 1,
    ".github/workflows/flux-deletion-drill.yml": 1,
}
FETCH = "sigstore/cosign/releases/download/$COSIGN_VERSION/"
ACTION_FETCH = "version: ${{ env.COSIGN_VERSION }}"


@pytest.mark.parametrize("workflow", sorted(COSIGN_PINS))
def test_every_cosign_pin_is_extracted_with_its_digest_and_equals_promotes(
    workflow: str,
) -> None:
    # The datasource the `cosign-` rows of _renovate_rule_rows.py resolve against.
    assert [
        (d.datasource, d.digest) for d in expected_deps(workflow, "sigstore/cosign")
    ] == [("github-release-attachments", "digest")]
    text = (_REPO / workflow).read_text(encoding="utf-8")
    assert text.count(FETCH) + text.count(ACTION_FETCH) == COSIGN_PINS[workflow]
    pins = workflow_env_pins(workflow, "COSIGN_VERSION", "COSIGN_SHA256")
    assert pins == workflow_env_pins(WORKFLOW, "COSIGN_VERSION", "COSIGN_SHA256")
    assert len(pins) == 1


def test_the_homelab_tools_amd64_pin_equals_promotes() -> None:
    # One row per architecture.
    assert [
        (d.datasource, d.digest)
        for d in expected_deps(HOMELAB_TOOLS, "sigstore/cosign")
    ] == [("github-release-attachments", "digest")] * 2
    assert [homelab_tools_amd64_pin("cosign")] == workflow_env_pins(
        WORKFLOW, "COSIGN_VERSION", "COSIGN_SHA256"
    )
