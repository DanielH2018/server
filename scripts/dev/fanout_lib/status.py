"""Read every batch on one host in one call, and stop one."""

import json
import re
import subprocess


from collections.abc import Callable, Iterable, Mapping, Sequence
import dataclasses
from dataclasses import dataclass
from functools import partial


from lib.exit_codes import (
    FANOUT_PLACE_BATCH_FAILED,
    FANOUT_PLACE_FAILED,
    FANOUT_PLACE_OK,
    FANOUT_PLACE_UNREAD,
)
from deploy_tools.land_lib.detach import batch_log_path, trusted_dir_test
from dev.fanout_lib.account import OWN, Account
from dev.fanout_lib.batch_state import BatchState, tier
from dev.fanout_lib.branch_pr import PR_URL, BranchPrs, own_pr
from dev.fanout_lib.brief import LANDS, lands
from dev.fanout_lib.pr_hold import Hold, Reason
from dev.fanout_lib.land_result import reland_command
from dev.fanout_lib.lander_read import rulings, rulings_command
from dev.fanout_lib.manifest import Batch, Manifest
from dev.fanout_lib.transport import Tools
from dev.fanout_lib.target import SERVER
from dev.fanout_lib.unit_state import (
    THROTTLED,
    throttled_note,
    unit_props_command,
)

STATUS_TIMEOUT_S = 30.0
# ssh's own exit code when it could not connect or authenticate.
SSH_FAILED = 255
# The brief's *Finishing* section names both prefixes.
BLOCKER = re.compile(r"(?im)^(?:needs input|failed):")
# A batch that lands its own PR owes a VERDICT line: a PR URL alone never says it merged and deployed.
VERDICT = re.compile(r"(?m)^VERDICT:")
RESULT_TYPE = "result"


PARKED_LINE = re.compile(r"(?im)^parked:")
NEXT_STEP = {
    Reason.LANDER_SURFACE: "{land}",
    Reason.OPERATOR_STEP: "pass its operator step to the operator",
    Reason.FINDINGS_REMAIN: "read the findings in its review comment",
    Reason.NEEDS_INPUT: "read the batch's final message",
    Reason.HEAD_MOVED: "read the commits pushed since the review, then {land}",
    Reason.CI_GATE: "read its PR's checks, then {land} once they pass",
    Reason.REVIEW_INCOMPLETE: "review its diff, then {land}",
}
# The same, for a PR ruled eligible, and for one with no ruling or a hold with no reason code.
ELIGIBLE_STEP = "{land}"
UNRULED_STEP = "read its body and its review comment for an operator step, then {land}"
# The next step for a state that no ruling and no final line explains, ending its status line.
STUCK_STEP = {
    BatchState.NO_PR: (
        "nothing sends the agent back to work: finish the batch by hand, or run "
        "`place abandon`, which discards its commits"
    ),
    BatchState.NO_REPORT: (
        "check GitHub for its work before you place its issues again; a PR it left open "
        "may be unreviewed, so read the diff before `land.sh`"
    ),
    BatchState.NO_VERDICT: "land its PR with `land.sh`, as `claude` for a `claude` batch",
    BatchState.FAILED: (
        "read .fanout/stderr.log in its worktree, then finish the batch by hand or run "
        "`place abandon`; a PR from a unit killed before its review ended is unreviewed, "
        "and `place resume` runs nothing for it until you have read the diff and run "
        "`land.sh`"
    ),
}


@dataclass(frozen=True)
class BatchStatus:
    """One batch's verdict, read from its unit's properties and its result JSON.

    Attributes:
        batch: the batch id.
        state: the batch's `BatchState`.
            `done` means the final text carries a PR URL, and for a batch `brief.lands` names a
            verdict with it.
        pr_url: the PR the final text names, or empty.
        final_text: the session's own `result` string, or empty.
        exit_code: the unit's ExecMainStatus, or None when it could not be read.
        stderr_tail: the last of the unit's stderr log.
        is_error: the session's own `is_error` flag — true means the agent failed even
            though the unit may have exited 0.
        permission_denials: how many tool calls the session was denied.
        terminal_reason: why the session ended, when it says.
        unit_result: systemd's `Result` for the unit, such as `oom-kill` when the batch hit
            its MemoryMax or `timeout` when RuntimeMaxSec= expired.
        note: a few words printed after the state, or empty.
        merged: whether GitHub holds `pr_url` as merged.
        ended_at: the epoch second its report was last written, or None when unread.
        pr_unconfirmed: GitHub could not be asked for the branch's PR, so `pr_url` is the
            first url the final text names and `merged` is unknown.
        throttled: a `running` unit holds more than its MemoryHigh while every task in it
            stalled on memory, as `unit_state.throttled_note` judges it.
            It stays stalled until someone raises its MemoryHigh or stops it.
    """

    batch: str
    state: BatchState
    pr_url: str
    final_text: str
    exit_code: int | None
    stderr_tail: str
    is_error: bool = False
    permission_denials: int = 0
    terminal_reason: str = ""
    unit_result: str = ""
    note: str = ""
    merged: bool = False
    ended_at: float | None = None
    pr_unconfirmed: bool = False
    throttled: bool = False


def _one(b: Batch) -> str:
    logs = batch_log_path(b.worktree, b.user)
    return (
        f"{unit_props_command(b)}; "
        f"echo '--- stderr'; tail -c 2000 {b.worktree}/.fanout/stderr.log 2>/dev/null; "
        f"echo; echo '--- report'; cat {b.worktree}/.fanout/report.json 2>/dev/null; "
        f"echo; echo '--- ended'; stat -c %Y {b.worktree}/.fanout/report.json 2>/dev/null; "
        # A batch can land correctly and not echo the verdict into its final message, so read the
        # landing's own record.
        f"echo; echo '--- verdict'; {trusted_dir_test(logs)} && "
        f"grep -h '^VERDICT:' {logs}/land*.log 2>/dev/null | tail -n 1"
    )


def status_command(batches: Sequence[Batch]) -> str:
    return "; ".join(_one(b) for b in batches)


def stop_command(unit: str) -> str:
    return f"systemctl --user stop {unit}"


_SECTION_NAMES = ("stderr", "report", "ended", "verdict")


def _section(block: str, name: str) -> str:
    # Bound the section only at a known marker, never at any line starting "--- ": the section's own
    # content can start that way.
    marker = f"--- {name}\n"
    if marker not in block:
        return ""
    rest = block.split(marker, 1)[1]
    ends = [
        idx
        for other in _SECTION_NAMES
        if other != name
        for idx in [rest.find(f"\n--- {other}\n")]
        if idx != -1
    ]
    return rest[: min(ends)] if ends else rest


def _result(report: str) -> dict:
    """Return the last `{"type": "result"}` object on the report stream, or {}.

    The fields read here are the ones renovate_agent's `agent_logic._outcome` reads from the
    same `claude -p --output-format json` stream: `result`, `is_error`, `terminal_reason`
    and `permission_denials`.
    """
    for line in reversed(report.strip().splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            data = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("type") == RESULT_TYPE:
            return data
    return {}


def final_state(report: str) -> BatchState | None:
    """`PARKED`, `NEEDS_INPUT` or None for the final text of a `report.json` stream.

    The two states a batch's own final line names, whatever its unit or its PR says.
    """
    final = str(_result(report).get("result") or "")
    if PARKED_LINE.search(final):
        return BatchState.PARKED
    return BatchState.NEEDS_INPUT if BLOCKER.search(final) else None


def parse_status(batches: Sequence[Batch], stdout: str) -> list[BatchStatus]:
    known = {b.batch for b in batches}
    blocks: dict[str, str] = {}
    order: list[str] = []
    # Split only at a genuine block header; content starting with "=== " whose name is not one of
    # ours folds back into the open block.
    for chunk in re.split(r"(?m)^=== ", stdout)[1:]:
        name, _, body = chunk.partition("\n")
        name = name.strip()
        if name in known:
            blocks[name] = body
            order.append(name)
        elif order:
            blocks[order[-1]] += "=== " + chunk
    out = []
    for b in batches:
        body = blocks.get(b.batch, "")
        # Anchor the boundary at the start of a line, like `_section`: a property value carrying
        # "--- " mid-line would truncate the props block.
        props = dict(
            ln.split("=", 1)
            for ln in re.split(r"(?m)^--- ", body, maxsplit=1)[0].splitlines()
            if "=" in ln
        )
        stderr_tail = _section(body, "stderr").strip()
        result = _result(_section(body, "report"))
        final = str(result.get("result") or "")
        # A failed session still exits 0 through systemd, so `Result=success` alone cannot mean
        # done.
        is_error = bool(result.get("is_error"))
        code_text = props.get("ExecMainStatus", "")
        code = int(code_text) if code_text.isascii() and code_text.isdigit() else None
        ended = _section(body, "ended").strip()
        m = PR_URL.search(final)
        # Either the agent echoed the verdict or the land log holds it; the log keeps a
        # tersely-reporting batch out of `no-verdict`.
        landed = bool(
            VERDICT.search(final) or VERDICT.search(_section(body, "verdict"))
        )
        note = ""
        if props.get("ActiveState") in ("active", "activating"):
            state = BatchState.RUNNING
            note = throttled_note(b, props)
        elif props.get("Result") == "success" and final and not is_error:
            # A non-empty final text is not a finish: a turn ending on "Next I will open the PR"
            # exits as cleanly as one that opened it.
            named = final_state(_section(body, "report"))
            if named:
                # Tested first, so a blocker line wins whatever URL follows it: the review hold ends
                # on the full PR URL, which reads as `done` for a batch that does not land. `m`
                # still fills the PR url below.
                state = named
            elif m and lands(b.repo, b.account) and not landed:
                # Any other batch stops at the PR, so its PR URL is the finish; here a PR URL only
                # means `gh pr create` returned.
                state = BatchState.NO_VERDICT
            elif m:
                state = BatchState.DONE
            else:
                state = BatchState.NO_PR
        elif (
            props
            and props.get("Result") == "success"
            and not is_error
            and not final
            and code in (0, None)
        ):
            # The unit ended cleanly and left no report: an agent that removes its worktree on exit
            # takes .fanout/report.json with it. The caller reconciles it against a merged PR. A
            # mangled read parses to empty `props`, and a `RuntimeMaxSec=` stop records `timeout`,
            # so neither lands here.
            state = BatchState.NO_REPORT
        else:
            # The unit exited non-zero, or the session reported is_error.
            state = BatchState.FAILED
        out.append(
            BatchStatus(
                b.batch,
                state,
                m.group(0) if m else "",
                final,
                code,
                stderr_tail,
                is_error=is_error,
                permission_denials=len(result.get("permission_denials") or []),
                terminal_reason=str(result.get("terminal_reason") or ""),
                unit_result=props.get("Result", ""),
                ended_at=float(ended) if ended.isascii() and ended.isdigit() else None,
                note=note,
                throttled=bool(note),
            )
        )
    return out


def with_own_pr(
    s: BatchStatus,
    branch: str,
    branch_prs: Callable[[str, str], BranchPrs | None],
    repo: str,
    earlier_prs: Callable[[], list[str]] = list,
) -> BatchStatus:
    """`s` with the PR GitHub holds for `branch`, in place of the first URL its text names.

    `merged` is set from the same answer, when that PR has merged.

    `parse_status` reads `pr_url` as the first PR URL in the final text, so a body that links
    another PR before its own reads as that PR. A `done` or `no-verdict` batch whose
    text names a PR the branch does not have becomes `needs-input` naming both, never `done`;
    a `needs-input` or `failed` one loses the foreign url. Such a batch whose text names only
    PRs from `earlier_prs`, which merged before this launch, opened nothing and becomes `no-pr`.
    A batch GitHub could not be asked about keeps its state and its url, marked
    `pr_unconfirmed`: a failed read says nothing about the batch.
    Only a batch with a url asks the forge, and a `landed` one holds the forge's own
    merged url already.
    """
    if not s.pr_url or s.state == BatchState.LANDED:
        return s
    held = branch_prs(branch, repo)
    prs = None if held is None else held.urls
    earlier = earlier_prs() if prs else []
    found = own_pr(
        s.final_text, branch, prs and [u for u in prs if u not in earlier], earlier
    )
    if found.url:
        merged = held is not None and found.url in held.merged
        return dataclasses.replace(s, pr_url=found.url, merged=merged)
    if found.unanswered:
        return dataclasses.replace(s, pr_unconfirmed=True)
    if s.state in (BatchState.DONE, BatchState.NO_VERDICT):
        if not found.problem:
            return dataclasses.replace(s, state=BatchState.NO_PR, pr_url="")
        text = f"needs input: {found.problem}. {s.final_text}"
        return dataclasses.replace(
            s, state=BatchState.NEEDS_INPUT, pr_url="", final_text=text
        )
    return dataclasses.replace(s, pr_url="")


def reconciled(
    s: BatchStatus,
    branch: str,
    merged_pr: Callable[[str, str], str],
    repo: str,
    earlier_prs: Callable[[], list[str]] = list,
) -> BatchStatus:
    """`s`, read as `landed` with its merged PR's url when it is a `no-report` GitHub merged.

    Only the forge tells a batch that finished and removed its own worktree from one that died
    before writing a report: both leave a unit that exited 0 and no report. Every other state
    costs no network call. A PR from `earlier_prs`, which merged before this launch, belongs to an
    earlier launch of the same branch name and leaves the batch `no-report`.
    """
    if s.state != BatchState.NO_REPORT:
        return s
    url = merged_pr(branch, repo)
    if not url or url in earlier_prs():
        return s
    return dataclasses.replace(s, state=BatchState.LANDED, pr_url=url)


def status_line(
    s: BatchStatus,
    host: str,
    branch: str,
    one_line: Callable[[str], str],
) -> tuple[str, int]:
    """Render one batch's status line, and the exit tier it contributes.

    A batch `brief.lands` names reads `no-verdict` rather than `done` when nothing — not its
    final text, not its `land<n>.log` — carries a `VERDICT:` line: the PR was opened and the
    landing it owes did not finish. Any other batch stops at `gh pr create`, so a PR url alone is
    `done` there.

    Args:
        s: the parsed status, a `no-report` one already through `reconciled`.
        host: where the batch ran (`Batch.login`), for the line's prefix.
        branch: the batch's branch, which a `no-report` line names.
        one_line: collapse the agent's final text to one line.

    Returns:
        The line to print, and the exit tier: 0 for running/done/landed, 1 for an
        unreconciled `no-report`, for a clean finish with no PR (`needs-input`, `no-pr`), for
        a PR with no `VERDICT:` line (`no-verdict`), for a parked landing (`parked`) and for
        a `running` batch that is `throttled`, 5 for a genuine failure.
    """
    state = s.state
    line = f"{s.batch} on {host}: {state}"
    if s.note:
        line += f" ({s.note})"
    if s.pr_url:
        line += f" {s.pr_url}"
    if s.permission_denials:
        line += f" permission_denials={s.permission_denials}"
    if state in (
        BatchState.DONE,
        BatchState.PARKED,
        BatchState.NEEDS_INPUT,
        BatchState.NO_PR,
        BatchState.NO_VERDICT,
    ):
        line += f" {one_line(s.final_text)}"
    if state in (BatchState.FAILED, BatchState.NO_REPORT):
        exit_text = "unknown" if s.exit_code is None else str(s.exit_code)
        line += f" (exit {exit_text})"
        # The page carries only the state and polkit admits a fixed set of names, so an OOM kill or
        # runtime-cap stop is named here.
        if s.unit_result and s.unit_result != "success":
            line += f" result={s.unit_result}"
        if s.terminal_reason:
            line += f" {s.terminal_reason}"
        line += f" {s.stderr_tail[-300:]}"
    if state == BatchState.NO_REPORT:
        line += f" no merged PR for {branch}"
    elif state == BatchState.NO_VERDICT:
        line += " — land.sh printed no VERDICT"
    if state in STUCK_STEP:
        line += f"; next: {STUCK_STEP[state]}"
    if s.throttled:
        # The unit still holds its reservation, so it stays `running`; it needs a hand all the same.
        return line, FANOUT_PLACE_FAILED
    return line, tier(state)


# Worst first: numeric `max` would rank an unread host (75) above a failed batch (5).
_TIER_RANK = (
    FANOUT_PLACE_BATCH_FAILED,
    FANOUT_PLACE_FAILED,
    FANOUT_PLACE_UNREAD,
    FANOUT_PLACE_OK,
)


def exit_tier(tiers: Iterable[int]) -> int:
    """The worst of `tiers` by `_TIER_RANK`, or 0 when there are none."""
    present = set(tiers)
    return next((t for t in _TIER_RANK if t in present), FANOUT_PLACE_OK)


def host_statuses(
    batches: Sequence[Batch], tools: Tools
) -> list[tuple[Batch, BatchStatus | None]]:
    """Each batch with its parsed status, one read per login; None where it was not read.

    A login is not read when the call times out or ssh cannot connect. Any other non-zero exit
    is a read: the status command exits 1 on a host that has no landing logs.
    """
    out: list[tuple[Batch, BatchStatus | None]] = []
    for login in sorted({b.login for b in batches}):
        mine = [b for b in batches if b.login == login]
        try:
            proc = tools.run(login, status_command(mine), STATUS_TIMEOUT_S, None)
        except subprocess.TimeoutExpired:
            proc = None
        if proc is None or proc.returncode == SSH_FAILED:
            out.extend((b, None) for b in mine)
            continue
        out.extend(zip(mine, parse_status(mine, proc.stdout), strict=True))
    return out


def _pr_number(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def landing_step(step: str, pr: str, account: Account) -> str:
    """`step` with how the coordinator lands PR number `pr` of a batch that ran as `account`."""
    how = "land it with land.sh"
    if account.prefix != OWN.prefix:
        how = f"land it as {account.user}: `{reland_command(pr, account)}`"
    return step.format(land=how)


# DECIDED: `status` reads the ruling the timer recorded and never evaluates
# `autoland.problems`, which costs one more GitHub call on every `status` and `cc-wait` poll.
def with_ruling(
    s: BatchStatus, ruling: Hold | None, account: Account = OWN
) -> BatchStatus:
    """A batch that stopped at its PR, read as whose the PR is.

    Args:
        s: the status of a `done` batch whose PR no landing of its own took.
        ruling: the hold the timer's newest pass found, false for an eligible PR, or None when
            it did not name the PR.
        account: the user the batch ran as.

    Returns:
        `landed` when GitHub holds the PR as merged, else `needs-input` naming the next step:
        nothing lands such a PR by itself.

    The ruling is as old as the timer's newest pass, ten minutes at most.
    """
    if s.merged:
        return dataclasses.replace(s, state=BatchState.LANDED)
    step = UNRULED_STEP
    if ruling is not None and not ruling:
        step = ELIGIBLE_STEP
    elif ruling is not None and ruling.reason is not None:
        step = NEXT_STEP[ruling.reason]
    # The next step comes first: a surface ruling lists every file, and the line is cut.
    state = (
        "may be merged, GitHub did not answer" if s.pr_unconfirmed else "is not landed"
    )
    number = _pr_number(s.pr_url)
    step = landing_step(step, number, account)
    text = f"needs input: #{number} {state}; {step}."
    if ruling:
        text += f" Its ruling: {ruling}"
    return dataclasses.replace(
        s, state=BatchState.NEEDS_INPUT, final_text=f"{text}\n{s.pr_url}"
    )


def _stopped_at_pr(b: Batch, s: BatchStatus) -> bool:
    """Whether `s` is a batch of this repo whose PR its coordinator lands.

    A batch `brief.lands` does not name, `done`, with no verdict of its own: a batch that
    landed its own draft ends on its `VERDICT:` line or parks.
    """
    return (
        b.repo == SERVER
        and not lands(b.repo, b.account)
        and s.state == BatchState.DONE
        and bool(s.pr_url)
        and not VERDICT.search(s.final_text)
    )


def with_rulings(
    pairs: Sequence[tuple[Batch, BatchStatus | None]],
    tools: Tools,
    asked_forge: bool = False,
    ruled: Mapping[str, Hold] | None = None,
) -> list[tuple[Batch, BatchStatus | None]]:
    """`pairs` with each batch that stopped at its PR read through `with_ruling`.

    One read on the landing host covers every such batch. A read that fails or times out rules
    on no PR.

    Args:
        pairs: each batch with its status, None where its host was not read.
        tools: the process boundary.
        asked_forge: whether the caller asked GitHub which of the PRs merged. Without that
            answer a batch with no ruling stays `done`, because its PR may have been landed.
        ruled: the rulings as `lander_read.rulings` returns them, or None to read the journal.
    """
    if not any(s is not None and _stopped_at_pr(b, s) for b, s in pairs):
        return list(pairs)
    if ruled is None:
        try:
            reply = tools.run(LANDS, rulings_command(), STATUS_TIMEOUT_S, None)
            ruled = rulings(reply.stdout)
        except subprocess.TimeoutExpired:
            ruled = {}
    out = []
    for b, s in pairs:
        if s is not None and _stopped_at_pr(b, s):
            ruling = ruled.get(_pr_number(s.pr_url))
            if asked_forge or ruling is not None:
                s = with_ruling(s, ruling, b.account)
        out.append((b, s))
    return out


def held_batches(
    batches: Sequence[Batch], tools: Tools, ruled: Mapping[str, Hold] | None = None
) -> dict[tuple[str, str], tuple[str, str]]:
    """`(host, batch id)` -> (state, reason) of each batch that stands still until someone acts.

    That is a `parked` batch and a batch that stopped at its PR, when the timer's newest pass
    ruled on that PR, each with its final text as the reason. A `running` batch stalled over
    its MemoryHigh is held as `throttled`, with `unit_state.throttled_note` as the reason. It
    asks the hosts and never the forge, so `place runs` can call it over every run. A pass
    rules on open PRs only, so a batch whose PR was landed and whose tree still stands is not
    held. A pass hands over its own rulings as `ruled`: the journal read inside a pass sees a
    unit that still runs, and takes an earlier pass's line about a PR landed since.
    """
    own = host_statuses(batches, tools)
    held = {}
    for (b, before), (_, s) in zip(
        own, with_rulings(own, tools, ruled=ruled), strict=True
    ):
        if s is None or before is None:
            continue
        if s.throttled:
            held[(b.host, b.batch)] = (THROTTLED, s.note)
        elif s.state == BatchState.PARKED or (
            s.state == BatchState.NEEDS_INPUT and before.state == BatchState.DONE
        ):
            held[(b.host, b.batch)] = (s.state, s.final_text)
    return held


def collect(
    run: Manifest,
    tools: Tools,
    one_line: Callable[[str], str],
) -> tuple[list[dict], int]:
    """One row per batch in `run`, and the worst exit tier among them; `status`'s whole read.

    The tier is `exit_tier` over every batch's: 75 for a host that was not read, unless a
    batch elsewhere reports 1 or 5.

    Each row carries `batch`, `host`, `branch`, `state`, `pr_url`, `line`, the text line
    `status` prints, `pr_unconfirmed`, true when GitHub could not be asked for the
    batch's PR, and `throttled`, true for a `running` batch stalled over its MemoryHigh.
    `status --json` prints the rows themselves, so `fanout.py probe` reads those fields
    instead of a regex over the line. Two states come from here rather
    than from a host: `cleaned` for a batch `clean` removed, and `unread` for a host
    that was not read, which still counts as running.

    A cleaned batch is reported from the manifest and never read remotely. `clean` resets the
    failed unit and takes .fanout/report.json with the worktree, so `status_command` finds no
    active state, no result and no report, and `parse_status` reads exactly that as `failed`,
    which would exit 5 for a batch that landed its PR and was tidied up.
    """
    rows, tiers = [], []

    def row(
        b: Batch, state: BatchState, line: str, st: BatchStatus | None = None
    ) -> dict:
        return {
            "batch": b.batch,
            "host": b.host,
            "branch": b.branch,
            "state": state,
            "pr_url": st.pr_url if st else "",
            "line": line,
            "pr_unconfirmed": bool(st and st.pr_unconfirmed),
            "throttled": bool(st and st.throttled),
        }

    for b in run.batches:
        if b.removed_at:
            line = f"{b.batch} on {b.login}: cleaned ({b.removed_at})"
            rows.append(row(b, BatchState.CLEANED, line))
    live = [b for b in run.batches if not b.removed_at]
    read: list[tuple[Batch, BatchStatus | None]] = []
    for b, st in host_statuses(live, tools):
        if st is not None:
            earlier = partial(tools.earlier_prs, b.branch, b.repo, b.launched_at)
            st = reconciled(st, b.branch, tools.merged_pr, b.repo, earlier)
            st = with_own_pr(st, b.branch, tools.branch_prs, b.repo, earlier)
        read.append((b, st))
    # After `with_own_pr`, so the ruling is read for the batch's own PR.
    for b, st in with_rulings(read, tools, asked_forge=True):
        if st is None:
            line = f"{b.batch} on {b.login}: host not read"
            rows.append(row(b, BatchState.UNREAD, line))
            tiers.append(FANOUT_PLACE_UNREAD)
            continue
        line, tier = status_line(st, b.login, b.branch, one_line)
        tiers.append(tier)
        rows.append(row(b, st.state, line, st))
    return rows, exit_tier(tiers)
