#!/usr/bin/env python3
"""How every first-party script under ``scripts/`` is run, derived from the tree.

The generator renders the page; this module answers the question the page is about, and it
does so without importing a single script it classifies.

WHY IT IS DERIVED RATHER THAN DECLARED. A hand-kept list of "these ones are automated" is
stale the first time someone adds a timer. The tree already says how every script is reached:
``prek.toml`` names the commit gates, the host components' units and timers name the
unattended ones, the workflows name the CI ones, and the import graph names the modules that
are libraries rather than entry points. ``classify`` reads those, so the page cannot drift from
the tree.

The census helpers (``candidates``, ``by_name``) live here rather than in the generator
because ``classify`` is their heaviest caller, and because the ``--help`` test needs the same
"which files are scripts" answer without importing the generator. ``is_candidate`` is the
predicate behind ``candidates``: nothing outside this module calls it, so it stays out of
``__all__``.
"""

import ast
import functools
import re
import tomllib
from collections.abc import Callable
from pathlib import Path

from lib.import_closure import files_run, imports
from lib.invocation_sites import (
    claude_hook_files as _claude_hook_files,
    workflow_files as _workflow_files,
)
from lib import yaml_fast
from lib.json_types import as_list, as_object
from lib.repo_paths import BUILDER_FILE, K8S_ROLES, REPO, SCRIPTS, builder_files

__all__ = [
    "ARGV_RE",
    "RUNS",
    "by_name",
    "candidates",
    "classify",
    "file_text",
    "importers",
]

_EXCLUDED_PREFIXES = ("test_", "_")
_EXCLUDED_NAMES = {"conftest.py"}
# No person or cron runs these; editing one renames the Job, so the entry-point rules do not reach
# them.
_JOB_FILES = "job_files"

SUFFIXES = (".py", ".sh")

# Most-demanding first; a script reached more than one way takes the highest.
RUNS = {
    "scheduled": "a timer runs it unattended",
    "gate": "every commit, CI run, deploy or Claude session runs it",
    "library": "imported by another script — not an entry point",
    "adhoc": "a person runs it",
}
_PRECEDENCE = ("adhoc", "library", "gate", "scheduled")

# `*` on the directory group: a script may sit any number of directories under scripts/.
_SCRIPT_REF_RE = re.compile(
    r"(?:\./|/)?(scripts/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_-]+\.(?:py|sh))"
)

# A whole string literal that is a script path: one argv element, not a sentence naming a script.
ARGV_RE = re.compile(r"(?:\./)?(scripts/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_-]+\.(?:py|sh))")

# A shell assignment whose whole value is a script's path, such as the line that sets a launcher.
_ASSIGNED_PATH_RE = re.compile(
    r"[A-Za-z_]\w*=(?:\{\{[^{}]*\}\}|[^\s{}])*scripts/\S+\.(?:py|sh)"
)

# A line that RUNS a script, not one that mentions it; docs and comments name scripts far more
# often.
_RUN_CONTEXT_RE = re.compile(
    r"uv run|python|bash|/bin/sh|\bexec\b|entry\s*=|\./scripts/"
)


def _invoked_in(text: str) -> set[str]:
    """The `scripts/...` paths this text actually invokes.

    Three exclusions carry the precision. A comment line is a mention. A line carrying a
    backtick is prose citing a command, which is how every CLAUDE.md and half the role
    defaults name these scripts. A line starting with `echo` is a message about a command —
    a shell wrapper printing "or another Claude session (uv run python scripts/dev/fanout.py)"
    on lock contention, and reading that as an invocation would make an interactive tool
    look like part of the deploy path.
    """
    found: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//", "*")):
            continue
        if "`" in line or stripped.startswith("echo"):
            continue
        if not (_RUN_CONTEXT_RE.search(line) or _ASSIGNED_PATH_RE.fullmatch(stripped)):
            continue
        found.update(_SCRIPT_REF_RE.findall(line))
    return found


def file_text(path: Path) -> str:
    """The file's text, or "" when it cannot be read or decoded."""
    try:
        return path.read_text()
    except OSError, UnicodeDecodeError:
        return ""


def _nodes(text: str) -> list[ast.AST]:
    """Every node of Python source, walked once, or none when it does not parse.

    Both readers below scan the whole tree, and `ast.walk` costs more than either scan: a
    `classify()` of the real tree spent most of its time walking each file once per reader.
    """
    try:
        return list(ast.walk(ast.parse(text)))
    except SyntaxError, ValueError:
        return []


def _argv_references(nodes: list[ast.AST]) -> set[str]:
    """The `scripts/...` paths a string literal in Python source names, given as its `_nodes`.

    `build_docs.py` runs the reference generators through `subprocess`, so the path is one
    element of an argv list and the word `python` is several lines away — the line scan
    cannot see it. Docstrings are skipped: every generator's own `Usage::` block names
    itself, and a `See scripts/diagnostics/probe.py` in a docstring is a mention.

    The string must be a bare path and nothing else. `session-health.py` carries the
    sentence "…the staleness gate (scripts/deploy_tools/land_lib/classify.py, exit 4)…" in a
    string it prints, and reading that as an invocation would put a deploy gate behind a session hook.

    A dict key is skipped too. It names a file as data, never as an argv element: the
    retired deployer's `SETUP_FILES_SHIPPED_BY_OTHER_ROLES` was keyed by module paths.
    """
    keys = {key for node in nodes if isinstance(node, ast.Dict) for key in node.keys}
    docstrings = {
        node.body[0].value
        for node in nodes
        if isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    # A `*_PREFIXES` entry is matched against a diff, never run; an argv list is not skipped.
    prefixes = {
        element
        for module in nodes
        if isinstance(module, ast.Module)
        for stmt in module.body
        if isinstance(stmt, ast.Assign)
        and isinstance(stmt.value, (ast.Tuple, ast.List))
        and any(
            isinstance(t, ast.Name) and t.id.endswith("_PREFIXES") for t in stmt.targets
        )
        for element in stmt.value.elts
    }
    found: set[str] = set()
    for node in nodes:
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node not in docstrings
            and node not in keys
            and node not in prefixes
        ):
            match = ARGV_RE.fullmatch(node.value.strip())
            if match:
                found.add(match.group(1))
    return found


def _literal_segments(node: ast.AST) -> list[str]:
    """The string literals a path-building expression supplies, in order.

    Two shapes, because both are written here: `os.path.join(repo, "scripts", "x.py")` and
    `root / "scripts" / "x.py"`. A segment a variable supplies contributes nothing — the
    filename still has to be spelled out for the caller to count.
    """
    if isinstance(node, ast.Call):
        if not (isinstance(node.func, ast.Attribute) and node.func.attr == "join"):
            return []
        args = node.args
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        args = [node.left, node.right]
    else:
        return []
    out: list[str] = []
    for arg in args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            out.append(arg.value)
        else:
            out += _literal_segments(arg)
    return out


def _constructed_path_references(nodes: list[ast.AST]) -> set[str]:
    """The `scripts/...` paths an expression assembles from separate segments, from `_nodes`.

    A caller can build `os.path.join(repo, "scripts", "deploy_tools",
    "staging_expectations.py")`, so no string literal in the file spells the filename next to
    its directory and `_argv_references` cannot see it. The generated page then calls the
    script "no automated caller in the tree". This reader is what stops an assembled path
    from reading that way.
    """
    found: set[str] = set()
    for node in nodes:
        if not isinstance(node, (ast.Call, ast.BinOp)):
            continue
        match = ARGV_RE.fullmatch("/".join(_literal_segments(node)))
        if match:
            found.add(match.group(1))
    return found


def _in_tree(refs: set[str], catalogue: dict[str, Path]) -> set[str]:
    """The filenames of the `refs` paths that are a catalogued script at that very path.

    A path that names no file is a sample string or a stale mention, so it reaches nothing.
    """
    found: set[str] = set()
    for ref in refs:
        name = ref.rsplit("/", 1)[-1]
        if name in catalogue and catalogue[name].as_posix().endswith(f"/{ref}"):
            found.add(name)
    return found


def _invoked_by(path: Path, catalogue: dict[str, Path]) -> set[str]:
    """Everything one file invokes, by whichever reading its language allows.

    Args:
        path: The file to read.
        catalogue: `by_name(scripts)`, built once by the caller. Rebuilding it here walked
            `scripts/` once per file read, which was most of `classify`'s run time.
    """
    text = file_text(path)
    found = _invoked_in(text)
    if path.suffix == ".py":
        nodes = _nodes(text)
        found |= _argv_references(nodes) | _constructed_path_references(nodes)
    return _in_tree(found, catalogue) - {path.name}


def _component_unit_jobs(
    repo: Path, catalogue: dict[str, Path]
) -> list[tuple[str, str, str]]:
    """(script filename, kind, evidence) for each script a host component's unit reaches.

    A unit under `units/` or `templates/` runs a script directly, or a shipped wrapper whose
    template sits in a component. The wrapper installs under `/usr/lib/homelab/<name>`, so a
    wrapper is matched by the template's stem. No timer starts a `name@.service` template unit:
    a session or another program starts it on demand.
    """
    components = repo / "hosts" / "components"
    wrappers = {
        path.name.removesuffix(".sh.j2"): path
        for path in components.glob("*/*/*.sh.j2")
    }
    units = sorted(
        [
            *components.glob("*/units/*.service*"),
            *components.glob("*/templates/*.service.j2"),
        ]
    )
    reached: list[tuple[str, str, str]] = []
    for unit in units:
        on_demand = unit.name.partition(".")[0].endswith("@")
        kind, label = ("gate", "unit") if on_demand else ("scheduled", "timer")
        for line in file_text(unit).replace("\\\n", " ").splitlines():
            if not line.startswith("ExecStart"):
                continue
            command = line.partition("=")[2]
            direct = _in_tree(set(_SCRIPT_REF_RE.findall(command)), catalogue)
            reached += [(script, kind, f"{label}: {unit.name}") for script in direct]
            wrapper = wrappers.get(Path(command.split()[0].lstrip("+")).name)
            if wrapper is not None:
                reached += [
                    (script, kind, f"{label}: {unit.name} (via {wrapper.name})")
                    for script in _in_tree(_invoked_in(file_text(wrapper)), catalogue)
                ]
    return reached


def _component_shared_jobs(
    repo: Path, catalogue: dict[str, Path]
) -> list[tuple[str, str, str]]:
    """(script filename, kind, evidence) for each script a component with a timer ships.

    A `shared:` file entry installs a script of this tree under another name, so the unit that
    runs it spells no `scripts/` path. A module nothing can run is left to its importers.
    """
    reached: list[tuple[str, str, str]] = []
    for path in sorted((repo / "hosts" / "components").glob("*/component.yml")):
        spec = as_object(yaml_fast.safe_load(file_text(path)) or {}, str(path))
        enabled = as_object(spec.get("enable") or {}, f"{path} enable")
        if not any(unit.endswith(".timer") for unit in enabled):
            continue
        for entry in as_list(spec.get("files") or [], f"{path} files"):
            name = str(as_object(entry, f"{path} files entry").get("shared", ""))
            script = catalogue.get(name)
            if script is None:
                continue
            if script.suffix == ".sh" or _has_main_guard(file_text(script)):
                rel = path.relative_to(repo).as_posix()
                reached.append((name, "scheduled", f"timer: {rel} ships it"))
    return reached


def _invocation_sites(repo: Path) -> list[tuple[Path, str, str]]:
    """(file, kind, evidence) for every file in the tree that can invoke a script.

    Systemd units are not scanned here: `_component_unit_jobs` reads the host components' units.
    """
    sites: list[tuple[Path, str, str]] = []

    prek = repo / "prek.toml"
    if prek.is_file():
        sites.append((prek, "gate", "prek hook (every commit)"))

    for path in _workflow_files(repo):
        sites.append((path, "gate", f"CI: {path.name}"))

    for path in _claude_hook_files(repo):
        sites.append((path, "gate", f"Claude hook: {path.name}"))

    trees = (
        (repo / "k8s" / "roles", "deploy"),
        (repo / "hosts" / "components", "host package"),
    )
    patterns = (
        "*/templates/*",
        "*/files/*",
        "*/files/*/*",
    )
    for tree, label in trees:
        for pattern in patterns:
            for path in sorted(tree.glob(pattern)):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.name.startswith("test_"):
                    continue
                rel = path.relative_to(repo).as_posix()
                sites.append((path, "gate", f"{label}: {rel}"))

    return sites


def _is_test_file(path: Path) -> bool:
    """Whether pytest, not a person or a cron, is what runs `path`."""
    return path.name.startswith("test_") or path.name == "conftest.py"


def _pytest_pythonpath(scripts: Path) -> list[Path]:
    """The directories pytest puts on a test's path; none for a tree with no `pyproject.toml`."""
    pyproject = scripts.parent / "pyproject.toml"
    if not pyproject.is_file():
        return []
    options = tomllib.loads(pyproject.read_text())["tool"]["pytest"]["ini_options"]
    return [scripts.parent / entry for entry in options.get("pythonpath", [])]


def _import_graph(scripts: Path, keep: Callable[[Path], bool]) -> dict[str, set[str]]:
    """Module stem -> the filenames satisfying `keep` that import it.

    An import credits a script only when it resolves to a file under `scripts/`. A match on the
    name alone would credit a script with the standard library's `secrets`.
    """
    pythonpath = _pytest_pythonpath(scripts)
    found: dict[str, set[str]] = {}
    for path in filter(keep, _walk(scripts)):
        if path.suffix != ".py":
            continue
        dirs = [path.parent, scripts, *(pythonpath if _is_test_file(path) else [])]
        for module, names in imports(path, _nodes(file_text(path))):
            _, files = files_run(module, names, dirs) or (path, [])
            for file in files:
                if scripts in file.parents and file.stem != path.stem:
                    found.setdefault(file.stem, set()).add(path.name)
    return found


def importers(scripts: Path) -> dict[str, set[str]]:
    """Module stem -> the non-test scripts that import it.

    A test importing its subject does not make the subject a library, so `test_*` and
    `conftest` are not importers here.
    """
    return _import_graph(scripts, lambda path: not _is_test_file(path))


def _test_importers(scripts: Path) -> dict[str, set[str]]:
    """Module stem -> the test files that import it.

    A module only a test imports is not a library by the rule above, but a Python module with
    no `__main__` guard is not something a person runs either: there is nothing to run.
    `classify` uses this to say which tests reach it instead of calling it uninvoked.
    """
    return _import_graph(scripts, _is_test_file)


def _imported_names(text: str) -> set[str]:
    """Each name an absolute import in `text` could bind a module to.

    That is the last segment of each module path, and each name taken from one. A relative
    import names a sibling of `text`'s own file, never a module under `scripts/`.
    """
    names: set[str] = set()
    for node in _nodes(text):
        if isinstance(node, ast.Import):
            names |= {alias.name.rsplit(".", 1)[-1] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.rsplit(".", 1)[-1])
            names |= {alias.name for alias in node.names}
    return names


def _main_shape(text: str) -> tuple[bool, bool]:
    """(has a module-level `if __name__ == ...` block, defines a module-level `main`).

    Both are False when the source does not parse.
    """
    try:
        body = ast.parse(text).body
    except SyntaxError, ValueError:
        return False, False
    guarded = any(
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
        for node in body
    )
    return guarded, any(
        isinstance(n, ast.FunctionDef) and n.name == "main" for n in body
    )


def _has_main_guard(text: str) -> bool:
    """Whether Python source has a module-level `if __name__ == ...` block of its own."""
    return _main_shape(text)[0]


def classify(repo: Path = REPO, scripts: Path = SCRIPTS) -> dict[str, tuple[str, str]]:
    """Script filename -> (how it runs, the evidence for saying so)."""
    verdicts: dict[str, tuple[str, str]] = {}
    shape = functools.cache(lambda path: _main_shape(file_text(path)))

    def record(script: str, kind: str, evidence: str) -> bool:
        current = verdicts.get(script)
        if current and _PRECEDENCE.index(current[0]) >= _PRECEDENCE.index(kind):
            return False
        verdicts[script] = (kind, evidence)
        return True

    catalogue = candidates(scripts)
    by_path = {p.name: p for p in catalogue}
    for script, kind, evidence in [
        *_component_unit_jobs(repo, by_path),
        *_component_shared_jobs(repo, by_path),
    ]:
        record(script, kind, evidence)

    invoked = functools.cache(lambda path: _invoked_by(path, by_path))
    for path, kind, evidence in _invocation_sites(repo):
        for script in invoked(path):
            record(script, kind, evidence)

    imported = importers(scripts)
    for stem, callers in imported.items():
        record(f"{stem}.py", "library", f"imported by {', '.join(sorted(callers))}")

    # A role's builder sits outside `scripts/`, so the import graph does not hold it.
    stems = {path.stem for path in catalogue}
    roles = repo / K8S_ROLES.relative_to(REPO)
    for builder in sorted(roles.glob(f"*/{BUILDER_FILE}")):
        text = "\n".join(map(file_text, builder_files(builder.parent)))
        for stem in sorted(_imported_names(text) & stems):
            record(
                f"{stem}.py", "library", f"imported by {builder.parent.name}'s builder"
            )

    # A script another one imports and calls in process runs as often as its caller; only a module
    # with a `__main__` guard counts.
    entry_points = {
        stem
        for stem in imported
        if f"{stem}.py" in by_path and shape(by_path[f"{stem}.py"])[0]
    }
    runs_in_process: dict[str, set[str]] = {}
    for stem in entry_points:
        for caller in imported[stem]:
            runs_in_process.setdefault(caller, set()).add(f"{stem}.py")

    # A dispatcher's target (module-level `main`, no guard) stays a library; what it runs is
    # credited to its importer.
    for stem, stem_callers in imported.items():
        path = by_path.get(f"{stem}.py")
        # A dispatch target: a module-level `main` and no `__main__` guard.
        if path is None or shape(path) != (False, True):
            continue
        runs = runs_in_process.get(f"{stem}.py", set()) | invoked(path)
        for caller in stem_callers:
            runs_in_process.setdefault(caller, set()).update(runs)

    # One script running another inherits the caller's kind; iterated to a fixpoint so a long chain
    # resolves fully.
    callers = {
        path: invoked(path) | runs_in_process.get(path.name, set())
        for path in catalogue
    }
    while True:
        settled = True
        for path, targets in callers.items():
            kind = verdicts.get(path.name, ("adhoc", ""))[0]
            if kind == "library":
                # Propagating "library" onto what a library shells out to would say the wrong thing.
                kind = "adhoc"
            for target in targets:
                if record(target, kind, f"{path.name} ({RUNS[kind]})"):
                    settled = False
        if settled:
            break

    # A module with no `__main__` guard that only a test imports is neither a library nor something
    # a person runs.
    tested = _test_importers(scripts)
    for path in catalogue:
        if path.suffix != ".py" or path.name in verdicts:
            continue
        callers = tested.get(path.stem)
        if callers and not shape(path)[0]:
            record(
                path.name,
                "library",
                f"no `__main__` guard; imported by {', '.join(sorted(callers))}",
            )

    for path in catalogue:
        verdicts.setdefault(path.name, ("adhoc", "no automated caller in the tree"))
    return verdicts


def is_candidate(path: Path) -> bool:
    return (
        path.is_file()
        and path.suffix in SUFFIXES
        and path.name not in _EXCLUDED_NAMES
        and not path.name.startswith(_EXCLUDED_PREFIXES)
        and _JOB_FILES not in path.parts
    )


def _walk(scripts: Path) -> list[Path]:
    """Every file under scripts/, at any depth, skipping compiled caches."""
    return sorted(p for p in scripts.rglob("*") if "__pycache__" not in p.parts)


def candidates(scripts: Path) -> list[Path]:
    """Every first-party script under scripts/, at any depth.

    Depth is not capped, so a module in a nested subdirectory is listed as uncovered rather
    than absent from the page entirely — the failure mode a reference page must not have.

    Filenames stay unique across the subdirectories, which is what lets the rest of this
    module key verdicts and evidence on the bare name rather than a path. That is an
    enforced invariant, not an assumption: see
    `test_no_two_scripts_share_a_basename` in
    `scripts/docs/tests/test_gen_reference_scripts.py` for why keying by path
    would relocate the ambiguity rather than remove it.
    """
    return sorted((p for p in _walk(scripts) if is_candidate(p)), key=lambda p: p.name)


def by_name(scripts: Path) -> dict[str, Path]:
    return {p.name: p for p in candidates(scripts)}
