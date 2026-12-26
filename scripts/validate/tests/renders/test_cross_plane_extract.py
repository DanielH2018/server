"""`extract` unpacks the named top-level trees a commit holds and skips the ones it lacks.

A base commit older than `hosts/` must not make `git archive` fail on a path it does not hold.

Run: uv run pytest scripts/validate/tests/renders/test_cross_plane_extract.py
"""

from lib.git import extract
from lib.git_testing import commit, init_repo
from validate import render_diff_gates as gate


def test_a_commit_without_hosts_unpacks_the_trees_it_holds(tmp_path):
    repo = init_repo(tmp_path / "repo")
    sha = commit(repo, "c", **{"k8s/a.yml": "a", "scripts/s.py": "s", "docs/d.md": "d"})
    extract(sha, tmp_path / "out", gate.RENDER_TREES, repo=repo)
    assert (tmp_path / "out/k8s/a.yml").is_file()
    assert (tmp_path / "out/scripts/s.py").is_file()
    assert not (tmp_path / "out/docs").exists()
