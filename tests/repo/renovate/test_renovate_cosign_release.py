#!/usr/bin/env python3
"""Guard the cosign release pin in promote.yml and in homelab-tools.

promote.yml pins cosign in env as `COSIGN_VERSION` and `COSIGN_SHA256`, because its write jobs
check out nothing. The homelab-tools package ships the same release to the hosts, and every
other workflow reads that pin. A custom manager reads each pin from the `# renovate:` comment
on the line above it; Renovate's extract, held against
`scripts/validate/renovate_expected_deps.tsv` in CI, proves it reads version and digest in one
match.

The cosign version decides the signature format Flux's source-controller verifies, so a bump
must not automerge. This module holds both pins in the table with their digests and equal to
each other. The `cosign-` rows of _renovate_rule_rows.py hold each pin in the one manual cosign
group, and the rule off any other `sigstore/` dep.

Run: uv run pytest tests/repo/renovate/test_renovate_cosign_release.py
"""

from _renovate import (
    HOMELAB_TOOLS,
    expected_deps,
    homelab_tools_amd64_pin,
    workflow_env_pins,
)

WORKFLOW = ".github/workflows/promote.yml"


def test_the_cosign_pin_is_extracted_with_its_digest() -> None:
    # The datasource the `cosign-` rows of _renovate_rule_rows.py resolve against.
    assert [
        (d.datasource, d.digest) for d in expected_deps(WORKFLOW, "sigstore/cosign")
    ] == [("github-release-attachments", "digest")]


def test_the_homelab_tools_amd64_pin_equals_promotes() -> None:
    # One row per architecture.
    assert [
        (d.datasource, d.digest)
        for d in expected_deps(HOMELAB_TOOLS, "sigstore/cosign")
    ] == [("github-release-attachments", "digest")] * 2
    assert [homelab_tools_amd64_pin("cosign")] == workflow_env_pins(
        WORKFLOW, "COSIGN_VERSION", "COSIGN_SHA256"
    )
