"""docs.reference.size: the repo-size page, from a scratch repository with backdated history.

The scratch history has three commits, 120, 60 and 5 days before `_NOW`. Whether the generator
measures "30 and 90 days earlier" from `now` or from HEAD's commit date, the 60-day commit is the
30-day value and the 120-day commit is the 90-day value.
"""

import re
from datetime import datetime, timedelta, timezone

from _shell_render import rendered_shell_text
from docs.reference import size
from lib.git_testing import git, init_repo, scrub_process_git_env, scrubbed_env
from lib.repo_paths import CRON_STAGED

_NOW = datetime(2026, 11, 14, 12, tzinfo=timezone.utc)

# Each state adds to the one before; a value is the file's line count.
OLD = {
    "k8s/a/x.yml": 17,
    "k8s/a/tests/test_x.py": 11,
    ".claude/hooks/h1.py": 15,
}
MID = OLD | {
    "k8s/b/y.yml": 24,
    "scripts/tests/test_tool.py": 38,
    ".claude/hooks/h2.py": 35,
    ".claude/hooks/h3.py": 16,
}
NEW = MID | {
    "k8s/d/w.yml": 82,
    "scripts/tests/test_more.py": 29,
    "scripts/tests/test_new.py": 44,
    ".claude/hooks/h4.py": 52,
}


def _commit_state(repo, state, days_ago):
    for rel, n in state.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(f"{rel} {i}\n" for i in range(n)))
    git(repo, "add", "-A")
    stamp = (_NOW - timedelta(days=days_ago)).isoformat()
    env = scrubbed_env(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    git(repo, "commit", "-q", "-m", f"{days_ago}d", "--no-gpg-sign", env=env)


def _scratch_repo(tmp_path, monkeypatch):
    scrub_process_git_env(monkeypatch)
    repo = init_repo(tmp_path / "repo")
    for state, days_ago in ((OLD, 120), (MID, 60), (NEW, 5)):
        _commit_state(repo, state, days_ago)
    return repo


def _size_run(repo, out, now, capsys):
    assert size.main(["--out", str(out)], repo=repo, now=now) == 0
    return capsys.readouterr().out


def test_a_cron_commit_leaves_the_page_unwritten_the_next_day(
    tmp_path, monkeypatch, capsys
):
    repo = _scratch_repo(tmp_path, monkeypatch)
    out = tmp_path / "size.md"
    assert "wrote" in _size_run(repo, out, _NOW, capsys)
    cron = NEW | {
        "docs/reference/size.md": 40,
        "docs/assets/generated/map.svg": 12,
    }
    _commit_state(repo, cron, -0.25)
    assert "unchanged" in _size_run(repo, out, _NOW + timedelta(hours=7), capsys)
    assert "unchanged" in _size_run(repo, out, _NOW + timedelta(days=1), capsys)
    _commit_state(repo, cron | {"k8s/e/v.yml": 5}, -1.25)
    assert "wrote" in _size_run(repo, out, _NOW + timedelta(days=2), capsys)


def test_each_value_sits_in_its_own_column(tmp_path, monkeypatch, capsys):
    out = tmp_path / "size.md"
    _size_run(_scratch_repo(tmp_path, monkeypatch), out, _NOW, capsys)
    page = out.read_text()
    assert "\n| `k8s/` | 4 | 134 | 3 | 52 | 2 | 28 |\n" in page
    assert "\n| Test files | 4 | 2 | 1 |\n" in page
    assert re.search(r"^\| Hooks .*\| 4 \| 3 \| 1 \|$", page, re.MULTILINE)


def test_the_unmeasured_paths_are_the_ones_the_docs_refresh_cron_stages():
    cron = rendered_shell_text("components", "docs-refresh", "docs-refresh.sh.j2")
    match = re.search(r"^git add ((?:.*\\\n)*.*)$", cron, re.MULTILINE)
    assert match, "docs-refresh.sh.j2 has no `git add` line"
    staged = set(match.group(1).replace("\\\n", " ").split())
    assert staged == {path.rstrip("/") for path in CRON_STAGED}
