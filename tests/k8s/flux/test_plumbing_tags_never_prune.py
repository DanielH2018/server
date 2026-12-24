"""Three plumbing tags render `prune: false`, so a render that drops an object leaves it serving.

A prune there would delete cluster DNS, a PriorityClass and the read-only identity, or a
backup target and its jobs. `longhorn` and `metallb` ship CRDs, so
`scripts/renderer/tests/bundle/test_renderer_crd_census.py` holds their flag instead.

Run: uv run pytest tests/k8s/flux/test_plumbing_tags_never_prune.py
"""

from lib.k8s_roles import K8S_ROLES, role_defaults

PLUMBING = ("cluster-base", "coredns", "longhorn-backup")


def _pruned(tags, roles_dir=K8S_ROLES):
    """The tags of `tags` whose Kustomization renders `prune: true`."""
    defaults, problems = role_defaults(tags, roles_dir)
    assert problems == []
    return [tag for tag in tags if defaults[tag].prune]


def test_a_role_without_the_flag_is_flagged(tmp_path):
    for tag, text in (("coredns", "flux_prune: false\n"), ("cluster-base", "")):
        (tmp_path / tag / "defaults").mkdir(parents=True)
        (tmp_path / tag / "defaults" / "main.yml").write_text(text)
    assert _pruned(("cluster-base", "coredns"), tmp_path) == ["cluster-base"]


def test_a_plumbing_tag_is_never_pruned():
    # fact: k8s/roles/cluster-base/CLAUDE.md#At a glance
    assert _pruned(PLUMBING) == []
