"""The census row requiring `sudo k3s` on a documented `kubectl` command that writes."""

import re

from _row_table import Census, Subject, tracked
from lib.facts.citations import is_fact_doc, is_live_doc

_BLOCK = re.compile(r"^[ \t]*```\w*\n(.*?)^[ \t]*```", re.M | re.S)
_INLINE = re.compile(r"`([^`]+)`")
_ROOT_SHELL = re.compile(r"^\s*sudo -[is]\b", re.M)
_WRITE = re.compile(
    r"(?P<admin>\bk3s )?\bkubectl(?: --?[\w-]+(?:[ =](?!-)[^\s-]\S*)?)*? "
    r"(?:create|apply|delete|exec|cp|run|scale|patch|annotate|label|taint|cordon|drain"
    r"|rollout (?:restart|undo)) +(?P<arguments>(?:-\S+ +)*[^-\s|;&][^|;&\n]*)"
)


def _commands(text: str) -> list[str]:
    """Each fenced block and each inline code span, with its wrapped lines joined."""
    blocks = [
        block.replace("\\\n", " ")
        for block in _BLOCK.findall(text)
        if not _ROOT_SHELL.search(block)
    ]
    spans = [" ".join(span.split()) for span in _INLINE.findall(_BLOCK.sub("", text))]
    return blocks + spans


def _writes(text: str) -> list[re.Match[str]]:
    """Every write with an argument, so a sentence that only names `kubectl exec` is not one."""
    return [
        found
        for command in _commands(text)
        for found in _WRITE.finditer(command)
        if "--dry-run" not in found["arguments"] and "*" not in found["arguments"]
    ]


KUBECTL_WRITES_RUN_AS_ADMIN = Census(
    name="kubectl-writes-run-as-admin",
    reason=(
        "Plain `kubectl` on the hosts uses a read-only account, so a documented command that "
        "writes, or runs a program in a pod, stops with `Forbidden`. Write `sudo k3s kubectl "
        "...`."
    ),
    files=lambda: [
        rel for rel in tracked("*.md") if is_live_doc(rel) or is_fact_doc(rel)
    ],
    offence=lambda subject: [
        f"writes with plain kubectl: {' '.join(found[0].split())}"
        for found in _writes(subject.text)
        if not found["admin"]
    ],
    count=lambda subject: len(_writes(subject.text)),
    red=(
        Subject("docs/a.md", "Run `kubectl -n homelab exec deploy/nut -- upsc ups`."),
    ),
    green=(
        Subject(
            "docs/a.md",
            "Run `sudo k3s kubectl -n homelab exec deploy/nut -- upsc ups`, because "
            "`kubectl exec` is refused.",
        ),
    ),
    must_find=frozenset({"docs/recovery/break-glass.md"}),
    allow={
        "docs/claude/claude-shell-permissions.md": "names a command a permission rule matches",
        "docs/deploy/homelab-render.md": "names the order in which `kubectl apply -f` reads a directory",
        "docs/recovery/host-bring-up.md": "the hosts package rewrites this page",
    },
)
