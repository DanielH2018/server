"""The `regen-doc-values` prek hook skips the docs-refresh cron's paths and no row's file.

Run: uv run pytest tests/repo/ci_workflows/test_doc_values_hook.py
"""

import re
import tomllib

from _helpers import REPO

from docs.doc_values import VALUES
from lib.repo_paths import CRON_STAGED

HOOK_ID = "regen-doc-values"


def _hook() -> dict:
    config = tomllib.loads((REPO / "prek.toml").read_text())
    [hook] = [
        hook
        for repo in config["repos"]
        for hook in repo.get("hooks", [])
        if hook.get("id") == HOOK_ID
    ]
    return hook


def test_the_gate_skips_every_path_the_docs_refresh_cron_stages():
    """A doc the hook rewrote in the cron's commit would be left unstaged."""
    assert "files" not in _hook()
    skipped = re.compile(_hook()["exclude"])
    assert all(skipped.search(f"{directory}page.md") for directory in CRON_STAGED)
    assert not [
        path for row in VALUES for path in (row.doc, row.source) if skipped.search(path)
    ]
