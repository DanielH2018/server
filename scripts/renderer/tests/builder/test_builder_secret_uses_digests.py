"""A secret a role hands to a hash is refused: the digest helpers are no library shapes.

The check trusts a library shape with any argument, so a function that hashes what it is
handed lives outside `renderer.builders`, where a role's call to it is checked.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_uses_digests.py
"""

import ast

import pytest

from lib.repo_paths import BUILDER_FILE, K8S_ROLES, REPO
from renderer.builders.role import ENTRY
from renderer.builders.secret_uses import refused_uses
from renderer.renderer_lib.context import secret_keys

LIBRARY = REPO / "scripts" / "renderer" / "builders"
KNOWN_LIBRARY_MODULES = frozenset({"servarr.py", "workload.py"})
SONARR = K8S_ROLES / "sonarr" / BUILDER_FILE
_API_KEY_ENV = 'workload.secret_env("SONARR_API_KEY", "sonarr-exportarr", "api_key"),\n'
_VERIFY_SCRIPT = 'role_file(ctx, f"files/{script}", rstrip=False),\n        # No retry'
# Each edit to sonarr's builder writes the API key into what a digest-named Job hashes: the
# text it replaces, the text it writes, and how many `digest_job` calls are handed the key.
SECRET_IN_A_JOB = {
    "the env every Job shares": (
        _API_KEY_ENV,
        _API_KEY_ENV
        + '        {"name": "X", "value": f"{ctx[\'sonarr_api_key\']}"},\n',
        2,
    ),
    "the verify Job's script": (
        _VERIFY_SCRIPT,
        "f\"key={ctx['sonarr_api_key']}\",\n        # No retry",
        1,
    ),
}


@pytest.mark.parametrize("entry", [ENTRY, "verify"])
@pytest.mark.parametrize(
    ("anchor", "injected", "calls"),
    SECRET_IN_A_JOB.values(),
    ids=SECRET_IN_A_JOB.keys(),
)
def test_a_secret_a_digest_job_would_hash_is_flagged(entry, anchor, injected, calls):
    text = SONARR.read_text()
    edited = text.replace(anchor, injected, 1)
    assert edited != text
    found = refused_uses(ast.parse(edited), secret_keys(), entry)
    assert len(found) == calls
    assert all("a call that is no library shape" in f for f in found)


# The check trusts a library shape with any argument, so a library function that called one
# of these would hash a role's secret unrefused.
DIGEST_HELPERS = ("renderer.renderer_lib.digest8", "renderer.renderer_lib.digest_job")


def _digest_imports(source: str) -> list[str]:
    """Each import in `source` that reaches a digest helper, as its dotted path."""
    paths = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            paths += [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            paths += [alias.name for alias in node.names]
    return [path for path in paths if path.startswith(DIGEST_HELPERS)]


@pytest.mark.parametrize(
    "source",
    [
        "from renderer.renderer_lib.digest8 import digest8",
        "from renderer.renderer_lib import digest_job",
        "import renderer.renderer_lib.digest_job as jobs",
    ],
)
def test_an_import_of_a_digest_helper_is_flagged(source):
    assert _digest_imports(source)


@pytest.mark.parametrize(
    "source",
    ["import hashlib", "from renderer.renderer_lib.context import secret_keys"],
)
def test_an_import_of_anything_else_is_clean(source):
    assert _digest_imports(source) == []


def test_no_library_module_imports_a_digest_helper():
    modules = {path.name: path for path in LIBRARY.glob("*.py")}
    assert KNOWN_LIBRARY_MODULES <= modules.keys()
    importing = {
        name: found
        for name, path in modules.items()
        if (found := _digest_imports(path.read_text()))
    }
    assert importing == {}
