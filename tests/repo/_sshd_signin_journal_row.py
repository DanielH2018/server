"""The census row refusing a journal search for sshd's `Accepted` sign-in lines."""

import re

from _row_table import Census, Subject, lines_matching, tracked

_SIGN_IN_PAGE = "docs/recovery/lost-device.md"

DOCS_SEARCH_AUTH_LOG_FOR_SIGN_INS = Census(
    name="docs-search-auth-log-for-sign-ins",
    reason=(
        "sshd logs a sign-in at `info`, and the hosts' journal stores `notice` and above, so a "
        "journal search for `Accepted` prints nothing and reads as no sign-in. Search "
        "/var/log/auth.log*."
    ),
    files=lambda: [
        rel for rel in tracked("*.md") if not rel.startswith("docs/archive/")
    ],
    offence=lines_matching(re.compile(r"\bjournalctl\b.*\bAccepted\b")),
    red=(
        Subject("a.md", "`sudo journalctl -u ssh -g Accepted -n 20`\n"),
        Subject("a.md", "journalctl -t sshd | grep 'Accepted publickey'\n"),
    ),
    green=(
        Subject("a.md", "sudo zgrep -ah 'Accepted publickey' /var/log/auth.log*\n"),
        Subject("a.md", "journalctl -u ssh -n 20\n"),
    ),
    count=lambda subject: int("auth.log" in subject.text),
    must_find=frozenset({_SIGN_IN_PAGE}),
)
