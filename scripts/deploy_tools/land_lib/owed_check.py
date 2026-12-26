"""The check a PR body leaves for after its deploy, which a settled landing's verdict repeats.

The health gate reads the workload, not the change. The PR template's `Check after the deploy:`
line says how to exercise the change itself, and the session that lands a PR is often not the
one that wrote it. The `VERDICT:` line is all `cc-wait land` prints, so the text goes there.
"""

import re

from deploy_tools.land_lib import gh_read
from deploy_tools.land_lib.landing import Landing

LABEL = "Check after the deploy:"
MAX_CHARS = 400
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_LABEL = re.compile(
    rf"^[ \t]*(?:[-*] )?\**{re.escape(LABEL)}\**", re.IGNORECASE | re.MULTILINE
)
# What ends the text: a heading, a folded write-up, or the attribution footer.
_END = re.compile(r"^(?:#{1,6}\s|</?details|Generated with )", re.MULTILINE)
_NOTHING = re.compile(r"(?:none|nothing|n/a|-)?\.?", re.IGNORECASE)


def owed(body: str) -> str:
    """The check `body` names after `LABEL`, on one line, or "" when it names none."""
    text = _COMMENT.sub("", body.replace("\r\n", "\n"))
    label = _LABEL.search(text)
    if label is None:
        return ""
    rest = text[label.end() :]
    end = _END.search(rest)
    line = " ".join(rest[: end.start() if end else None].split())
    if _NOTHING.fullmatch(line):
        return ""
    if len(line) > MAX_CHARS:
        return f"{line[:MAX_CHARS].rstrip()}… (the PR body has the rest)"
    return line


def notes(ln: Landing) -> list[str]:
    """What a settled landing's detail adds: the owed check, or that its read failed."""
    try:
        check = owed(ln.read_view("body").get("body") or "")
    except (gh_read.GhReadFailed, ValueError) as exc:
        why = " ".join(str(exc).split())
        return [f"could not read the PR body for the check it owes ({why})"]
    return [f"check owed: {check}"] if check else []
