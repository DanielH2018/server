#!/usr/bin/env python3
# gen-hooks: library
#   reason: the PreToolUse:Bash rewrite arm, run by bash-pretool.py in its own process
r"""The `bash-pretool.py` arm that routes bare python/pytest through `uv run`.

WHY THE REWRITE EXISTS. This repo requires Python 3.15 (`requires-python = ">=3.15"`), and
the hosts' `/usr/bin/python3` is 3.14 with none of the venv's packages. A bare `pytest` or repo
script therefore reports an ImportError or a version error that reads like a repo bug and is
really an interpreter bug. CLAUDE.md already says to run everything through `uv run`; a
session ran the suite bare anyway, which is what this arm makes structurally impossible rather
than merely documented.

It rewrites the command instead of denying it, so the session gets the answer it asked for
rather than a round-trip. Auto mode is the exception: its classifier refuses a call a hook
changed after its review, so there `bash-pretool.py` denies with this arm's rewrite as the
command to send instead. That refusal costs a round trip, so in auto mode the arm leaves a
command alone when the host interpreter can run every program it would route: each is
`python3 -c` or a heredoc on stdin whose source is visible and imports only the standard
library, or `python3` on a script at a literal absolute path outside every checkout
(`_runs_on_the_host`). `uv run` resolves the venv from the *caller's* working directory, so a
worktree keeps its own checkout — which is why this rewrites the command rather than pinning a
PATH at the primary checkout's `.venv/bin`.

WHY IT IS AN ARM AND NO LONGER ITS OWN HOOK (#3286). It was `uv-python.sh`: 269 lines of bash
and jq, justified by "the interpreter start is the whole cost". Since #2394 `bash-pretool.py`
already puts one Python start on every Bash call, so that cost is already paid and a second
process buys nothing.

The objection the old docstring raised — a rewrite has no verdict to merge, and a rewrite arm
inside a verdict dispatcher would have to decide whether the arms after it judge the old text or
the new one — is answered by running it LAST, after the decision arms have judged the command as
typed. That is what the two separate hooks did: `bash-pretool.sh` registered at order 10 and
`uv-python.sh` at order 20, so every arm already read the text the session typed.

WHAT THE HARNESS DOES with `updatedInput` beside a `permissionDecision`, read from the 2.1.267
bundle so the fold is not a guess:

  * `deny` + a rewrite — the rewrite is dropped and the tool call keeps the text as typed. Both
    hook paths agree: the settings-hook aggregator returns at `deny` before it attaches
    `updatedInput`, and the per-hook consumer's deny branch builds its result without one. The
    command is denied either way, so there is nothing for a rewrite to apply to.
  * `ask` + a rewrite — both ride together. The consumer builds `{behavior: "ask",
    updatedInput}`, and the full permission pipeline then runs on the REWRITTEN command. So an
    `ask` from another arm still prompts, and what it prompts about is `uv run pytest`.
  * a rewrite alone — the separate `hookUpdatedInput` path, which is what this arm's own hook
    used before the fold.

That is the same answer two hooks produced, because the harness flattens every PreToolUse hook's
output into one `{deny, ask, allow, updatedInput, additionalContext}` before deciding. One hook
emitting both keys is indistinguishable from two hooks emitting one each.

FAIL-OPEN IN EVERY BRANCH, unchanged: an arm in front of every Bash call must leave the command
untouched when it cannot understand its input, so every refusal below returns None. A raise is
the same posture by construction — `bash-pretool.py` runs each arm under its own `try/except`,
so this arm raising costs the rewrite and nothing else.

`claude_guard.segment` is NOT the splitter for the rewrite, where it is for every other arm. Its
`Segment` exposes no offsets into the original text and lifts heredoc bodies off the segment, so
it can say where a command begins but not where to splice. Judging needs the segments, so
`_runs_on_the_host` reads them; rewriting needs the offsets.
"""

import ast
import re
import sys
from pathlib import Path

from _hook_common import BashCall, ParsedSegment, Unsplittable, segments

# `*.py` covers a shebang-invoked script that names no interpreter; the path excludes `=`, since
# `P=x.py` is an assignment.
_PROGS = r"(?:python3?|pytest|py\.test|[^\s=]*\.py)"

# A program can end at the thing that ends its segment — `$(cd x; pytest)` ends at `)`, not at a
# space — so the terminator class is wider than whitespace.
_TERMINATOR = r"(?:[\s;&|)]|$)"

# Idempotent by construction: an already-wrapped segment begins with `uv`.
_SEGMENT_PROG = re.compile(rf"^(\s*){_PROGS}{_TERMINATOR}")

# Fast reject: most Bash calls name none of these and pay a single regex.
_INTERESTING = re.compile(r"python|pytest|py\.test|\.py")

# Screened before `_parse_heredoc_delimiter`, which bails on the whole command.
_HEREDOC_OPENER = re.compile(r"^-?[ \t]*[^ \t\n;&|<>()]")

_DELIMITER_END = frozenset(";&|<>()")

# `python` is absent on the hosts, so only `python3` can be left to run there.
_HOST_PYTHON = r"^\s*python3(?:\s+-[IuBEsSPqO]+(?=\s))*"

# The program is one quoted word the shell passes through unchanged.
_INLINE_PROGRAM = re.compile(
    _HOST_PYTHON
    + r"""\s+-[IuBEsSPqO]*c\s*('[^']*'|"(?:[^"$`\\]|\\(?![$`"\\\n]))*")(?=[\s<>]|$)"""
)
_STDIN_PROGRAM = re.compile(_HOST_PYTHON + r"(?:\s+-(?=\s|<|$)|(?=\s*<<))")

# A script named by a literal absolute path, which the shell passes through unchanged.
_SCRIPT_PATH = re.compile(
    _HOST_PYTHON
    + r"""\s+('/[^']*'|"/[^"$`\\]*"|/[^\s'"$`\\*?\[\]{}()<>;&|]+)(?=[\s<>]|$)"""
)


def _parse_heredoc_delimiter(cmd: str, i: int) -> tuple[int, str, bool] | None:
    r"""Read the delimiter word of the heredoc whose `<<` starts at `i`.

    `<<EOF`, `<< EOF`, `<<'EOF'`, `<<"EOF"` and `<<\EOF` all name the same delimiter EOF — the
    quoting decides whether the shell expands the body, which is not something this arm reads.

    Returns:
        `(index, delimiter, strips_tabs)` where `index` is the last character of the delimiter
        word, so the walk's own increment steps past it. None when the delimiter cannot be read,
        which the caller treats as "leave the command alone".
    """
    n = len(cmd)
    j = i + 2
    strips_tabs = False
    word = []
    if j < n and cmd[j] == "-":
        strips_tabs = True
        j += 1
    while j < n and cmd[j] in " \t":
        j += 1
    while j < n:
        ch = cmd[j]
        if ch in "'\"":
            j += 1
            while j < n and cmd[j] != ch:
                word.append(cmd[j])
                j += 1
            if j >= n:
                return None
            j += 1
        elif ch == "\\":
            j += 1
            if j < n:
                word.append(cmd[j])
            j += 1
        elif ch.isspace() or ch in _DELIMITER_END:
            break
        else:
            word.append(ch)
            j += 1
    delimiter = "".join(word)
    if not delimiter:
        return None
    return j - 1, delimiter, strips_tabs


def _skip_heredoc_body(
    cmd: str, i: int, delimiter: str, strips_tabs: bool, starts: list[int]
) -> int | None:
    """Jump from the newline that opens a heredoc body to just past its terminator line.

    The body itself contributes no command start; the position after the terminator does. A
    `<<-` heredoc lets its terminator carry leading tabs (tabs only, never spaces).

    Returns:
        The new index, or None when no terminator line exists — the same posture as an
        unterminated quote: the body's extent is a guess, so nothing is spliced.
    """
    n = len(cmd)
    pos = i + 1
    while pos < n:
        raw = cmd[pos:].split("\n", 1)[0]
        line = raw.lstrip("\t") if strips_tabs else raw
        pos = pos + len(raw) + 1
        if line == delimiter:
            if pos < n:
                starts.append(pos)
            return pos
    return None


def command_starts(cmd: str) -> list[int] | None:
    """The offsets a command starts at, or None when the text cannot be read as shell.

    Position 0, plus every position just past a `;`, `&`, `|` or newline that the shell would
    read as a separator.

    The subtlety this walk exists for is that those same characters occur inside quoted
    arguments, where they separate nothing — `python3 -c 'a; python3 b'` must not take a `uv run`
    spliced into the middle of its -c program. A regex cannot tell the two apart, so quote state
    is tracked explicitly. Separators inside `$(...)` are left as separators on purpose: `echo
    $(cd x; pytest)` really does run pytest as a command there, so rewriting it is correct rather
    than a splice.

    A heredoc body is the other half of the same problem, and the newline is what makes it one:
    the body arrives inside the Bash tool's command text, so every line of it reads as a command
    start. A commit message reached master as `uv run health.py had grown to 938 lines`, and auto
    mode writes files through `cat > foo.py <<'EOF'`, so prose and source are both exposed. The
    body is therefore skipped opaquely — the index jumps past the terminator line rather than the
    walk continuing through it. Skipping rather than parsing is what keeps an apostrophe in
    "doesn't" from flipping the quote state, and a body that itself writes `<<EOF` from opening a
    second heredoc.
    """
    starts = [0]
    state = "none"
    delimiter = None
    strips_tabs = False
    i = 0
    n = len(cmd)
    while i < n:
        c = cmd[i]
        if state == "none":
            if c == "'":
                state = "single"
            elif c == '"':
                state = "double"
            elif c == "\\":
                i += 1
            elif c == "<":
                if cmd[i : i + 3] == "<<<":
                    # A here-string is a single-line redirection: no body to skip.
                    i += 2
                elif cmd[i : i + 2] == "<<" and _HEREDOC_OPENER.match(cmd[i + 2 :]):
                    # Two heredocs on one line are rare enough that bailing beats queueing.
                    if delimiter is not None:
                        return None
                    parsed = _parse_heredoc_delimiter(cmd, i)
                    if parsed is None:
                        return None
                    i, delimiter, strips_tabs = parsed
            elif c in ";&|\n":
                if c == "\n" and delimiter is not None:
                    skipped = _skip_heredoc_body(cmd, i, delimiter, strips_tabs, starts)
                    if skipped is None:
                        return None
                    i, delimiter = skipped, None
                    continue
                starts.append(i + 1)
        elif state == "single":
            # Single quotes take no escapes; only another quote ends them.
            if c == "'":
                state = "none"
        else:
            if c == "\\":
                i += 1
            elif c == '"':
                state = "none"
        i += 1
    # An unterminated quote means every later offset is a guess, so leave the command alone.
    if state != "none":
        return None
    return starts


def rewrite_command(cmd: str) -> str | None:
    """`cmd` with `uv run` spliced in front of every program that needs it, or None.

    None means "leave the command alone", which covers both a command that needs nothing and
    text this arm could not read.
    """
    if not _INTERESTING.search(cmd):
        return None
    starts = command_starts(cmd)
    if starts is None:
        return None
    # Insert from the last offset backwards so the earlier ones stay valid.
    updated = cmd
    for start in reversed(starts):
        match = _SEGMENT_PROG.match(updated[start:])
        if not match:
            continue
        at = start + len(match.group(1))
        updated = updated[:at] + "uv run " + updated[at:]
    return updated if updated != cmd else None


def _program_source(segment: ParsedSegment) -> str | None:
    """The Python source `segment` hands `python3`, or None when the text does not show it."""
    inline = _INLINE_PROGRAM.match(segment.text)
    if inline:
        return inline.group(1)[1:-1]
    # Two `<` are the heredoc operator itself; a third redirects stdin somewhere else.
    if not _STDIN_PROGRAM.match(segment.text) or segment.text.count("<") != 2:
        return None
    if len(segment.heredocs) != 1:
        return None
    body = segment.heredocs[0]
    if not segment.heredoc_quoted[0] and any(char in body for char in "$`\\"):
        return None
    return body


def _imports_only_the_library(source: str) -> bool:
    """True when `source` imports standard-library modules only and leaves `sys.path` alone.

    A wrong answer costs an ImportError the session can read, so an import that `source` hides,
    such as one inside `exec`, is not looked for.
    """
    if "sys.path" in source or "importlib" in source:
        return False
    try:
        tree = ast.parse(source)
    except SyntaxError, ValueError:
        return False
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules.append("." if node.level else node.module or "")
    return all(m.partition(".")[0] in sys.stdlib_module_names for m in modules)


def _runs_outside_every_checkout(segment: ParsedSegment) -> bool:
    """True when `segment` runs a script that no checkout holds.

    The path decides and the file is not read, because the same command often writes it.
    Such a script that needs the venv fails with an ImportError the session can read.
    """
    named = _SCRIPT_PATH.match(segment.text)
    if not named:
        return False
    script = Path(named.group(1).strip("'\"")).resolve()
    return not any((parent / ".git").exists() for parent in script.parents)


def _host_can_run(segment: ParsedSegment) -> bool:
    source = _program_source(segment)
    if source is None:
        return _runs_outside_every_checkout(segment)
    return _imports_only_the_library(source)


def _runs_on_the_host(cmd: str) -> bool:
    """True when the hosts' own `python3` can run every program the rewrite would route."""
    starts = command_starts(cmd)
    if starts is None:
        return False
    try:
        routed = [s for s in segments(cmd) if _SEGMENT_PROG.match(s.text)]
    except Unsplittable:
        return False
    # A program inside `$( )` is a command start and not a top-level segment.
    if len(routed) != sum(bool(_SEGMENT_PROG.match(cmd[at:])) for at in starts):
        return False
    return all(_host_can_run(segment) for segment in routed)


def rewrite(call: BashCall) -> str | None:
    """The rewritten command of `call`, or None to leave the call as typed."""
    updated = rewrite_command(call.command)
    if updated is None:
        return None
    if call.permission_mode == "auto" and _runs_on_the_host(call.command):
        return None
    return updated
