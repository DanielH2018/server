"""The ssh census row: a script under `scripts/` takes its ssh command line from `lib.ssh`."""

import ast
import re

from _row_table import Census, Subject, tracked

_OPTION = re.compile(r"\b(BatchMode|ConnectTimeout|ControlMaster|ControlPath)\b")
_DOCUMENTED = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _docstrings(tree: ast.Module) -> set[ast.expr]:
    return {
        node.body[0].value
        for node in ast.walk(tree)
        if isinstance(node, _DOCUMENTED)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }


def _own_ssh_command(subject: Subject) -> list[str]:
    """Each argv that starts with `"ssh"`, and each ssh option spelled in a string."""
    if "ssh" not in subject.text and not _OPTION.search(subject.text):
        return []
    try:
        tree = ast.parse(subject.text)
    except SyntaxError:
        return []
    docstrings = _docstrings(tree)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            first = node.elts[0]
            if isinstance(first, ast.Constant) and first.value == "ssh":
                hits.append(f"line {node.lineno}: an argv that starts with ssh")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node not in docstrings and _OPTION.search(node.value):
                hits.append(f"line {node.lineno}: an ssh option")
    return hits


SSH_COMMANDS_COME_FROM_LIB = Census(
    name="ssh-commands-come-from-lib",
    reason=(
        "`lib.ssh.ssh_argv` sets BatchMode and a connect timeout, so a cron cannot hang on a "
        "prompt or a silent host, and it hops to daniel-pi0 through daniel-box, the one host "
        "whose key the Pi accepts. Seven copies had drifted: one set neither option, and one "
        "lacked the hop. A program that takes the ssh command as an option gets "
        "`lib.ssh.ssh_command`. Code under `hosts/` and a role's `files/` is out of scope: it "
        "deploys to hosts without `scripts/lib`."
    ),
    files=lambda: [rel for rel in tracked("scripts/*.py") if "/tests/" not in rel],
    offence=_own_ssh_command,
    red=(
        Subject("a.py", 'argv = ["ssh", host, command]\n'),
        Subject("b.py", 'cmd = [ssh, "-o", f"ConnectTimeout={T}", host, remote]\n'),
        Subject("c.py", 'cmd = ["rsync", "-e", "ssh -o BatchMode=yes", src, dst]\n'),
    ),
    green=(
        Subject("a.py", "argv = ssh_argv(host, command)\n"),
        Subject("b.py", '"""The ssh leg\'s own ConnectTimeout is 8s."""\n'),
        Subject("c.py", 'if find_tool("ssh") is None:\n    raise SystemExit(1)\n'),
    ),
    min_matches=400,
    must_find=frozenset(
        {
            "scripts/deploy_tools/land_lib/line.py",
            "scripts/deploy_tools/land_lib/lock_files.py",
            "scripts/dev/fanout_lib/transport.py",
            "scripts/dev/pipeline_timeline.py",
            "scripts/diagnostics/probe_lib/core.py",
            "scripts/diagnostics/probe_lib/host_reader.py",
        }
    ),
    allow={
        "scripts/lib/ssh.py": "the owner of the ssh command line",
        "scripts/docs/doc_values_lib/rows_hosts.py": (
            "a pattern that reads a host script's connect timeout to check a doc against it"
        ),
        "scripts/deploy_tools/land_lib/turn.py": (
            "a lock session held open for a whole landing, with keepalives no other call sets"
        ),
    },
)
