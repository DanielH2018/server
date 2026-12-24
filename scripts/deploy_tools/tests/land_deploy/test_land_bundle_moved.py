"""The comparison that lets a landing skip the promotion wait, and the failures that keep it.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_bundle_moved.py
"""

import contextlib
from pathlib import Path

import pytest

from deploy_tools.land_lib import bundle_moved, host_wait
from lib.git_testing import commit, git, init_repo
from lib.proc_testing import fake_bin, path_with

SERVICES = "k8s/services.yml"


@pytest.fixture
def repo(tmp_path):
    """A repo whose "bundle" is its `k8s/` files, with one commit to compare against."""
    root = init_repo(tmp_path / "repo")
    commit(root, "base", **{"k8s/a.yaml": "a: 1\n", "README.md": "one\n"})
    return root


@contextlib.contextmanager
def _checkout(primary: Path, sha: str):
    tree = primary.parent / sha
    git(primary, "worktree", "add", "--detach", str(tree), sha)
    yield tree


def _k8s_files(tree: Path):
    return host_wait.read_host_tree(tree / "k8s")


def _moved(repo: Path, **reads) -> bool:
    real = {"snapshot": _checkout, "render": _k8s_files} | reads
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    return bundle_moved.bundle_moved(repo, head, bundle_moved.BundleReads(**real))


def test_a_merge_that_renders_the_same_bytes_moved_nothing(repo):
    commit(repo, "docs", **{"README.md": "two\n"})
    assert not _moved(repo)


@pytest.mark.parametrize(
    "files", [{"k8s/a.yaml": "a: 2\n"}, {"k8s/b.yaml": "b: 1\n"}], ids=["edit", "add"]
)
def test_a_merge_that_renders_other_bytes_moved_the_bundle(repo, files):
    commit(repo, "change", **files)
    assert _moved(repo)


def _no_snapshot(primary: Path, sha: str):
    return contextlib.nullcontext(None)


@pytest.mark.parametrize(
    "reads",
    [
        {"snapshot": _no_snapshot},
        {"render": lambda tree: host_wait.RenderFailed()},
        {"render": lambda tree: {}},
    ],
    ids=["no-snapshot", "render-failed", "empty-render"],
)
def test_a_side_that_could_not_be_rendered_counts_as_moved(repo, reads):
    commit(repo, "docs", **{"README.md": "two\n"})
    assert _moved(repo, **reads)


def test_a_root_commit_counts_as_moved(repo):
    assert _moved(repo)


def test_the_render_takes_every_published_tag_and_image_at_a_fixed_revision(
    monkeypatch, tmp_path
):
    """The stub `uv` records its argv and writes one file where `--out` points."""
    record = 'printf "%s\\n" "$@" > "$0.argv"\nfor out; do :; done\necho x > "$out/digests.json"\n'
    stubs = fake_bin(tmp_path / "bin", uv=record)
    monkeypatch.setenv("PATH", path_with(stubs))
    services = tmp_path / "tree" / SERVICES
    services.parent.mkdir(parents=True)
    services.write_text("containers_list:\n  - name: sonarr\n  - name: radarr\n")
    rendered = bundle_moved.render_bundle(tmp_path / "tree")
    assert isinstance(rendered, dict) and set(rendered) == {"digests.json"}
    argv = (stubs / "uv.argv").read_text().splitlines()
    assert argv[argv.index("cluster") : argv.index("--out")] == [
        "cluster",
        "--revision",
        "0" * 40,
        "--all-images",
        "--role",
        "radarr",
        "--role",
        "sonarr",
    ]


def test_a_tree_with_no_service_list_fails_the_render(tmp_path):
    assert isinstance(bundle_moved.render_bundle(tmp_path), host_wait.RenderFailed)
