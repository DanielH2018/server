"""The render-diff gate: each arm on two synthetic snapshots, and `gate()` over all of them.

Which roles' output an inventory edit moves only shows in a real render, so that test and the
ones on what `snapshot` reads render bento-pdf, authelia, texbrain and headlamp from HEAD's tree.

Run: uv run pytest scripts/validate/tests/renders/test_validate_render_diff_gates.py
"""

import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from deploy_tools.object_loss import PRUNE_KEY, prune_disabled
from renderer.renderer_lib.bundle import tag_kustomization
from renderer.renderer_lib.manifest_yaml import dump_all
from renderer.renderer_lib.ordering import Edges
from renderer.renderer_lib.targets import render_targets
from lib.git import extract
from lib.git_testing import git, git_out, init_repo
from lib.repo_paths import REPO
from validate import render_diff_gates as gate


def snap(moved=(), absent=(), texbrain_deps=(), side="base"):
    """A snapshot of four fixture entries, less `absent`; a tag in `moved` renders differently per side."""
    deps = {
        "authelia": {"traefik"},
        "traefik": set(),
        "bento-pdf": {"authelia", "traefik"},
        "texbrain": {"authelia", "traefik", *texbrain_deps},
    }
    deps = {name: edges for name, edges in deps.items() if name not in absent}
    return gate.Snapshot(
        renders={n: f"{n}-{side}" if n in moved else n for n in deps}, deps=deps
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


def test_a_first_secret_claim_or_deferred_file_adds_no_counted_edge():
    own = ["cluster-vars", "homelab-namespace", "texbrain-snapshot", "texbrain"]
    assert judge({"texbrain"}, own) == []


def test_an_edge_onto_a_suspended_tag_counts_from_the_annotation(tmp_path):
    kustomizations = (
        tag_kustomization(
            name, True, "10m", edges=Edges(frozenset(kept), frozenset(suspended))
        )
        for name, kept, suspended in (
            ("texbrain", ["traefik"], ["bento-pdf", "zot"]),
            ("texbrain-deferred", ["texbrain"], []),
            ("texbrain-verify", ["karma"], []),
        )
    )
    flux_file = tmp_path / "texbrain.yaml"
    flux_file.write_text(dump_all(kustomizations))
    assert gate._depends_on("texbrain", flux_file) == {
        "bento-pdf",
        "cluster-vars",
        "texbrain",
        "traefik",
        "zot",
    }


def test_a_tag_the_pr_adds_with_its_edges_is_clean():
    base = snap(absent={"texbrain"})
    head = snap(side="head", texbrain_deps=["bento-pdf"])
    assert "texbrain" in gate.counted(base, head)
    assert gate.problems(base, head) == []


@pytest.mark.parametrize(
    ("tag", "base_edges", "refused"),
    [
        pytest.param("netpol-baseline", {"homepage"}, [], id="onto-the-added-tag-only"),
        pytest.param(
            "netpol-baseline", set(), ["homepage"], id="onto-an-existing-tag-too"
        ),
        pytest.param("traefik", {"homepage"}, ["karma"], id="from-any-other-tag"),
    ],
)
def test_only_netpol_baseline_gains_an_edge_onto_an_added_tag_beside_a_change(
    tag, base_edges, refused
):
    base = gate.Snapshot(renders={tag: "a"}, deps={tag: base_edges, "homepage": set()})
    head = gate.Snapshot(
        renders={tag: "b", "karma": "a"},
        deps={tag: {"homepage", "karma"}, "homepage": set(), "karma": set()},
    )
    expected = [f"arm 2: {tag} gains dependsOn {refused} "] if refused else []
    found = gate.problems(base, head)
    assert [line[: len(e)] for line, e in zip(found, expected, strict=True)] == expected


# texbrain is the role the inventory edit must not move.
ROLES = ("bento-pdf", "authelia", "texbrain", "headlamp")
SERVICES = "k8s/services.yml"


@pytest.fixture(scope="module")
def head_tree(tmp_path_factory) -> Path:
    tree = tmp_path_factory.mktemp("head")
    extract("HEAD", tree, gate.RENDER_TREES, repo=REPO)
    return tree


@pytest.fixture(scope="module")
def head_snapshot(head_tree, tmp_path_factory) -> gate.Snapshot:
    return gate.snapshot(head_tree, tmp_path_factory.mktemp("out"), ROLES)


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
    head = gate.snapshot(tmp_path, tmp_path / "out", ROLES)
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


def test_the_gates_own_snapshot_reads_digests_json(head_tree, tmp_path):
    """With no roles, as `render_side` calls it, `snapshot` still passes every render target
    with `--role`, so the bundle's `digests.json` is there to read. A render without `--role`
    writes no bundle, and arm 5 would read no tag as suspended. The real target list is
    narrowed to `ROLES`: the `--role` contract holds per tag, and every tag cost 13s."""

    def two_targets(*args) -> list[str]:
        found = render_targets(*args)
        assert set(ROLES) <= set(found), found
        return list(ROLES)

    snapshot = gate.snapshot(head_tree, tmp_path, targets=two_targets)
    assert snapshot.digests["bento-pdf"]["suspended"] is False
    assert "authelia" in snapshot.renders


def _side(
    own: str = "a",
    suspended: bool = False,
    tags: tuple[str, ...] = ("flux", "bento-pdf"),
    deps: tuple[str, ...] = (),
) -> gate.Snapshot:
    """One side of a PR: bento-pdf at digest `own`, depending on `deps`."""
    return gate.Snapshot(
        renders={"bento-pdf": own},
        deps={"bento-pdf": deps, "media-volume": ()},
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
            _side(own="b", deps=("media-volume",)),
            gate.REFUSED,
            ["arm 2"],
            id="a-tag-gains-an-edge-beside-a-change",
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


def test_a_real_render_gives_arm_2_its_edges_and_arm_6_its_tags(head_snapshot):
    assert {"authelia", "traefik"} <= head_snapshot.deps["bento-pdf"]
    assert head_snapshot.deps["zot"] == frozenset()
    assert set(ROLES) <= set(head_snapshot.tags)
    assert {"flux", "bento-pdf", "media-volume"} <= set(head_snapshot.role_names)


RENDERED = """\
kind: Deployment
metadata:
  name: app
spec:
  cpu: {cpu}
---
kind: Job
metadata:
  name: app-verify-{digest}
spec:
  env:
    - name: APP_RENDER_DIGEST8
      value: "{digest}"
"""


def _bundles(root: Path, **texts: str) -> tuple[Path, Path]:
    """A base and a head bundle of one tag, whose content digest moves with its text."""
    for side, text in texts.items():
        (root / side / "cluster/app").mkdir(parents=True)
        (root / side / "cluster/app/app.yaml").write_text(text)
        (root / side / "flux").mkdir()
        (root / side / "flux/app.yaml").write_text(
            f"metadata:\n  annotations:\n    homelab/content-digest: sha256:{hash(text)}\n"
        )
    return root / "base", root / "head"


@pytest.mark.skipif(
    shutil.which("dyff") is None,
    reason="needs the pinned dyff, which pytest-tools installs",
)
def test_a_changed_value_prints_its_field_and_no_digest(tmp_path):
    count, *lines = gate.difference(
        *_bundles(
            tmp_path,
            base=RENDERED.format(cpu=1, digest="0a1b2c3d"),
            head=RENDERED.format(cpu=2, digest="9f8e7d6c"),
        )
    )
    assert count.startswith("render-diff-gates: 1 rendered files differ, in ")
    fields = [line.split()[0] for line in lines if line and not line[0].isspace()]
    assert fields == ["===", "spec.cpu"], lines


def test_a_long_difference_is_cut_unless_the_whole_is_asked_for(tmp_path):
    count = gate.DIFF_LINES + 5
    for side in ("base", "head"):
        for i in range(count if side == "head" else 0):
            (tmp_path / side).mkdir(exist_ok=True)
            (tmp_path / side / f"{i}.txt").write_text("x")
    sides = tmp_path / "base", tmp_path / "head"
    first, *shown = gate.difference(*sides)
    assert len(shown) == gate.DIFF_LINES
    assert f"in {count} lines" in first and "--full-diff" in first
    first, *shown = gate.difference(*sides, full=True)
    assert len(shown) == count
    assert "--full-diff" not in first


def test_a_host_without_dyff_gets_one_line(tmp_path):
    sides = _bundles(tmp_path, base="cpu: 1\n", head="cpu: 2\n")
    printed = gate.difference(*sides, dyff=str(tmp_path / "no-dyff"))
    assert len(printed) == 1
    assert "the renders were not compared" in printed[0]
