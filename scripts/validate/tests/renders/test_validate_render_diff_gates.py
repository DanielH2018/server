"""The render-diff gate: each arm on two synthetic snapshots, and `gate()` over all of them.

The synthetic dependency map is built by the play's own `build_k8s_dep_map`. Which roles'
output an inventory edit moves only shows in a real render, so that test and the two on what
`snapshot` reads render bento-pdf, authelia, texbrain and headlamp from HEAD's tree.

Run: uv run pytest scripts/validate/tests/renders/test_validate_render_diff_gates.py
"""

import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from deploy_tools.object_loss import PRUNE_KEY, prune_disabled
from renderer.renderer_lib.targets import render_targets
from lib.git import extract
from lib.git_testing import git, git_out, init_repo
from lib.repo_paths import REPO
from validate import render_diff_gates as gate
from renderer.template_filters.toposort import build_k8s_dep_map


def snap(moved=(), absent=(), texbrain_deps=(), side="base"):
    """A snapshot of five fixture entries, less `absent`; a tag in `moved` renders differently per side."""
    entries: list[dict] = [
        {"name": "authelia"},
        {"name": "traefik"},
        {"name": "bento-pdf", "hostname": "bento-pdf"},
        {"name": "texbrain", "hostname": "texbrain", "depends_on": list(texbrain_deps)},
        {"name": "netpol-baseline"},
    ]
    entries = [e for e in entries if e["name"] not in absent]
    names = [e["name"] for e in entries]
    return gate.Snapshot(
        renders={n: f"{n}-{side}" if n in moved else n for n in names},
        deps=build_k8s_dep_map(entries, "/nonexistent"),
    )


def judge(moved, texbrain_deps):
    base = snap(moved, side="base")
    return gate.problems(base, snap(moved, side="head", texbrain_deps=texbrain_deps))


def test_an_edge_added_with_a_change_to_the_dependent_is_flagged_by_arm_2():
    flagged = judge({"texbrain"}, ["bento-pdf"])
    assert flagged == [
        "arm 2: texbrain gains dependsOn ['bento-pdf'] and its own render moves in the same "
        "PR. Land the edge alone first, then the change."
    ]


def test_the_edge_alone_is_clean():
    assert judge(set(), ["bento-pdf"]) == []


def test_a_tag_the_pr_adds_with_its_edges_is_clean():
    base = snap(absent={"texbrain"})
    head = snap(side="head", texbrain_deps=["bento-pdf"])
    assert "texbrain" in gate.counted(base, head)
    assert "bento-pdf" in head.depends_on("texbrain")
    assert gate.problems(base, head) == []


# texbrain is the role the inventory edit must not move.
ROLES = ("bento-pdf", "authelia", "texbrain", "headlamp")
SERVICES = "k8s/services.yml"


@pytest.fixture(scope="module")
def head_tree(tmp_path_factory) -> Path:
    tree = tmp_path_factory.mktemp("head")
    extract("HEAD", tree, gate.RENDER_TREES, repo=REPO)
    return tree


@pytest.fixture(scope="module")
def head_snapshot(head_tree) -> gate.Snapshot:
    return gate.snapshot(head_tree, ROLES)


def test_an_inventory_edit_counts_both_roles_it_moves(
    tmp_path, head_tree, head_snapshot
):
    # The copy costs a third of a second `git archive` of the same commit.
    shutil.copytree(head_tree, tmp_path, symlinks=True, dirs_exist_ok=True)
    text = (tmp_path / SERVICES).read_text()
    match = re.search(r"  - name: bento-pdf\n(?:    .*\n|\s*#.*\n)+", text)
    assert match, "the inventory has no bento-pdf entry"
    entry = match.group(0)
    # The hostname moves the app's route, and the tier moves Authelia's two_factor rule.
    edits = {
        'hostname: "bento-pdf"': 'hostname: "pdf"',
        "auth_tier: one_factor": "auth_tier: two_factor",
    }
    edited = entry
    for old, new in edits.items():
        assert old in entry
        edited = edited.replace(old, new)
    (tmp_path / SERVICES).write_text(text.replace(entry, edited, 1))
    head = gate.snapshot(tmp_path, ROLES)
    assert gate.counted(head_snapshot, head) == {"bento-pdf", "authelia"}


NETPOL = "NetworkPolicy/homelab/bento-pdf"
CLUSTER_ROLE = "ClusterRole//bento-pdf-reader"
BENTO = {"Deployment/homelab/bento-pdf", NETPOL, CLUSTER_ROLE}


def removal(base_objects, head_objects, declared=()):
    base, head = (
        gate.Snapshot(
            renders={}, deps={"bento-pdf": []}, objects={"bento-pdf": objects}
        )
        for objects in (base_objects, head_objects)
    )
    return gate.removal_problems(base, head, declared)


@pytest.mark.parametrize("dropped", [NETPOL, CLUSTER_ROLE])
def test_a_dropped_object_without_a_trailer_is_flagged(dropped):
    flagged = removal(BENTO, BENTO - {dropped})
    assert len(flagged) == 1
    assert flagged[0].startswith(f"arm 3: bento-pdf no longer renders {dropped}")
    assert f"`Removes-Object: {dropped}`" in flagged[0]


def test_a_trailer_for_another_object_leaves_the_drop_flagged():
    assert len(removal(BENTO, BENTO - {NETPOL}, {CLUSTER_ROLE})) == 1


def test_a_snapshot_job_renamed_by_its_digest_is_clean():
    base = BENTO | {"Job/homelab/bento-pdf-snapshot-0a1b2c3d"}
    head = BENTO | {"Job/homelab/bento-pdf-snapshot-9f8e7d6c"}
    assert removal(base, head) == []


def test_a_digest_rename_to_another_kind_is_flagged():
    base = BENTO | {"Job/homelab/bento-pdf-snapshot-0a1b2c3d"}
    head = BENTO | {"ConfigMap/homelab/bento-pdf-snapshot-9f8e7d6c"}
    assert len(removal(base, head)) == 1


def test_a_whole_tag_removal_without_trailers_is_flagged():
    base = gate.Snapshot(
        renders={}, deps={"bento-pdf": []}, objects={"bento-pdf": BENTO}
    )
    head = gate.Snapshot(renders={}, deps={})
    assert len(gate.removal_problems(base, head, ())) == len(BENTO)


def test_a_verify_directorys_dropped_object_is_flagged():
    """`decide` counts every per-tag kind, so the PR gate has to as well."""
    job = "kind: Job\nmetadata:\n  name: bento-pdf-probe\n  namespace: homelab\n"
    objects, *_ = gate._objects({"bento-pdf-verify": {"job.yaml": job}})
    (line,) = removal(objects["bento-pdf"], set())
    assert "no longer renders Job/homelab/bento-pdf-probe" in line


def test_a_tag_whose_base_render_holds_a_volume_dropped_with_its_role_is_flagged():
    base = gate.Snapshot(
        renders={},
        deps={},
        objects={"bento-pdf": {"PersistentVolume//media-data"}},
        tags={"flux", "bento-pdf"},
    )
    head = gate.Snapshot(renders={}, deps={}, tags={"flux"}, role_names={"flux"})
    (line,) = gate.tag_problems(base, head)
    assert "holds a PersistentVolume" in line


def _account_side(account: str | None) -> gate.Snapshot:
    """A side whose bento-pdf Deployment names `account`, or no account for None."""
    named = f"      serviceAccountName: {account}\n" if account else ""
    text = (
        "kind: Deployment\nmetadata:\n  name: bento-pdf\n  namespace: homelab\n"
        f"spec:\n  template:\n    spec:\n{named}      containers: []\n"
    )
    objects, unpruned, accounts = gate._objects({"bento-pdf": {"d.yaml": text}})
    return replace(_side(), objects=objects, unpruned=unpruned, accounts=accounts)


@pytest.mark.parametrize("account", ["default", "other"])
def test_a_workload_that_names_another_account_is_clean(account):
    assert gate.account_problems(_account_side("api"), _account_side(account)) == []


def test_a_workload_that_leaves_with_its_account_is_clean():
    head = replace(_side(), objects={})
    assert gate.account_problems(_account_side("api"), head) == []


def test_a_prune_disabled_label_or_annotation_is_read():
    for key in ("labels", "annotations"):
        assert prune_disabled({"metadata": {key: {PRUNE_KEY: "disabled"}}})
    assert not prune_disabled({"metadata": {"labels": {PRUNE_KEY: "x"}}})


def test_the_gates_own_snapshot_reads_digests_json(head_tree):
    """With no roles, as `render_side` calls it, `snapshot` still passes every render target
    with `--role`, so the bundle's `digests.json` is there to read. A render without `--role`
    writes no bundle, and arm 5 would read no tag as suspended. The real target list is
    narrowed to `ROLES`: the `--role` contract holds per tag, and every tag cost 13s."""

    def two_targets(*args) -> list[str]:
        found = render_targets(*args)
        assert set(ROLES) <= set(found), found
        return list(ROLES)

    snapshot = gate.snapshot(head_tree, targets=two_targets)
    assert snapshot.digests["bento-pdf"]["suspended"] is False
    assert "authelia" in snapshot.renders


def _side(
    own: str = "a",
    suspended: bool = False,
    tags: tuple[str, ...] = ("flux", "bento-pdf"),
    namespace: str = "homelab",
) -> gate.Snapshot:
    """One side of a PR: bento-pdf at digest `own`, with a deferred Role in `namespace`."""
    role = f"kind: Role\nmetadata:\n  name: r\n  namespace: {namespace}\n"
    return gate.Snapshot(
        renders={"bento-pdf": own},
        deps={"bento-pdf": [], "media-volume": []},
        deferred={"bento-pdf-deferred": {"role.yaml": role}},
        namespace_roles={"media": "media-volume"},
        digests={"bento-pdf": {"own": own, "footprint": own, "suspended": suspended}},
        tags=tags,
        role_names={"flux", "bento-pdf"},
    )


def _gate(repo: Path, base, head, sha: str = "HEAD") -> int:
    """`gate()` over `sha..HEAD`, its two renders replaced; an exception given is raised."""

    def render(_sha: str, dest: Path, _repo: Path) -> gate.Snapshot:
        side = {"base": base, "head": head}[dest.name]
        if isinstance(side, Exception):
            raise side
        return side

    return gate.gate(sha, "HEAD", repo=repo, render=render)


@pytest.mark.parametrize(
    "messages, expected",
    [
        (["Drop the policy"], gate.REFUSED),
        ([f"Drop the policy\n\nRemoves-Object: {NETPOL}", "Tidy"], gate.CLEAN),
    ],
)
def test_gate_reads_the_trailers_from_the_prs_commits(tmp_path, messages, expected):
    """`gate()` hands `removal_problems` the lines of every commit in `base..head`.

    The base commit carries the line too, and it is outside the range, so it declares nothing.
    """
    init_repo(tmp_path, initial_commit=f"Base\n\nRemoves-Object: {NETPOL}")
    base = git_out(tmp_path, "rev-parse", "HEAD")
    for message in messages:
        git(tmp_path, "commit", "-q", "--allow-empty", "-m", message)
    sides = [
        replace(_side(), objects={"bento-pdf": held})
        for held in (BENTO, BENTO - {NETPOL})
    ]
    assert _gate(tmp_path, *sides, sha=base) == expected


@pytest.mark.parametrize(
    ("base", "head", "expected", "arms"),
    [
        pytest.param(
            _side(),
            _side(own="b", namespace="media"),
            gate.REFUSED,
            ["arm 2"],
            id="a-deferred-file-gains-a-namespace-edge-beside-a-change",
        ),
        pytest.param(
            _side(suspended=True),
            _side(own="b", suspended=True),
            gate.REFUSED,
            ["arm 5"],
            id="a-suspended-tag-changes",
        ),
        pytest.param(
            _side(),
            _side(tags=("flux",)),
            gate.REFUSED,
            ["arm 6"],
            id="a-tag-is-dropped-while-its-role-stays",
        ),
        pytest.param(
            _account_side("api"),
            _account_side(None),
            gate.REFUSED,
            ["arm 7"],
            id="a-workload-stops-naming-its-account",
        ),
        pytest.param(_side(), _side(own="b"), gate.CLEAN, [], id="a-change-alone"),
        pytest.param(
            _side(suspended=True), _side(own="b"), gate.CLEAN, [], id="the-resume"
        ),
        pytest.param(
            _side(), _side(own="b", suspended=True), gate.CLEAN, [], id="the-suspend"
        ),
        pytest.param(
            _side(),
            gate.RenderFailed("exited 1"),
            gate.UNJUDGED,
            [],
            id="a-side-fails-to-render",
        ),
    ],
)
def test_gate_refuses_what_each_arm_finds_and_never_passes_a_failed_render(
    tmp_path, capsys, base, head, expected, arms
):
    init_repo(tmp_path, initial_commit="Base")
    assert _gate(tmp_path, base, head) == expected
    assert re.findall(r"^\[FAIL\] (arm \d):", capsys.readouterr().err, re.M) == arms


def test_a_real_render_gives_arm_7_its_accounts(head_snapshot):
    assert head_snapshot.accounts["Deployment/homelab/headlamp"] == "headlamp"


def test_a_real_render_gives_arm_6_its_tags_and_role_names(head_snapshot):
    assert set(ROLES) <= set(head_snapshot.tags)
    assert {"flux", "bento-pdf", "media-volume"} <= set(head_snapshot.role_names)
