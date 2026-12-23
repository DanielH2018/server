"""The census row keeping a shell variable off a runbook's `kubectl exec` arguments."""

import re

from _row_table import Census, Subject, tracked

_BLOCK = re.compile(r"^\s*```\w*\n(.*?)^\s*```", re.M | re.S)
_COMMENT_LINE = re.compile(r"^\s*#.*$", re.M)
_SINGLE_QUOTED = re.compile(r"'[^']*'")
_EXEC = re.compile(r"\bkubectl\b[^|;&\n]*?\bexec\b[^|;&\n]*? -- (?P<arguments>[^|\n]*)")


def _exec_arguments(text: str) -> list[str]:
    """What each fenced `kubectl exec` passes after `--`, less its single-quoted parts."""
    found = []
    for block in _BLOCK.finditer(text):
        body = _COMMENT_LINE.sub("", block.group(1)).replace("\\\n", " ")
        found += [
            m["arguments"] for m in _EXEC.finditer(_SINGLE_QUOTED.sub("''", body))
        ]
    return found


RUNBOOK_EXEC_ARGUMENTS_ARE_LITERAL = Census(
    name="runbook-exec-arguments-are-literal",
    reason=(
        "`sudo` and the API server both record the arguments of a `kubectl exec`, so a variable "
        "the calling shell expands there is written to a log. Send the value over stdin: "
        "`printf '%s\\n' \"$VALUE\" | sudo k3s kubectl exec -i ... -- sh -c 'IFS= read -r v; ...'`."
    ),
    files=lambda: [
        rel for rel in tracked("docs/*.md") if not rel.startswith("docs/archive/")
    ],
    offence=lambda subject: [
        f"an exec passes an expanded variable: {arguments.strip()}"
        for arguments in _exec_arguments(subject.text)
        if "$" in arguments
    ],
    count=lambda subject: len(_exec_arguments(subject.text)),
    red=(
        Subject(
            "a.md",
            '```bash\nsudo k3s kubectl exec deploy/a -- \\\n  tool --key "$NEW"\n```\n',
        ),
    ),
    green=(
        Subject(
            "a.md",
            "```bash\nprintf '%s' \"$NEW\" | sudo k3s kubectl exec -i deploy/a -- sh -c '\n"
            '  IFS= read -r key\n  tool --key "$key"\'\n```\n',
        ),
        Subject(
            "a.md", '```bash\nsudo k3s kubectl -n "$NS" exec deploy/a -- id\n```\n'
        ),
    ),
    must_find=frozenset({"docs/deploy/secret-rotation.md"}),
)
