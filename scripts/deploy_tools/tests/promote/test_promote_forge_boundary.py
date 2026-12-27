"""`promote.py` reaches GitHub and GHCR only through `forge.py`.

The census reads its imports, and those of the modules it is split into: no HTTP library, and
no `subprocess`, so none can start `gh` itself.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_forge_boundary.py
"""

import ast
from pathlib import Path

import pytest

from deploy_tools import promote
from lib.repo_paths import REPO

PROMOTE = Path(promote.__file__)
# The modules split out of promote.py, read from disk so a fourth is held to the boundary too.
PROMOTE_LIB = sorted(PROMOTE.with_name("promote_lib").glob("*.py"))
PROMOTE_LIB_MEMBERS = frozenset(
    {
        "wait.py",
        "verify_promotion.py",
        "prune.py",
        "forward_only.py",
        "reads.py",
        "ci_contexts.py",
        "stateful.py",
        "reboot_window.py",
        "reset.py",
        "wait_reads.py",
    }
)

# `promote.py` imports it bare, so it is held to the boundary too.
CI_VERDICT = REPO / "hosts" / "lib" / "ci_verdict.py"

# The modules that make no forge call, so import no adapter.
CHECKOUT_ONLY = frozenset(
    {
        "ci_verdict.py",
        "controller_rollout.py",
        "decision.py",
        "flux_status.py",
        "supersede.py",
        "reboot_window.py",
        "serial.py",
        "storage_rollout.py",
        "verify_handoff.py",
    }
)
# `subprocess` and `pty` are here because `gh` and `cosign` are forge calls too.
FORBIDDEN = (
    "urllib",
    "http",
    "requests",
    "httpx",
    "urllib3",
    "socket",
    "subprocess",
    "pty",
)

# An allowlist, not a denylist: several `lib` modules start their own subprocesses, and a new one
# would pass a denylist unseen.
ALLOWED_LIB = frozenset(
    {
        "lib.cli_help",
        "lib.cluster_pin",
        "lib.exit_codes",
        "lib.git",
        "lib.host_modules",
        "lib.image_digests",
        "lib.path_kinds",
        "lib.progress",
        "lib.removes_object",
        "lib.repo_paths",
        "lib.role_paths",
        "lib.summary",
        "lib.tag_kinds",
        "lib.yaml_fast",
    }
)

# The packages whose `from <package> import <name>` imports a module named `<package>.<name>`.
PACKAGES = {"lib", "deploy_tools"}

# The `os` functions that start a process, which promote.py's `import os` would reach.
_OS_EXEC = ("system", "popen", "exec", "spawn", "posix_spawn", "fork")

ADAPTER = "deploy_tools.forge"


def imported_modules(source: str) -> set[str]:
    """Every module name an `import` or `from ... import` in `source` names.

    `from lib import yaml_fast` names `lib.yaml_fast`, so ALLOWED_LIB sees the module
    rather than the package, and `from deploy_tools import forge` names the adapter.
    """
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module in PACKAGES:
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _os_exec_uses(source: str) -> set[str]:
    """Each `os.<exec>` attribute and `from os import <exec>` name in `source`."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ):
            name = node.attr
        elif isinstance(node, ast.ImportFrom) and node.module == "os":
            found.update(
                f"os.{alias.name}"
                for alias in node.names
                if alias.name.startswith(_OS_EXEC)
            )
            continue
        else:
            continue
        if name.startswith(_OS_EXEC):
            found.add(f"os.{name}")
    return found


def forbidden_imports(source: str) -> set[str]:
    """Every import or `os` call in `source` that could reach a forge without the adapter."""
    modules = imported_modules(source)
    return (
        {name for name in modules if name.split(".")[0] in FORBIDDEN}
        | {
            name
            for name in modules
            if name.split(".")[0] == "lib" and name not in ALLOWED_LIB
        }
        | _os_exec_uses(source)
    )


def test_the_census_finds_every_promote_lib_member():
    assert PROMOTE_LIB_MEMBERS <= {path.name for path in PROMOTE_LIB}


@pytest.mark.parametrize(
    "module",
    [PROMOTE, *PROMOTE_LIB, CI_VERDICT],
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_promote_imports_the_adapter_and_no_http_library_is_clean(module):
    source = module.read_text(encoding="utf-8")
    if module.name not in CHECKOUT_ONLY:
        assert ADAPTER in imported_modules(source)
    assert forbidden_imports(source) == set()


def test_a_module_importing_the_http_library_itself_is_flagged():
    source = "import forge\nimport urllib.request\n\nurllib.request.urlopen('https://ghcr.io')\n"
    assert forbidden_imports(source) == {"urllib.request"}


@pytest.mark.parametrize(
    "source, flagged",
    [
        ("from lib.gh import gh\n", "lib.gh"),
        ("from lib import gh\n", "lib.gh"),
        ("import lib.kubectl\n", "lib.kubectl"),
        ("import os\n\nos.system('gh variable get DEPLOY_HOLD')\n", "os.system"),
        ("from os import popen\n", "os.popen"),
    ],
    ids=[
        "from-lib-gh",
        "from-lib-import-gh",
        "lib-kubectl",
        "os-system",
        "os-popen",
    ],
)
def test_a_module_reaching_gh_through_a_package_or_os_is_flagged(source, flagged):
    assert flagged in forbidden_imports("import forge\n" + source)


def test_the_allowed_package_imports_are_found_in_promote():
    """Non-vacuity for the allowlist."""
    modules = set().union(
        *(
            imported_modules(p.read_text(encoding="utf-8"))
            for p in [PROMOTE, *PROMOTE_LIB]
        )
    )
    assert {"lib.git", "lib.yaml_fast", "ci_verdict"} <= modules
    assert {name for name in modules if name.startswith("lib.")} <= ALLOWED_LIB
