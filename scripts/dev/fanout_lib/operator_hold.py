"""Whether a fan-out PR waits on an operator ruling, the one check every landing path asks.

A review batch's PR is landed by its own pipeline (`review_ci.land_draft`, on either host), or
held for a person (`own_surface.pr_problems`). Each asks `hold`, and so does the ruling a
coordinator reads before it lands one (`autoland.problems`). Two sources hold a PR:

- The reviewer's `operator_ruling` field (`review_prompts.FINDINGS_SCHEMA`), which names a
  ruling only the operator can give. The record keeps it as `operator_ask`.
- The PR body: an unchecked box under a heading that names an operator or before-merge step,
  sub-headings between them included, or a line in `HOLD_WORDING`.

A body that could not be read holds the PR too, because a gate that cannot read its input
must not pass it.

Every hold `hold` returns has the reason `operator-step`.
"""

import re

from dev.fanout_lib.pr_hold import FREE, Hold, Reason

# A heading that names a step only a person can do.
OPERATOR_HEADING = re.compile(r"(?i)before[- ]merge|operator")
HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)")
FENCE = re.compile(r"^\s*(`{3,}(?=[^`]*$)|~{3,})")
UNCHECKED = re.compile(r"^\s*[-*]\s*\[ \]")

# Directive wording that holds a PR. Each row names the case it was added for, so a reviewer
# can weigh a new row against the bodies it would hold.
HOLD_WORDING: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("do not merge or land", re.compile(r"(?i)\b(?:do not|don't|must not) (?:merge|land)\b")),
    ("until the operator rules", re.compile(r"(?i)\buntil the operator (?:rules|decides|approves|answers|signs off)")),
    ("held for the operator", re.compile(r"(?i)\bheld for\b[^.\n]{0,40}\boperator")),
    ("awaiting the operator", re.compile(r"(?i)\b(?:awaiting|waiting (?:for|on)) (?:an? |the )?operator")),
    ("needs input, as a line's directive", re.compile(r"(?im)^\W*needs (?:operator )?input\b")),
)  # fmt: skip

BOX = "an unchecked box under "
BODY = "the body says "
REVIEW = "the review asks the operator to rule: "
UNREAD = Hold("the PR body could not be read", Reason.OPERATOR_STEP)
# Opens the bracket that holds a PR's other reason.
ALSO = " (also held: "


def first(waits: Hold, other: Hold) -> Hold:
    """One hold for a PR that `waits` (from `hold`) and `other` may both hold.

    What waits on the operator leads, because `other` reads as a reason a coordinator may land
    past. A body that could not be read asks nothing, so `other` replaces it.
    """
    if not other:
        return waits
    if not waits or waits == UNREAD:
        return other
    return Hold(f"{waits}{ALSO}{other})", waits.reason)


def _prose(body: str) -> list[str]:
    """`body`'s lines outside its code blocks; a block that never closes is read as prose."""
    lines, prose, at = body.splitlines(), [], 0
    while at < len(lines):
        opened = FENCE.match(lines[at])
        end = at
        if opened:
            closes = re.compile(rf"\s*{opened[1][0]}{{{len(opened[1])},}}\s*")
            end = next(
                (n for n in range(at + 1, len(lines)) if closes.fullmatch(lines[n])), at
            )
        if end == at:
            prose.append(lines[at])
        at = end + 1
    return prose


def _open_box(body: str) -> str:
    """The operator heading over the first unchecked box that has one, "" when none has.

    A level-one heading counts only for the boxes directly under it, because a page title that
    names the operator stands over every box of the template.
    """
    above: list[tuple[int, str]] = []
    for line in _prose(body):
        found = HEADING.match(line)
        if found:
            level = len(found[1])
            above = [*(h for h in above if h[0] < level), (level, found[2].strip())]
        elif UNCHECKED.match(line):
            enclosing = [title for level, title in above[:-1] if level > 1]
            for title in (*(title for _, title in above[-1:]), *reversed(enclosing)):
                if OPERATOR_HEADING.search(title):
                    return title
    return ""


def hold(body: str | None, review_ask: str = "") -> Hold:
    """Why the PR waits on the operator. First reason wins.

    Args:
        body: the PR body as GitHub returned it; None when the read failed.
        review_ask: the reviewer's `operator_ruling`, "" when it asked for none.
    """
    if review_ask.strip():
        return Hold(REVIEW + review_ask.strip(), Reason.OPERATOR_STEP)
    if body is None:
        return UNREAD
    heading = _open_box(body)
    if heading:
        return Hold(f"{BOX}'{heading}'", Reason.OPERATOR_STEP)
    for _, pattern in HOLD_WORDING:
        said = pattern.search(body)
        if said:
            return Hold(f"{BODY}'{said.group(0).strip()}'", Reason.OPERATOR_STEP)
    return FREE
