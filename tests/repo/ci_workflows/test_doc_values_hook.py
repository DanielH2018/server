"""The `regen-doc-values` prek hook fires on every file a value row reads.

A row whose doc or source the hook's `files` pattern misses is checked only in CI, after
the commit that made it stale. The pattern is written by hand in `prek.toml`, so this holds
it against `VALUES`.

Run: uv run pytest tests/repo/ci_workflows/test_doc_values_hook.py
"""

import re
import tomllib

from _helpers import REPO

from docs.doc_values_lib.readers import staged_paths

HOOK_ID = "regen-doc-values"
CRON = "hosts/components/docs-refresh/templates/docs-refresh.sh.j2"


def _hooks() -> list[dict]:
    config = tomllib.loads((REPO / "prek.toml").read_text())
    return [hook for repo in config["repos"] for hook in repo.get("hooks", [])]


def _hook() -> dict:
    [hook] = [hook for hook in _hooks() if hook.get("id") == HOOK_ID]
    return hook


def test_the_gate_skips_every_path_the_docs_refresh_cron_stages():
    """A doc the hook rewrote in the cron's commit would be left unstaged."""
    staged = staged_paths((REPO / CRON).read_text())
    assert "docs/reference" in staged
    # A staged directory stands for the files under it.
    fired = [
        path
        for path in staged
        if re.search(_hook()["files"], path)
        or re.search(_hook()["files"], f"{path}/page.md")
    ]
    assert fired == []
