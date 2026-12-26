"""The `regen-doc-values` prek hook skips every path the docs-refresh cron stages.

Run: uv run pytest tests/repo/ci_workflows/test_doc_values_hook.py
"""

import re
import tomllib

from _helpers import REPO

from docs.doc_values_lib.readers import staged_paths

HOOK_ID = "regen-doc-values"
CRON = "hosts/components/docs-refresh/templates/docs-refresh.sh.j2"


def _pattern() -> str:
    config = tomllib.loads((REPO / "prek.toml").read_text())
    [hook] = [
        hook
        for repo in config["repos"]
        for hook in repo.get("hooks", [])
        if hook.get("id") == HOOK_ID
    ]
    return hook["files"]


def test_the_gate_skips_every_path_the_docs_refresh_cron_stages():
    """A doc the hook rewrote in the cron's commit would be left unstaged."""
    staged = staged_paths((REPO / CRON).read_text())
    assert "docs/reference" in staged
    # A staged directory stands for the files under it.
    paths = [p for path in staged for p in (path, f"{path}/page.md")]
    fired = [path for path in paths if re.search(_pattern(), path)]
    assert fired == []
