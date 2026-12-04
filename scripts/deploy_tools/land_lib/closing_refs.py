"""Close an issue a merged PR names in `closingIssuesReferences` when GitHub left it open.

GitHub can list an issue as a PR's closing reference and never close it, so `findings.py next`
offers work master already holds. The cause is unknown, so the landing checks the result
rather than the trigger.

`close_stranded` runs in step 1: a later step can crash or wait for hours while `findings.py next`
offers the issue, and a docs-only PR ends there. A failed read or close changes neither the verdict
token nor the exit code, which report the deploy. It goes on `Landing.warnings`, because the
`VERDICT:` line is all `cc-wait land` prints once a landing ends, through a lander unit too.

GitHub closes the issues a moment after the merge, so an open reference is read again after
`GRACE_S`. An issue reopened after the merge stays open, because someone chose that and a landing
can be re-run days later. An issue in another repo stays open, because `gh issue close <n>` would
close this repo's issue of the same number.

`refuse_stray` runs before the merge instead: it refuses a body or a commit message whose
closing keyword is not its own `Closes #N` line, because GitHub closes the issue such a line
names. A commit message counts because GitHub builds the squash commit's body from the commit
messages, and closes an issue named there as it does one named in the PR body.
"""

import re

from lib.json_types import JsonObject, as_object, as_object_list
from deploy_tools.land_lib import gh_read
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import say
from deploy_tools.land_lib.pr_json import CommitMessage

GRACE_S = 15

_QUERY = """
query($owner: String!, $repo: String!, $pr: Int!) {
  repository(owner: $owner, name: $repo) {
    nameWithOwner
    pullRequest(number: $pr) {
      mergedAt
      closingIssuesReferences(first: 50) {
        nodes {
          number state repository { nameWithOwner }
          timelineItems(itemTypes: [REOPENED_EVENT], last: 1) {
            nodes { ... on ReopenedEvent { createdAt } }
          }
        }
      }
    }
  }
}
"""

_FLATTEN = """.data.repository | {
  repo: .nameWithOwner,
  mergedAt: .pullRequest.mergedAt,
  issues: [.pullRequest.closingIssuesReferences.nodes[] | {
    number, state, repo: .repository.nameWithOwner, reopenedAt: .timelineItems.nodes[0].createdAt
  }]
}"""


def _read_refs(ln: Landing) -> JsonObject:
    """The PR's repo and merge time, and each closing reference's state, in `_FLATTEN`'s shape."""
    label = "gh api graphql closing references"
    fields = ("-F", "owner={owner}", "-F", "repo={repo}", "-F", f"pr={ln.opts.pr}")
    args = ("api", "graphql", "-f", f"query={_QUERY}", *fields, "--jq", _FLATTEN)
    return ln.read(lambda: as_object(ln.tools.gh_json(*args), label), label)


def _stranded(refs: JsonObject) -> list[JsonObject]:
    """The open references of `refs` the landing may close."""
    stranded = []
    for issue in as_object_list(refs.get("issues"), "closing references"):
        if issue.get("state") != "OPEN":
            continue
        number = issue.get("number")
        if issue.get("repo") != refs.get("repo"):
            say(
                f"#{number} in {issue.get('repo')} is still open; not closing another repo's issue"
            )
        elif str(issue.get("reopenedAt") or "") > str(refs.get("mergedAt") or ""):
            say(f"#{number} was reopened after the merge; leaving it open")
        else:
            stranded.append(issue)
    return stranded


def close_stranded(ln: Landing) -> None:
    """Close each issue GitHub left open after this merged PR; the caller holds a merged PR."""
    pr = ln.opts.pr
    try:
        if not _stranded(_read_refs(ln)):
            return
        ln.tools.sleep(GRACE_S)
        stranded = _stranded(_read_refs(ln))
    except (gh_read.GhReadFailed, ValueError) as exc:
        ln.warn(
            f"could not read PR #{pr}'s closing references ({exc}); "
            "check that each issue it closes is closed"
        )
        return
    for issue in stranded:
        number = issue.get("number")
        try:
            _close(ln, str(number))
        except gh_read.GhReadFailed as exc:
            ln.warn(
                f"could not close #{number}, which GitHub left open after PR #{pr} "
                f"merged ({exc}); run `uv run python scripts/dev/findings.py close {number} "
                f"--fixed --pr {pr}`"
            )
        else:
            say(f"closed #{number}, which GitHub left open after PR #{pr} merged")


def _close(ln: Landing, number: str) -> None:
    """Close issue `number`, retried: `gh issue close` on a closed issue exits 0 and posts nothing."""
    comment = (
        f"Fixed by PR #{ln.opts.pr}. GitHub left this issue open after the merge, "
        "so the landing closed it."
    )
    ln.read(
        lambda: ln.tools.gh(
            "issue", "close", number, "--reason", "completed", "--comment", comment
        ),
        f"gh issue close {number}",
    )


# A closing keyword anywhere in the body, with or without a colon, closes the issue: "not fixed: #N"
# closes #N.
_KEYWORD = r"close[sd]?|fix(?:e[sd])?|resolve[sd]?"
_CLOSING_REF = re.compile(rf"\b({_KEYWORD})\b:?\s+#(\d+)", re.IGNORECASE)
# One deliberate closing reference with trailing punctuation, so a second keyword on the same line
# is read against what is left.
_CANONICAL_REF = re.compile(rf"\b({_KEYWORD})\b:?\s+#\d+[.,;:)\]]*\s*", re.IGNORECASE)
# Markdown that carries no meaning before a reference; GitHub creates no reference inside a code
# span.
_DECORATION = re.compile(r"^[\s>*_#`~-]+|[\s>*_#`~-]+$")
_SENTENCE_END = re.compile(r"[.!?]$")


def _reference_is_deliberate(prefix: str) -> bool:
    """Whether a closing keyword preceded by `prefix` on its line is the intended kind.

    Deliberate means the keyword opens a clause of its own: it starts the line, follows
    another closing reference, or follows a finished sentence. `Filed and not fixed: #N`
    fails all three.
    """
    rest = _DECORATION.sub("", _CANONICAL_REF.sub("", prefix))
    return not rest or _SENTENCE_END.search(rest) is not None


def stray_closing_refs(body: str) -> list[str]:
    """The lines of `body` whose closing keyword is not a deliberate closing reference.

    GitHub reads the `fixed: #N` in a body that says "Filed and not fixed: #N" as a closing
    keyword, and closes the unfixed follow-up on merge, which drops it from
    `findings.py list` until someone reopens it by hand.

    Set membership cannot tell the two apart: the intentional form and the accidental one are
    the same construct, so a closing reference the PR does not intend looks exactly like one it
    does. POSITION is the discriminator — a keyword that opens a clause is the convention every
    PR body here writes, and one buried mid-sentence is the accident. A body naming an unfixed
    follow-up writes it without a keyword in front of the number: `Filed for later: #N`.

    The clause test is what the corpus forces. A keyword-opens-the-LINE rule flags the repo's
    ordinary `Closes #A. Closes #B.` on one line, and a guard that refuses a fifth of all
    landings is one the operator turns off. Flagging only a keyword that opens no clause
    avoids that.

    Known limits, both deliberate. A keyword inside a fenced code block is still flagged:
    over-flagging costs one `gh pr edit` and under-flagging costs a silently closed finding.
    And only the bare `#N` form is matched, not `owner/repo#N` or a full issue URL, which
    GitHub also closes on — no agent or template here writes either.

    A pure function of one string so the branch is testable without gh.

    Args:
        body: the PR body, as `gh pr view --json body` returns it.

    Returns:
        The stripped offending lines, in order, without duplicates.
    """
    found: list[str] = []
    for line in body.splitlines():
        for match in _CLOSING_REF.finditer(line):
            if _reference_is_deliberate(line[: match.start()]):
                continue
            if line.strip() not in found:
                found.append(line.strip())
    return found


# A line that opens a list item or a quote starts a new line of its own.
_ITEM_START = re.compile(r"^\s*(?:[-*+>]|\d+[.)])\s")
# A trailer-shaped line: a hyphenated key (`Co-Authored-By: …`) or a line of issue references
# (`Refs #3`, `Refs: #3, #4`, `Closes #3 (the first half)`). A prose label such as
# `Follow-up: the PR that` has the same shape, so only a whole paragraph of them is trailers.
# A reference line opens capitalised: a lowercase `closes #5.` is the tail of a wrapped sentence.
_TRAILER = re.compile(
    r"^[A-Za-z]\w*(?:-\w+)+:\s"
    r"|^[A-Z][\w-]*:?\s+#\d+(?:[,\s]+#\d+)*(?:\s*\([^)]*\))?[.,;]?$"
)
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")


def _unwrap(message: str) -> list[str]:
    """`message`'s lines with each hard-wrapped continuation joined onto the line it continues.

    A paragraph whose every line is trailer-shaped is a trailer block, as git reads one, and
    keeps its lines. In any other paragraph a line continues the one above unless it opens a
    list item or a quote. A list item or a quote is continued only by an indented line, its
    hanging indent, so a `Closes #N` line directly under a list stays its own line.
    """
    lines: list[str] = []
    for paragraph in _PARAGRAPH_BREAK.split(message):
        raws = [raw for raw in paragraph.splitlines() if raw.strip()]
        texts = [" ".join(raw.split()) for raw in raws]
        if all(_TRAILER.match(text) for text in texts):
            lines += texts
        else:
            lines += _join_wrapped(raws, texts)
        lines.append("")
    return lines


def _join_wrapped(raws: list[str], texts: list[str]) -> list[str]:
    """One prose paragraph's lines, each wrapped line joined onto the line it continues."""
    joined: list[str] = []
    for raw, text in zip(raws, texts, strict=True):
        in_item = bool(joined) and _ITEM_START.match(joined[-1]) is not None
        hangs = raw[:1].isspace() or not in_item
        if joined and hangs and not _ITEM_START.match(raw):
            joined[-1] = f"{joined[-1]} {text}"
        else:
            joined.append(text)
    return joined


def stray_commit_refs(commits: list[CommitMessage]) -> list[str]:
    """Each unwrapped line of `commits`' messages whose closing keyword is not deliberate.

    GitHub builds the squash commit's body from these messages, so a stray keyword in one
    closes its issue on merge just as one in the PR body does. A commit body is hard-wrapped,
    which can put a mid-sentence `closes #N` at the start of a line, where the line rule reads
    it as deliberate. So each wrapped line is joined back onto the line it continues
    (`_unwrap`) before `stray_closing_refs` reads it. A keyword line under an unpunctuated
    prose line is joined too, and so flagged: the wrap cannot be told apart from it. A keyword
    line under a list item, a quote or a trailer is not joined, so it stays deliberate. The
    price is a mid-sentence keyword that a list item's unindented continuation opens, which
    passes: a false refusal stops a good PR on every landing.

    Returns:
        `<headline>: <unwrapped line>` per offending line, in commit order, without
        duplicates.
    """
    found: list[str] = []
    for commit in commits:
        headline = commit.get("messageHeadline", "")
        message = f"{headline}\n\n{commit.get('messageBody', '')}"
        for line in stray_closing_refs("\n".join(_unwrap(message))):
            entry = f"{headline}: {line}"
            if entry not in found:
                found.append(entry)
    return found


def refuse_stray(ln: Landing, body: str, commits: list[CommitMessage]) -> None:
    """Die when the PR body or a commit message carries a closing reference it may not mean.

    Runs beside `_require_author`, before any merge call, because the damage happens AT the
    merge and is not undone by one: reopening the issue is a hand step the operator only takes
    once they notice. The session that hits this is usually not the session that wrote the
    body — the fan-out agent opens the PR on daniel-server and daniel-box lands it — so the
    message says what to rewrite rather than assuming the reader chose the wording.

    Args:
        ln: the landing, which dies on a stray reference.
        body: the PR body, or '' where only the commits are checked.
        commits: the PR's commits, whose messages GitHub builds the squash body from.
    """
    in_body = stray_closing_refs(body)
    in_commits = stray_commit_refs(commits)
    if not in_body and not in_commits:
        return
    listed = [f"body: {line}" for line in in_body]
    listed += [f"commit {line}" for line in in_commits]
    remedy = [
        "Rewrite each reference without a closing keyword in front of the number — "
        '"Filed for later: #N" — or move a deliberate close onto its own `Closes #N` line.'
    ]
    if in_body:
        remedy.append("Fix the body with `gh pr edit`.")
    if in_commits:
        remedy.append(
            "A commit message becomes part of the squash commit's body: reword that commit "
            "on a fresh branch and open a new PR from it, rather than force-pushing this one."
        )
    lines = "\n  ".join(listed)
    ln.die(
        f"PR #{ln.opts.pr} carries a closing keyword that is not a `Closes #N` line, "
        f"so merging it closes an issue this PR may not have fixed (issue #2513):\n"
        f"  {lines}\n" + " ".join(remedy) + " Then re-run this.",
        1,
    )
