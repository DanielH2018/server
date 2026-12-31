"""Every shipped script finds the `hosts/lib/` modules it imports inside its own host package.

A script imports a module from beside it or from /usr/lib/homelab, where the `host-lib`
component installs the shared ones. The stdlib census stages every component at once, so it
cannot see a host package that lists an importer and leaves out `host-lib`. It also runs only
`uv run --no-project` commands, so it never runs the signer under /usr/bin/python3; the append
check below covers every entry script instead. A copy of a shared module beside a script would
win over the shared one, so only the directories `KEPT_COPIES` names may hold one.

Run: uv run pytest hosts/lib/tests/components/test_host_lib_component.py
"""

import ast
from collections.abc import Mapping
from pathlib import PurePosixPath

import pytest
from _checkout_package import render_daniel_box
from _reconcile_size import imported_modules

from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

HOSTS_LIB_MODULES = frozenset(p.stem for p in (REPO / "hosts" / "lib").glob("*.py"))
SHARED_DIR = PurePosixPath("/usr/lib/homelab")
# Each file `host-lib` installs, relative to SHARED_DIR.
SHARED_FILES = frozenset(
    PurePosixPath(str(entry["dst"])).relative_to(SHARED_DIR)
    for entry in as_object_list(
        as_object(
            yaml_fast.safe_load(
                (REPO / "hosts/components/host-lib/component.yml").read_text()
            ),
            "host-lib component.yml",
        ).get("files"),
        "files",
    )
)
SHARED_MODULES = frozenset(path.name for path in SHARED_FILES)
MODULES = HOSTS_LIB_MODULES | {
    ".".join(path.with_suffix("").parts) for path in SHARED_FILES
}
# Each directory that keeps its own copy of the shared modules, and why.
KEPT_COPIES = {
    PurePosixPath("/usr/lib/homelab/deploy-ui"): (
        "its lib: entries restart deploy-ui.service, which daniel-server lacks"
    ),
}

Files = Mapping[str, tuple[bytes, int]]


def _imported(body: bytes) -> set[str]:
    """The modules in `hosts/lib/` or `host-lib` that `body` imports, by dotted name."""
    names = imported_modules(body.decode())
    return (names | {name.split(".")[0] for name in names}) & MODULES


def _module_file(module: str) -> str:
    return module.replace(".", "/") + ".py"


def _python(files: Files) -> dict[str, bytes]:
    return {dst: body for dst, (body, _mode) in files.items() if dst.endswith(".py")}


def unresolved(files: Files) -> set[tuple[str, str]]:
    """Each (shipped `.py`, module of ours it imports) the package installs nowhere it looks.

    A module in a sub-package resolves through its entry script's directory, so every ancestor
    directory counts, as does /usr/lib/homelab.
    """
    found = set()
    for dst, body in _python(files).items():
        dirs = {*PurePosixPath(dst).parents, SHARED_DIR}
        for module in _imported(body):
            if not {str(d / _module_file(module)) for d in dirs} & files.keys():
                found.add((dst, module))
    return found


def _appends_shared_dir(body: bytes) -> bool:
    """Whether `body` appends /usr/lib/homelab to `sys.path` at module level."""
    for node in ast.parse(body).body:
        match node:
            case ast.Expr(
                value=ast.Call(
                    func=ast.Attribute(attr="append", value=ast.Attribute(attr="path")),
                    args=[ast.Constant(value=value)],
                )
            ) if value == str(SHARED_DIR):
                return True
    return False


def without_append(files: Files) -> set[str]:
    """Each entry script that finds a `hosts/lib/` module only in /usr/lib/homelab, unappended.

    An entry script's own directory is the first `sys.path` entry, so a module beside it needs
    no append.
    """
    found = set()
    for dst, body in _python(files).items():
        if b'if __name__ == "__main__":' not in body:
            continue
        own = PurePosixPath(dst).parent
        shared_only = {
            module
            for module in _imported(body)
            if str(own / _module_file(module)) not in files
            and str(SHARED_DIR / _module_file(module)) in files
        }
        if shared_only and not _appends_shared_dir(body):
            found.add(dst)
    return found


def stray_copies(files: Files) -> set[str]:
    """Each installed copy of a `host-lib` module outside its own place and `KEPT_COPIES`."""
    installed = {SHARED_DIR / path for path in SHARED_FILES}
    return {
        dst
        for dst in files
        if PurePosixPath(dst).name in SHARED_MODULES
        and PurePosixPath(dst) not in installed
        and PurePosixPath(dst).parent not in KEPT_COPIES
    }


def repeated_modules(files: Files) -> set[str]:
    """Each `hosts/lib/` module the package installs twice outside `KEPT_COPIES`."""
    names = [
        PurePosixPath(dst).stem
        for dst in _python(files)
        if PurePosixPath(dst).parent not in KEPT_COPIES
    ]
    return {name for name in HOSTS_LIB_MODULES if names.count(name) > 1}


@pytest.mark.parametrize(
    "host", ["daniel-box", "daniel-server", "daniel-pi0", "daniel-pi5"]
)
def test_each_host_package_ships_what_its_scripts_import_is_clean(host):
    files = host_mode.render_host(host).files
    assert unresolved(files) == set()
    assert without_append(files) == set()
    assert stray_copies(files) == set()
    assert repeated_modules(files) == set()


def test_host_lib_names_the_modules_it_installs():
    assert {"host_lib.py", "ci_verdict.py", "github_rest.py"} <= SHARED_MODULES


def test_a_copy_of_a_shared_module_beside_a_script_is_flagged():
    files = {
        "/usr/lib/homelab/host_lib.py": (b"", 0o644),
        "/usr/lib/homelab/deploy-ui/host_lib.py": (b"", 0o644),
        "/usr/lib/homelab/foo/host_lib.py": (b"", 0o644),
        "/opt/foo/ci_verdict.py": (b"", 0o644),
    }
    assert stray_copies(files) == {
        "/usr/lib/homelab/foo/host_lib.py",
        "/opt/foo/ci_verdict.py",
    }


def test_a_module_two_components_copy_outside_host_lib_is_flagged():
    files = {
        "/usr/lib/homelab/foo/k3s_gates.py": (b"", 0o644),
        "/usr/lib/homelab/deploy-ui/host_lib.py": (b"", 0o644),
        "/usr/lib/homelab/host_lib.py": (b"", 0o644),
    }
    assert repeated_modules(files) == set()
    files["/opt/bar/k3s_gates.py"] = (b"", 0o644)
    assert repeated_modules(files) == {"k3s_gates"}


def test_the_census_reads_the_host_lib_importers():
    files = host_mode.render_host("daniel-box").files
    importers = {
        dst for dst, body in _python(files).items() if "host_lib" in _imported(body)
    }
    assert {
        "/usr/lib/homelab/checkout-sync/checkout_sync.py",
        "/usr/lib/homelab/builder/homelab_repo_sign.py",
        "/usr/lib/homelab/deploy-ui/deploy_ui.py",
    } <= importers


def test_a_package_that_lists_an_importer_without_host_lib_is_flagged(tmp_path):
    files = render_daniel_box(tmp_path, "failure-alert", "checkout-sync").files
    assert unresolved(files) >= {
        ("/usr/lib/homelab/checkout-sync/checkout_sync.py", "host_lib"),
        ("/usr/lib/homelab/checkout-sync/checkout_sync.py", "ci_verdict"),
    }


def test_a_shared_module_in_a_package_is_looked_up_by_its_dotted_name():
    files = {
        "/usr/lib/homelab/github_rest.py": (b"from lib.json_types import x", 0o644)
    }
    assert unresolved(files) == {("/usr/lib/homelab/github_rest.py", "lib.json_types")}
    files["/usr/lib/homelab/lib/json_types.py"] = (b"", 0o644)
    assert unresolved(files) == set()


def test_an_entry_script_that_reads_the_shared_dir_without_appending_it_is_flagged():
    main = b'import host_lib\n\nif __name__ == "__main__":\n    host_lib.log("x")\n'
    files = {
        "/opt/x/run.py": (main, 0o755),
        "/usr/lib/homelab/host_lib.py": (b"", 0o644),
    }
    assert without_append(files) == {"/opt/x/run.py"}
    appended = b'import sys\n\nsys.path.append("/usr/lib/homelab")\n' + main
    assert without_append({**files, "/opt/x/run.py": (appended, 0o755)}) == set()
