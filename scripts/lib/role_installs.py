"""Where a host installs each role script, and which of them a host runs `--no-project`.

A role script runs from the path a host component's `files` entry installs it to, so its
`sys.path` is the install directory, not its tree path. `install_map()` maps each
installed path to its tree source, `stage()` copies the sources to that layout under a temporary root, and
`role_entries()` reads each command a role's or component's files run `--no-project` and
returns the staged copy it runs. `lib.stdlib_only` walks those entries from the stage.

Run: uv run pytest scripts/lib/tests/script_census/test_stdlib_only.py
"""

import atexit
import functools
import re
import shutil
import tempfile
from pathlib import Path

from lib import yaml_fast
from lib.git import tracked_matching
from lib.json_types import as_list, as_object, text_or
from lib.repo_paths import K8S_ROLES, REPO
from renderer.renderer_lib.host_sources import SHARED_FILES

# Stops at a blank line, a `-m` or the next `--no-project`, so it never takes another command's
# script.
_NO_PROJECT = re.compile(r"--no-project\b")
_ROLE_RUN = re.compile(
    r"--no-project\b(?:(?!\n\s*\n|\s-m\s|--no-project\b)[\s\S]){0,400}?"
    r"((?:\{\{[^}]*\}\}|[^\s\"'{}])+\.py)\b"
)
_JINJA = re.compile(r"\{\{\s*([\w|. ]+?)\s*\}\}")
COMPONENTS = REPO / "hosts" / "components"


def _role_of(path: Path) -> Path:
    """The role or component directory `path` sits in."""
    if path.is_relative_to(COMPONENTS):
        return COMPONENTS / path.relative_to(COMPONENTS).parts[0]
    return K8S_ROLES / path.relative_to(K8S_ROLES).parts[0]


@functools.cache
def _defaults(role: Path) -> dict[str, str]:
    """The role's `defaults/main.yml` scalars that hold no template of their own."""
    path = role / "defaults" / "main.yml"
    data = (
        yaml_fast.safe_load(path.read_text(encoding="utf-8"))
        if path.is_file()
        else None
    )
    return {
        k: v
        for k, v in as_object(data or {}, str(path)).items()
        if isinstance(v, str) and "{{" not in v
    }


def _render(text: str, role: Path) -> str:
    """`text` with `role_path` and the role's defaults filled in.

    Anything else stays as written, so a caller tells a resolved path by the absence of `{{`.
    """
    values = {
        **_defaults(role),
        "role_path": str(role),
    }

    def fill(match: re.Match[str]) -> str:
        return values.get(match.group(1), match.group(0))

    return _JINJA.sub(fill, text)


@functools.cache
def install_map() -> dict[str, tuple[Path, Path]]:
    """Each installed `.py` path -> (its source in the tree, the `component.yml` that installs it).

    Two sources for one path raise.
    """
    found: dict[str, tuple[Path, Path]] = {}

    def add(live: str, src: Path, declared_in: Path) -> None:
        if not live.endswith(".py") or not src.is_file():
            return
        if live in found and found[live][0] != src.resolve():
            raise ValueError(
                f"{live} is installed from both {found[live][0]} and {src.resolve()}"
            )
        found.setdefault(live, (src.resolve(), declared_in))

    # A component installs a script by `src:` and a shared module by `lib:` or `shared:`.
    for component in sorted(COMPONENTS.glob("*/component.yml")):
        data = as_object(
            yaml_fast.safe_load(component.read_text(encoding="utf-8")) or {},
            str(component),
        )
        for item in as_list(data.get("files") or [], f"{component} files"):
            entry = as_object(item, f"{component} files entry")
            dst = text_or(entry["dst"])
            src = str(entry.get("src", ""))
            if src.endswith(".py") and ":" not in src:
                add(dst, component.parent / src, component)
            lib = text_or(entry.get("lib"))
            if lib:
                add(dst, REPO / "hosts" / "lib" / lib, component)
            shared = text_or(entry.get("shared"))
            if shared in SHARED_FILES:
                add(dst, REPO / SHARED_FILES[shared], component)
    return found


def _under_stage(live: str) -> str:
    """Installed path `live` relative to the stage root; a `{{ var }}` segment becomes `var`."""
    return _JINJA.sub(r"\1", live).lstrip("/").replace(" ", "")


def staged_path(live: str) -> Path:
    """Where `stage()` puts installed path `live`."""
    return stage() / _under_stage(live)


@functools.cache
def stage() -> Path:
    """A temporary root holding a copy of every installed path at its host layout."""
    root = Path(tempfile.mkdtemp(prefix="stdlib-only-")).resolve()
    atexit.register(shutil.rmtree, root, True)
    for live, (src, _) in install_map().items():
        staged = root / _under_stage(live)
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, staged)
    return root


def tree_source(path: Path) -> Path:
    """The tree file a staged copy was made from; any other path is its own source."""
    if not path.is_relative_to(stage()):
        return path
    sources = {staged_path(live): src for live, (src, _) in install_map().items()}
    return sources.get(path, path)


def role_entry(spelled: str, holder: Path) -> Path:
    """The file a role command runs: a tree path, or the staged copy of an installed one.

    A `$REPO_ROOT/` path is the checkout's own file, at its tree path.
    A path no `files` entry spells resolves by name among the files the same `component.yml`
    installs. Fails closed: a command that maps to no file raises.
    """
    role = _role_of(holder)
    path = _render(spelled, role).replace("$REPO_ROOT/", f"{REPO}/")
    if "{{" not in path:
        if Path(path).is_relative_to(REPO) and Path(path).is_file():
            return Path(path).resolve()
        if path in install_map():
            return staged_path(path)
    same_file = [
        live
        for live, (_, source_file) in install_map().items()
        if source_file == holder and Path(live).name == Path(path).name
    ]
    if len(same_file) == 1:
        return staged_path(same_file[0])
    raise ValueError(
        f"{holder.relative_to(REPO)} runs {spelled} --no-project, and no component "
        f"`files` entry installs it"
    )


def role_entries() -> list[tuple[Path, tuple[str, ...]]]:
    """Each script a role or a component runs `--no-project`, run with no subcommand.

    No subcommand means every call-time import of the entry counts, which over-covers a
    script with two subcommands rather than parsing which one each cron passes.
    """
    found = []
    sources = tracked_matching(
        REPO,
        *(
            f"{root}/**/*{suffix}"
            for root in ("k8s/roles", "hosts/components")
            for suffix in (".yml", ".yaml", ".j2")
        ),
        skip_dirs=("tests",),
    )
    for path in sources:
        found += [
            (role_entry(spelled, path), ())
            for spelled in _scripts_run(command_text(path), path)
        ]
    return found


def command_text(path: Path) -> str:
    """`path`'s text with its comment lines dropped.

    A comment line drops out rather than going blank: a task may comment inside its argv list,
    and a blank line ends a command.
    """
    return "\n".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith(("#", "{#"))
    )


def no_project_spans(text: str) -> list[tuple[int, int]]:
    """The span of each script path a `--no-project` command in `text` runs, as spelled."""
    found = []
    for flag in _NO_PROJECT.finditer(text):
        match = _ROLE_RUN.match(text, flag.start())
        if match is not None:
            found.append(match.span(1))
    return found


def _scripts_run(text: str, holder: Path) -> list[str]:
    """The script path each `--no-project` in `text` runs, as spelled.

    Raises:
        ValueError: a `--no-project` names no `.py` path the scan can read, such as a `-m`
            module run or a path further than the scan reaches. Discovery fails closed like
            the mapping does, so a command this cannot read never drops out of the set.
    """
    found = []
    for flag in _NO_PROJECT.finditer(text):
        match = _ROLE_RUN.match(text, flag.start())
        if match is None:
            line = text.count("\n", 0, flag.start()) + 1
            raise ValueError(
                f"{holder.relative_to(REPO)}: the --no-project command on non-comment "
                f"line {line} runs no .py path lib.role_installs can read"
            )
        found.append(match.group(1))
    return found


def installed(directory: Path) -> Path:
    """An out-of-tree directory's staged copy when `stage()` holds one, else `directory`.

    A script that inserts an absolute install directory imports what that directory holds on
    the host, not the tree.
    """
    if directory.is_absolute() and not directory.is_relative_to(REPO):
        staged = stage() / directory.relative_to("/")
        if staged.is_dir():
            return staged
    return directory
