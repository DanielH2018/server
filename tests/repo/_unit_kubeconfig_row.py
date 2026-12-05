"""The census row that holds a non-root unit reaching the cluster to setting `KUBECONFIG`.

k3s's kubectl defaults to `/etc/rancher/k3s/k3s.yaml`, which is root-only. A unit running as
another user with no `KUBECONFIG` reads an empty cluster and exits 0.

"Reaches the cluster" is a closure over what `ExecStart=` runs. A token resolves through the
component's `component.yml` file map, matched on the installed basename (so a `{{ var }}` prefix
needs no rendering), or names a repo script under `scripts/`. From there the row follows a shell
script's `scripts/` references and a Python module's imports and `scripts/` string constants. The
unit reaches the cluster when anything in the closure runs `kubectl` or starts a Claude Code
session, whose agent reads the cluster with kubectl.
"""

import ast
import re
from functools import cache
from pathlib import Path

from _helpers import REPO
from _row_table import Census, Subject, tracked
from lib import yaml_fast
from lib.json_types import as_object

_CLAUDE_CODE_TEMPLATES = "hosts/components/claude-code/templates/*.service*"

_KUBECONFIG_SET = re.compile(
    r"^\s*(?:export\s+)?KUBECONFIG=|^Environment=.*\bKUBECONFIG="
)
_USER = re.compile(r"^User=(.*)$", re.M)
_EXEC_START = re.compile(r"^ExecStart=(.*)$", re.M)
_TOKEN = re.compile(r"[^\s\"']+")
_REPO_SCRIPT = re.compile(r"\bscripts/[\w./-]+\.(?:py|sh)\b")
# A module path a dispatcher hands to `importlib.import_module`, whole or as `fanout.py`'s `LIB` prefix.
_DOTTED_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
_SHELL_KUBECTL = re.compile(r"(?:^|[\s/\"'(])kubectl\b")
# A string constant naming the kubectl binary: `kubectl`, a path to it, or `k3s kubectl`.
_KUBECTL_BINARY = re.compile(r"(?:\S*/)?(?:k3s )?kubectl")

# Every directory a repo module's bare import can resolve against, besides its own.
_IMPORT_ROOTS = (
    REPO / "scripts",
    *sorted(p for p in (REPO / "scripts").iterdir() if p.is_dir()),
    REPO / "hosts" / "lib",
)


def _units() -> list[str]:
    return tracked("hosts/components/*/units/*.service*", _CLAUDE_CODE_TEMPLATES)


def _logical_lines(text: str) -> str:
    return re.sub(r"\\\n", " ", text)


def _runs_as_non_root(text: str) -> bool:
    users = _USER.findall(text)
    return bool(users) and users[-1].strip() not in ("", "root", "0")


@cache
def _installed(component: str) -> dict[str, Path]:
    """The component's file map, as installed basename to the source file it ships."""
    comp_dir = REPO / "hosts" / "components" / component
    spec: dict = as_object(
        yaml_fast.safe_load((comp_dir / "component.yml").read_text()) or {},
        "component.yml",
    )
    sources = {}
    for entry in spec.get("files") or []:
        if "src" in entry:
            sources[Path(entry["dst"]).name] = comp_dir / entry["src"]
        elif "lib" in entry:
            sources[Path(entry["dst"]).name] = REPO / "hosts" / "lib" / entry["lib"]
    return sources


def _exec_targets(rel: str, text: str) -> list[Path]:
    """The files a unit's `ExecStart=` lines run: installed sources and repo scripts."""
    installed = _installed(rel.split("/")[2])
    targets = []
    for command in _EXEC_START.findall(_logical_lines(text)):
        for token in _TOKEN.findall(command):
            name = token.rsplit("/", 1)[-1]
            if "/" in token and name in installed:
                targets.append(installed[name])
        targets += [REPO / m for m in _REPO_SCRIPT.findall(command)]
    return [t for t in targets if t.is_file()]


def _resolve_import(module: str, here: Path) -> Path | None:
    parts = module.split(".")
    for root in (here.parent, *_IMPORT_ROOTS):
        for candidate in (
            root.joinpath(*parts).with_suffix(".py"),
            root.joinpath(*parts, "__init__.py"),
        ):
            if candidate.is_file():
                return candidate
    return None


def _path_built(node: ast.AST) -> str | None:
    """The path a `Path("scripts") / "dir" / "name"` expression of constants builds, else None."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, right = _path_built(node.left), _path_built(node.right)
        return f"{left}/{right}" if left and right else None
    if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords:
        return _path_built(node.args[0])
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


@cache
def _python_facts(path: Path, runs: bool) -> tuple[bool, tuple[Path, ...]]:
    """Whether a module runs kubectl or Claude Code itself, and the files it leads to.

    A module the unit runs leads to the repo scripts its constants name, as `build_docs.py`
    runs each generator. An imported module leads only to its imports and to a script path it
    builds from `Path` parts, as `fanout_lib`'s `LAND_SH` does: `lib.exit_codes` names every
    script in a table of plain strings and runs none of them.
    """
    tree = ast.parse(path.read_text())
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    reaches = False
    leads: list[Path] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            leads += filter(None, (_resolve_import(a.name, path) for a in node.names))
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            reaches |= any(a.name == "kubectl_runner" for a in node.names)
            leads += filter(None, [_resolve_import(node.module, path)])
            leads += filter(
                None,
                (_resolve_import(f"{node.module}.{a.name}", path) for a in node.names),
            )
        elif isinstance(node, ast.Attribute) and node.attr == "kubectl_runner":
            reaches = True
        elif (
            isinstance(node, ast.BinOp)
            and (built := _path_built(node))
            and _REPO_SCRIPT.fullmatch(built)
        ):
            leads.append(REPO / built)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            value = node.value.strip()
            reaches |= bool(_KUBECTL_BINARY.fullmatch(value)) or (
                runs and value == "claude"
            )
            if runs and _REPO_SCRIPT.fullmatch(value):
                leads.append(REPO / value)
            if runs and _DOTTED_MODULE.fullmatch(value):
                leads += filter(None, [_resolve_import(value, path)])
    if runs:
        leads += _registry_rows(tree, path)
    return reaches, tuple(p for p in leads if p.is_file())


def _registry_rows(tree: ast.Module, path: Path) -> list[Path]:
    """Modules a registry row `("review", "review_unit", ...)` names under a dotted `LIB`."""
    prefixes = [
        node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and _DOTTED_MODULE.fullmatch(node.value.value)
    ]
    stems = [
        node.elts[1].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Tuple)
        and len(node.elts) >= 2
        and isinstance(node.elts[1], ast.Constant)
        and isinstance(node.elts[1].value, str)
        and node.elts[1].value.isidentifier()
    ]
    found = (_resolve_import(f"{p}.{s}", path) for p in prefixes for s in stems)
    return [p for p in found if p is not None]


@cache
def _shell_facts(path: Path) -> tuple[bool, tuple[Path, ...]]:
    code = [
        line
        for line in path.read_text().splitlines()
        if not line.lstrip().startswith("#")
    ]
    reaches = any(_SHELL_KUBECTL.search(line) for line in code)
    leads = [REPO / m for line in code for m in _REPO_SCRIPT.findall(line)]
    return reaches, tuple(p for p in leads if p.is_file())


@cache
def _reaches_cluster(start: Path) -> bool:
    """Whether `start`, a file a unit runs, or anything it runs or imports reaches the cluster."""
    seen, todo = {start}, [(start, True)]
    while todo:
        path, runs = todo.pop()
        if path.suffix == ".py":
            reaches, leads = _python_facts(path, runs)
        else:
            reaches, leads = _shell_facts(path)
        if reaches:
            return True
        # A shell script runs what it names; a module imports what it leads to.
        todo += [(p, path.suffix != ".py") for p in leads if p not in seen]
        seen.update(leads)
    return False


def _sets_kubeconfig(text: str, wrappers: list[Path]) -> bool:
    lines = text.splitlines()
    for wrapper in wrappers:
        if wrapper.suffix != ".py":
            lines += wrapper.read_text().splitlines()
    return any(_KUBECONFIG_SET.search(line) for line in lines)


def kubeconfig_unset(subject: Subject) -> list[str]:
    """One hit when a non-root unit's `ExecStart` reaches the cluster without `KUBECONFIG`."""
    text = subject.text
    if not _runs_as_non_root(text):
        return []
    targets = _exec_targets(subject.rel, text)
    starts_claude = any(
        token.rsplit("/", 1)[-1] == "claude"
        for command in _EXEC_START.findall(_logical_lines(text))
        for token in _TOKEN.findall(command)
    )
    if not starts_claude and not any(_reaches_cluster(t) for t in targets):
        return []
    if _sets_kubeconfig(text, targets):
        return []
    return ["runs as a non-root user, reaches the cluster, and sets no KUBECONFIG"]


_DOCS_REFRESH = "hosts/components/docs-refresh/units/homelab-docs-refresh.service.j2"
_B2_BUDGET = (
    "hosts/components/k3s-host-checks/units/homelab-b2-budget-listing.service.j2"
)
_CLAUDE_RC = "hosts/components/claude-code/templates/claude-rc.service.j2"
_LANDER = "hosts/components/claude-code/templates/claude-land@.service.j2"
_SERVER_LANDER = (
    "hosts/components/claude-code/templates/claude-fanout-server-lander.service.j2"
)
_PIPELINE_TIMELINE = (
    "hosts/components/claude-code/templates/claude-pipeline-timeline.service.j2"
)
_BOARD_SYNC = "hosts/components/board-sync/units/homelab-board-sync.service.j2"
_BACKPROP = "hosts/components/backprop/units/homelab-backprop.service.j2"
_WORKTREE_SWEEP = (
    "hosts/components/worktree-sweep/units/homelab-worktree-sweep.service.j2"
)
_LOKI_WITNESS = (
    "hosts/components/loki-route-witness/units/homelab-loki-route-witness.service.j2"
)


def _stripped(rel: str) -> Subject:
    """The unit at `rel` with its `KUBECONFIG` assignment removed, kept at its own path."""
    text = (REPO / rel).read_text()
    text = re.sub(r"^Environment=KUBECONFIG=.*\n", "", text, flags=re.M)
    return Subject(rel, re.sub(r" KUBECONFIG=(?:\{\{.*?\}\}|[^\s{])*", "", text))


def _stripped_as(rel: str, user_line: str) -> Subject:
    """`_stripped(rel)` with its `User=` line replaced by `user_line`."""
    text, n = re.subn(
        r"^User=.*\n", user_line, _stripped(rel).text, count=1, flags=re.M
    )
    assert n == 1, f"{rel} has no User= line to replace"
    return Subject(rel, text)


UNITS_REACHING_THE_CLUSTER_SET_KUBECONFIG = Census(
    name="non-root-units-reaching-the-cluster-set-kubeconfig",
    reason=(
        "k3s's kubectl defaults to /etc/rancher/k3s/k3s.yaml, which only root reads. A unit "
        "running as another user without KUBECONFIG reads an empty cluster and exits 0, so a "
        "check reports green over nothing. Set Environment=KUBECONFIG= to the user's own "
        "kubeconfig copy, or export it in the wrapper the unit runs."
    ),
    files=_units,
    offence=kubeconfig_unset,
    red=(
        _stripped(_DOCS_REFRESH),
        _stripped(_B2_BUDGET),
        _stripped(_CLAUDE_RC),
        # fanout.py imports its subcommand by name, and autoland runs `Path` parts naming land.sh.
        _stripped(_SERVER_LANDER),
        _stripped(_LANDER),
    ),
    green=(
        Subject(_B2_BUDGET),
        Subject("hosts/components/claude-code/templates/claude-memory-sync.service.j2"),
        # A unit running as root reads k3s.yaml itself, and so does one with no User= line.
        _stripped_as(_B2_BUDGET, "User=root\n"),
        _stripped_as(_B2_BUDGET, ""),
    ),
    min_matches=60,
    must_find=frozenset(
        {
            "hosts/components/infra-map/units/homelab-infra-map.service.j2",
            _DOCS_REFRESH,
            _B2_BUDGET,
            "hosts/components/k3s-host-checks/units/homelab-b2-deletion-accounting.service.j2",
            _CLAUDE_RC,
            "hosts/components/claude-code/templates/claude-bg-resume.service.j2",
            "hosts/components/claude-code/templates/claude-triage@.service.j2",
            _SERVER_LANDER,
            _LANDER,
        }
    ),
    allow={
        _BOARD_SYNC: (
            "findings.py sync-board reads and writes the Project board through gh and runs no "
            "kubectl. The row counts it because findings_lib/precomputed.py imports "
            "land_lib.land_tags, whose own imports reach kubectl"
        ),
        _BACKPROP: (
            "backprop.py alerts reads Prometheus over HTTP and runs findings.py as a "
            "subprocess, and runs no kubectl. The row counts it because it imports "
            "probe_lib, whose subcommand modules reach lib.kubectl"
        ),
        _WORKTREE_SWEEP: (
            "findings.py reap judges claims against worktrees and fan-out manifests and runs "
            "no kubectl. The row counts it for the import the board sync's entry names"
        ),
        _LOKI_WITNESS: (
            "probe.py loki-labels reads Loki over HTTP and runs no kubectl. The row counts it "
            "because probe.py imports every subcommand, some of which reach lib.kubectl"
        ),
        _PIPELINE_TIMELINE: (
            "pipeline_timeline.py imports only RECORD_NAME and SAVED_FORMAT from "
            "fanout_lib.review.api, and runs no landing. The row counts it because that module "
            "imports review_land, which builds the path to land.sh"
        ),
    },
)
