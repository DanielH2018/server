"""Three plumbing tags render `prune: false`, so a render that drops an object leaves it serving.

A prune there would delete cluster DNS, a PriorityClass and the read-only identity, or a
backup target and its jobs. `longhorn` and `metallb` ship CRDs, so
`scripts/renderer/tests/bundle/test_renderer_crd_census.py` holds their flag instead.

Run: uv run pytest tests/k8s/flux/test_plumbing_tags_never_prune.py
"""

import pytest

from lib.k8s_roles import role_defaults


@pytest.mark.parametrize("tag", ["cluster-base", "coredns", "longhorn-backup"])
def test_a_plumbing_tag_is_never_pruned(tag):
    # fact: k8s/roles/cluster-base/CLAUDE.md#At a glance
    defaults, problems = role_defaults([tag])
    assert problems == []
    assert defaults[tag].prune is False
