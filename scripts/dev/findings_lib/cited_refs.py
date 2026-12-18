"""What an issue body cites: the files it names and the work it says it waits on.

The fan-out's shared-file gates, its brief and `next --json` read `cited_paths`; `open` and
`defer` hint from `waited_on`. Both cut the trailer `findings.py open` writes before they scan.
"""

import re
from collections.abc import Collection

# Files only; the first segment is a bare directory so a hostname never matches.
_CITED_PATH_RE = re.compile(
    r"(?<![\w/.:-])(\.?[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)+\.[A-Za-z0-9]+)(?::\d+)?(?![\w/])"
)


# Cut the trailer before scanning: it names `scripts/dev/findings.py` on every issue.
_TRAILER_RE = re.compile(r"^---[ \t]*\nFingerprint: `[0-9a-f]+`\n.*\Z", re.M | re.S)
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_BARE_NAME_RE = re.compile(r"([A-Za-z0-9_.-]*\.[A-Za-z0-9_-]+)(?::[\w.-]+)?")


def _drop_quoted_output(span: re.Match) -> str:
    """Blank an inline code span that lists two or more paths with commas, else keep it.

    Such a span quotes program output, such as a session banner line or a `next --json` list,
    and names files the issue does not touch. A real citation puts one path in its own span.
    """
    text = span.group(0)
    if "," in text and len(_CITED_PATH_RE.findall(text)) >= 2:
        return ""
    return text


def _named_by(spelled: str, tracked: Collection[str]) -> list[str]:
    """The tracked files whose path is `spelled` or ends with it at a directory boundary."""
    return [t for t in tracked if t == spelled or t.endswith(f"/{spelled}")]


def cited_paths(body: str, tracked: Collection[str] = ()) -> list[str]:
    """Every file an issue body cites, as a repo-root path where one is known, sorted.

    This is the one answer to "which files does this issue touch". The fan-out's two
    shared-file gates, the brief and the `paths` field of `next --json` all read it, so two
    issues that cite one script are one batch, whatever their Domain field says. The
    `--file` an issue was filed with lands only in the fingerprint, so the body's own
    citations are the record.

    The trailer is cut first: it is `findings.py`'s own text, not the finding's. So is an
    inline code span that lists several paths with commas, which quotes program output.

    A body spells a file three ways, and `tracked` decides the last two:

    - A path from the repo root (`scripts/dev/fanout_place.py`) is returned as written.
    - A path from a subdirectory (`fanout_lib/clean.py`) becomes the one tracked file that
      ends with it. With no such file, or several, it stays as written: it may name a file
      the fix creates.
    - A filename with no directory, alone in an inline code span (`` `ci.yml` ``), becomes
      the one tracked file of that name. With no such file, or several, it is dropped: a
      bare word with a dot in it is more often a version or an attribute than a file.

    Args:
        body: the issue body, as gh returns it.
        tracked: the tracked files of the repo the issue is about. Empty resolves nothing,
            so every path comes back as the body spells it and no bare filename counts.
    """
    text = _TRAILER_RE.sub("", (body or "").replace("\r\n", "\n"))
    text = _CODE_SPAN_RE.sub(_drop_quoted_output, text)
    paths = set()
    for spelled in {m.group(1) for m in _CITED_PATH_RE.finditer(text)}:
        hits = [spelled] if spelled in tracked else _named_by(spelled, tracked)
        paths.add(hits[0] if len(hits) == 1 else spelled)
    for span in _CODE_SPAN_RE.finditer(text):
        bare = _BARE_NAME_RE.fullmatch(span.group(0)[1:-1])
        hits = _named_by(bare.group(1), tracked) if bare else []
        if len(hits) == 1:
            paths.add(hits[0])
    return sorted(paths)


_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n")
_WAIT_WORD_RE = re.compile(
    r"(?i)\b(?:once|after|until|waits? (?:on|for)|blocked (?:by|on)|depends on)\b"
)
_ISSUE_REF_RE = re.compile(r"(?<![\w/])#(\d+)\b")
# A target-architecture slice code as the plans spell one: `R4`, `M6`, `H7.53`, `H2.8c`.
_SLICE_RE = re.compile(r"\b([A-Z]\d+(?:\.\d+[a-z]?\d*)?)\b")


def waited_on(body: str) -> tuple[list[int], list[str]]:
    """The issue numbers and slice codes ``body`` says the finding waits on, first seen first.

    A reference counts only when it follows a wait word ("once", "after", "waits on") in the
    same sentence, so a body that merely cites `#n` as history yields nothing. The trailer
    is cut first. This is the evidence `open` and `defer` hint from: a finding that waits on
    other work wants `block`, not a guessed date.
    """
    text = _TRAILER_RE.sub("", (body or "").replace("\r\n", "\n"))
    numbers: list[int] = []
    codes: list[str] = []
    for sentence in _SENTENCE_RE.split(text):
        wait = _WAIT_WORD_RE.search(sentence)
        if not wait:
            continue
        tail = sentence[wait.start() :]
        for n in (int(m) for m in _ISSUE_REF_RE.findall(tail)):
            if n not in numbers:
                numbers.append(n)
        for code in _SLICE_RE.findall(tail):
            if code not in codes:
                codes.append(code)
    return numbers, codes
