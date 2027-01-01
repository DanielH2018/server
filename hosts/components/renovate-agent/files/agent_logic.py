"""Pure decision logic for the unattended Renovate agent (no I/O — unit-tested).

Decides whether a tick should spend a Claude session at all, and turns the session's result
JSON plus the before/after PR census into the Discord digest. The I/O shell
(renovate_agent.py) only fetches, runs the session, persists, and posts.

The digest is keyed on the MEASURED delta between the open-PR sets, never on the session's
own summary. A session that ended cleanly having achieved nothing still reports
`is_error: false` and still writes a confident closing paragraph, so trusting either would
give this the shape of the docs-refresh deadman that stamped `generators: ok` through two
failures.
"""

import json
import textwrap
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from host_lib import DISCORD_TRUNCATED, clamp_discord
from renovate_repos import DOTFILES, SERVER, PRRef

# Output before the result object is warning or progress text, so the parse scans rather than loads.
_RESULT_TYPE = "result"

# Under host_lib.DISCORD_MAX by the length of the note a delayed post carries.
_MESSAGE_CHARS = 1850
# With the measured message, as many as one flush of the unsent-message queue posts.
_SUMMARY_MESSAGES = 3
_QUOTE = "> "

CENSUS_UNREAD = "the open PRs could not be read"


@dataclass(frozen=True)
class OpenPR:
    number: int
    title: str
    url: str = ""
    # The before/after-census difference is the only signal a comment-only triage leaves on an open
    # PR.
    updated_at: str = ""


@dataclass(frozen=True)
class Gate:
    """Whether this tick runs, and what to say about it.

    `quiet` separates the two kinds of skip. An empty backlog is the steady state and must not
    post — a daily "nothing to do" trains the channel to be ignored. Every other skip names a
    condition an operator has to clear, so it posts.
    """

    run: bool
    reason: str
    quiet: bool = False


@dataclass(frozen=True)
class Outcome:
    """What the `claude -p` process produced. `ok` describes the PROCESS, not the work."""

    ok: bool
    summary: str
    cost_usd: float
    turns: int
    denials: tuple[str, ...]
    error: str = ""
    session_id: str = ""


@dataclass(frozen=True)
class Delta:
    """The measured effect of the run: which Renovate PRs left the open set, and which stayed.

    Leaving the open set is not landing. The renovate-prs skill finishes a `manual —` bump by
    closing the Renovate PR in favour of a superseding PR that stays open for a person,
    so a departed PR is split by the state GitHub reports for it: `resolved` merged, `closed`
    was closed without merging, and `unread` is one whose state lookup failed.

    `touched` is the subset of `remaining` whose `updatedAt` moved during the run — the only
    census-visible trace of a session that commented on or labelled a PR and left it open.
    A Renovate rebase during the run moves `updatedAt` too, and so does a refresh the runner
    asked for, so it is evidence something touched the PR, not proof the session did.
    """

    resolved: tuple[int, ...]
    remaining: tuple[int, ...]
    opened: tuple[int, ...]
    closed: tuple[int, ...] = ()
    unread: tuple[int, ...] = ()
    touched: tuple[int, ...] = ()


def decide(before: Mapping[str, list[OpenPR] | None]) -> Gate:
    """Whether to spend a session this tick, from each repository's open Renovate PRs.

    None marks a repository whose PRs could not be read. That is no empty backlog, so a skip
    beside one posts. The tick does not read `DEPLOY_HOLD`: the lander's `land.sh` refuses a
    landing under it.
    """
    unread = [repo for repo, prs in before.items() if prs is None]
    counts = [f"{len(prs)} in {repo}" for repo, prs in before.items() if prs]
    if counts:
        return Gate(run=True, reason=f"open Renovate PRs: {', '.join(counts)}")
    if unread:
        reason = f"no open Renovate PRs, but {CENSUS_UNREAD} in {', '.join(unread)}"
        return Gate(run=False, reason=reason)
    return Gate(run=False, reason="no open Renovate PRs", quiet=True)


def parse_run(stdout: str, rc: int, timed_out: bool) -> Outcome:
    """Read the session's result object out of `stdout`, tolerating anything printed before it.

    A timeout, a non-zero exit, or unparseable output all produce `ok=False` with the reason in
    `error`, so the caller posts the failure rather than a silent nothing.
    """
    if timed_out:
        return Outcome(
            False, "", 0.0, 0, (), "the session hit its timeout and was killed"
        )
    obj = _last_result_object(stdout)
    if obj is None:
        tail = (stdout.strip().splitlines() or [""])[-1]
        return Outcome(
            False, "", 0.0, 0, (), f"no result JSON on stdout (exit {rc}): {tail[:200]}"
        )
    denials = tuple(
        str(d.get("tool_name") or d) for d in obj.get("permission_denials") or []
    )
    ok = rc == 0 and not obj.get("is_error")
    error = "" if ok else str(obj.get("terminal_reason") or f"exit {rc}")
    return Outcome(
        ok=ok,
        summary=str(obj.get("result") or ""),
        cost_usd=float(obj.get("total_cost_usd") or 0.0),
        turns=int(obj.get("num_turns") or 0),
        denials=denials,
        error=error,
        session_id=str(obj.get("session_id") or ""),
    )


def _last_result_object(stdout: str) -> dict | None:
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("type") == _RESULT_TYPE:
            return obj
    return None


def delta(
    before: list[OpenPR],
    after: list[OpenPR],
    states: Mapping[int, str],
) -> Delta:
    """What actually moved. This, not the session's summary, is what the digest reports.

    `states` maps a PR that left the open set to its GitHub state (`MERGED` or `CLOSED`). A PR
    missing from it is `unread` rather than assumed merged, so a failed lookup cannot read as
    a landing.
    """
    b = {p.number for p in before}
    a = {p.number for p in after}
    gone = sorted(b - a)
    return Delta(
        resolved=tuple(n for n in gone if states.get(n) == "MERGED"),
        remaining=tuple(sorted(b & a)),
        opened=tuple(sorted(a - b)),
        closed=tuple(n for n in gone if states.get(n) == "CLOSED"),
        unread=tuple(n for n in gone if states.get(n) not in ("MERGED", "CLOSED")),
        touched=_touched(before, after),
    )


def _touched(before: list[OpenPR], after: list[OpenPR]) -> tuple[int, ...]:
    """The still-open PRs whose `updatedAt` moved between the two censuses.

    Both timestamps must be present and different. An empty one means the census could not
    read it, and a PR whose timestamp is unreadable must read as no evidence rather than as
    evidence of a touch — the whole point of the field is that a comment-only triage is
    otherwise invisible.
    """
    was = {p.number: p.updated_at for p in before}
    return tuple(
        sorted(
            p.number
            for p in after
            if p.number in was
            and was[p.number]
            and p.updated_at
            and was[p.number] != p.updated_at
        )
    )


def _moves(moved: Delta) -> dict[str, list[int]]:
    return {
        "merged": list(moved.resolved),
        "closed": list(moved.closed),
        "unread": list(moved.unread),
        "left_open": list(moved.remaining),
        "touched": list(moved.touched),
        "opened": list(moved.opened),
    }


def run_record(
    ts: int,
    result: str,
    reason: str = "",
    moved: Mapping[str, Delta | None] | None = None,
    outcome: Outcome | None = None,
    landed: Mapping[str, Iterable[int]] | None = None,
) -> str:
    """One JSON line for `runs.jsonl`, the per-tick record the usage count reads.

    Written on every exit path, skips included, so "how many ticks spent a session" and
    "how many PRs each one merged, closed or left open" are both a count over
    one file. `result` is `skipped`, `blocked`, `ran`, `failed` or `crashed`. The PR fields
    come from the measured delta, never the session's summary. A triage that only comments on
    or labels a PR moves nothing out of the open set, so `touched` — the left-open PRs whose
    `updatedAt` moved during the run — is the only field that records it, and a Renovate
    rebase mid-session moves `updatedAt` as well. `landed` is the PRs the run's own lander
    landed, where `merged` also counts one that anybody else merged during the run.

    These fields hold the server repository's PRs, and the `dotfiles` object holds the same fields
    for that repository. A repository whose open PRs could not be read after the run has none of
    the measured fields, `reason` names it, and its `landed` still says what the run landed.

    `landed` has an entry only for a repository that had an open Renovate PR when the run started.
    So a session that had dotfiles PRs alone writes no `landed` for the server repository, and
    `unlanded_sessions` does not count it.
    """
    rec: dict = {"ts": ts, "result": result, "reason": reason}
    by_repo: dict[str, dict] = {SERVER: rec, DOTFILES: {}}
    for repo, delta_ in (moved or {}).items():
        if delta_ is not None:
            by_repo[repo] |= _moves(delta_)
    if outcome is not None:
        rec |= {
            "cost_usd": round(outcome.cost_usd, 4),
            "turns": outcome.turns,
            "denials": len(outcome.denials),
        }
        if outcome.session_id:
            rec["session_id"] = outcome.session_id
        if problems := harness_problems(outcome.summary):
            rec["harness_problems"] = problems
    for repo, numbers in (landed or {}).items():
        by_repo[repo]["landed"] = list(numbers)
    if by_repo[DOTFILES]:
        rec[DOTFILES] = by_repo[DOTFILES]
    return json.dumps(rec, sort_keys=True)


UNLANDED_METRIC = "homelab_renovate_agent_unlanded_sessions"


def unlanded_sessions(runs: str) -> int:
    """How many of the newest sessions in `runs`, in a row, landed no server PR.

    `runs` is `runs.jsonl`. A line with no `landed` field is no session, had no open server PR to
    land, or is older than the field, so it neither counts nor ends the row.
    """
    count = 0
    for line in reversed(runs.splitlines()):
        try:
            landed = json.loads(line).get("landed")
        except ValueError, AttributeError:
            continue
        if landed:
            break
        if landed is not None:
            count += 1
    return count


def unlanded_textfile(count: int) -> str:
    """The gauge file for `count` sessions in a row."""
    return (
        f"# HELP {UNLANDED_METRIC} Newest Renovate agent sessions in a row that landed no server PR.\n"
        f"# TYPE {UNLANDED_METRIC} gauge\n"
        f"{UNLANDED_METRIC} {count}\n"
    )


HARNESS_PROBLEM = "HARNESS-PROBLEM:"


def harness_problems(summary: str) -> list[str]:
    """Each summary line that starts with `HARNESS-PROBLEM:`, without the prefix; blank ones dropped."""
    return [
        text
        for line in summary.splitlines()
        if line.strip().startswith(HARNESS_PROBLEM)
        and (text := line.strip()[len(HARNESS_PROBLEM) :].strip())
    ]


def _names(refs: Iterable[PRRef]) -> str:
    return ", ".join(map(str, refs))


def render_skip(gate: Gate, host: str) -> str:
    return f"renovate-agent: skipped on {host} — {gate.reason}."


def _summary_messages(summary: str) -> list[str]:
    """`summary` as quoted Discord messages split between lines, at most `_SUMMARY_MESSAGES`.

    Only a line longer than a message is split itself. The last message ends in the truncation
    marker when the summary did not fit. A zero-width space after each `@` stops the text from
    pinging anybody.
    """
    text = summary.strip()
    if not text:
        return []
    messages: list[str] = []
    for line in text.replace("@", "@\u200b").split("\n"):
        pieces = textwrap.wrap(
            line,
            _MESSAGE_CHARS - len(_QUOTE),
            expand_tabs=False,
            replace_whitespace=False,
            drop_whitespace=False,
            break_on_hyphens=False,
        )
        for quoted in (_QUOTE + piece for piece in pieces or [""]):
            if messages and len(messages[-1]) + 1 + len(quoted) <= _MESSAGE_CHARS:
                messages[-1] += "\n" + quoted
            else:
                messages.append(quoted)
    whole, last = messages[: _SUMMARY_MESSAGES - 1], messages[_SUMMARY_MESSAGES - 1 :]
    if last:
        # Any two neighbours are over the limit together, so a fourth message always gets cut.
        clamped = clamp_discord("\n".join(last), _MESSAGE_CHARS)
        # A cut just after a quote mark would post that mark as a line of its own.
        bare = "\n" + _QUOTE.rstrip() + DISCORD_TRUNCATED
        whole.append(clamped.replace(bare, DISCORD_TRUNCATED))
    return whole


def _of(moved: Mapping[str, Delta], kind: str) -> list[PRRef]:
    """Every PR of one `Delta` field, across the repositories."""
    return [PRRef(repo, n) for repo, d in moved.items() for n in getattr(d, kind)]


def _delta_lines(moved: Mapping[str, Delta]) -> list[str]:
    """One digest line for each kind of move `moved` holds, the landed PRs aside."""
    # A rebase by Renovate moves updatedAt too, so the `touched` line says the PR changed during
    # the run, never that the session is what changed it.
    kinds = {
        "closed": "closed without merging (superseded or dropped)",
        "unread": "left the open set, state unreadable",
        "remaining": "still open",
        "touched": (
            "left open but updated during the run (a triage comment, a refresh request, or a "
            "Renovate rebase)"
        ),
        "opened": "opened during the run",
    }
    return [
        f"{says}: {_names(refs)}"
        for kind, says in kinds.items()
        if (refs := _of(moved, kind))
    ]


def render_digest(
    outcome: Outcome,
    moved: Mapping[str, Delta | None],
    host: str,
    log_path: str,
    unlanded: Iterable[str] = (),
    landed: Iterable[PRRef] = (),
    retried: Iterable[tuple[PRRef, Iterable[str]]] = (),
    unsynced: Iterable[str] = (),
) -> list[str]:
    """The Discord digest as messages to post in order: what was measured, then the summary.

    The first line answers "did anything move", because that is the question a reader of a
    daily automation post is actually asking. `moved` holds each repository's delta, or None for
    one whose open PRs could not be read; the digest then names what the run `landed` there.
    `retried` pairs each PR that landed on a retry with the causes it was retried for; a failed
    retry is in `unlanded`. `unsynced` holds the verdict of each dotfiles landing that the primary
    checkout did not follow.

    The list is empty for a clean run with nothing to report: every repository was read, no PR
    left the open set, no nomination failed, and the session was denied nothing and named no
    harness problem (operator ruling, 2027-01-01).
    """
    landed, unsynced, unlanded = list(landed), list(unsynced), list(unlanded)
    known = {repo: d for repo, d in moved.items() if d is not None}
    unknown = [repo for repo, d in moved.items() if d is None]
    resolved = _of(known, "resolved")
    left = resolved + _of(known, "closed") + _of(known, "unread")
    failures = unknown + unlanded + unsynced + list(outcome.denials)
    failures += harness_problems(outcome.summary)
    if outcome.ok and not (left or landed or failures):
        return []
    if not outcome.ok:
        head = f"🚨 renovate-agent FAILED on {host} — {outcome.error}"
    elif resolved:
        head = f"✅ renovate-agent resolved {_names(resolved)} on {host}"
    elif unknown:
        head = f"⚠️ renovate-agent ran on {host}, and what moved in {', '.join(unknown)} is unknown"
    elif _of(known, "closed") or _of(known, "unread"):
        # Nothing merged, so nothing landed.
        head = f"⚠️ renovate-agent ran on {host} and merged no Renovate PR"
    else:
        head = f"⚠️ renovate-agent ran on {host} and no Renovate PR changed state"

    lines = [head, *_delta_lines(known)]
    for repo in unknown:
        there = [ref for ref in landed if ref.repo == repo]
        lines.append(
            f"{repo}: {CENSUS_UNREAD}; the run landed {_names(there) or 'nothing'} there"
        )
    lines += [
        f"landed on a retry after {' and '.join(causes)}: {pr}"
        for pr, causes in retried
    ]
    lines += [f"landed, needs a step: {verdict}" for verdict in unsynced]
    if unlanded:
        lines.append("nominated, not landed: " + "; ".join(unlanded))
    if outcome.denials:
        # A denial is the failure the design rests on not happening: refused writes read green while
        # doing nothing.
        lines.append("permission denials: " + ", ".join(sorted(set(outcome.denials))))
    tail = f"\n{outcome.turns} turns, ${outcome.cost_usd:.2f} — transcript: {log_path}"
    measured = clamp_discord("\n".join(lines), _MESSAGE_CHARS - len(tail)) + tail
    return [measured, *_summary_messages(outcome.summary)]
