"""What one batch records: its phases, the findings, and the PR comment built from them.

Split from `review.py`, which runs the phases. `review.py` re-exports every name here.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from pathlib import Path as _Path


from dev.fanout_lib.brief import ISSUES_HEADING
from dev.fanout_lib.sizing import DEFAULT, REVIEWER, Rung
from dev.fanout_lib.batch_state import BatchState
from dev.fanout_lib.record_store import saved_records
from dev.fanout_lib.status import BLOCKER

# DECIDED: a design finding keeps the medium floor, and the reviewer's prompt says when to grade one medium (ADR-0051)
ACTIONABLE_SEVERITIES = frozenset({"critical", "high", "medium"})
# DECIDED: 0.5, not 0.6 (#3675). Judged against 86 batches' records, 5 of the 6 medium findings
# at 0.5-0.55 were material defects the fix round never saw; at 0.45 it was 3 of 7.
CONFIDENCE_FLOOR = 0.5
HOLD_CONFIDENCE = 0.8
# A record's `blocker` keeps this much of the line, enough to read why the batch stopped.
BLOCKER_CHARS = 500
# The name `batch_run.BatchRun.save` gives a record, `<batch>-<saved>.json`, as its readers parse it.
SAVED_FORMAT = "%Y%m%dT%H%M%SZ"
RECORD_NAME = re.compile(r"^(?P<batch>\d+)\S*-(?P<saved>\d{8}T\d{6}Z)\.json$")
# A `scaffold` finding is mostly a duplicate of a stronger test, so only `vacuous` bypasses the
# severity floor.
ACTED_ON_TEST_SUBKINDS = frozenset({"vacuous"})


@dataclass
class Phase:
    """One `claude -p` call: its name and the JSON report it printed."""

    name: str
    report: dict

    @property
    def text(self) -> str:
        return str(self.report.get("result") or "")

    @property
    def cost(self) -> float:
        return float(self.report.get("total_cost_usd") or 0)

    @property
    def model(self) -> str:
        """The full ID of the model that cost the most in this call, "" when none is reported.

        `--model` takes an alias, and the `claude` build decides which version it means.
        """
        spend = {
            name: float(used.get("costUSD") or 0)
            for name, used in (self.report.get("modelUsage") or {}).items()
        }
        return max(spend, key=lambda name: spend[name], default="")

    @property
    def failed(self) -> bool:
        return bool(self.report.get("is_error"))


@dataclass
class Record:
    """What the local record under `STATE_DIR` and the PR comment are written from."""

    batch: str
    pr: str = ""
    review_effort: str = REVIEWER.effort
    implementer: Rung = DEFAULT
    costs: dict[str, float] = field(default_factory=dict)
    # Per phase: `Phase.model`, which `implementer` holds only as an alias.
    models: dict[str, str] = field(default_factory=dict)
    review_error: str = ""
    findings: list[dict] = field(default_factory=list)
    actionable: list[dict] = field(default_factory=list)
    remaining: list[dict] = field(default_factory=list)
    unverified: list[dict] = field(default_factory=list)
    fix_rounds: int = 0
    base_tests: int = 0
    base_passing: list[str] = field(default_factory=list)
    base_error: str = ""
    outcome: str = ""
    blocker: str = ""
    # `fanout_lib.autoland` lands a PR unattended only while GitHub still shows this head, so a push
    # after the review stops at the PR.
    head: str = ""
    # The VERDICT line of the landing the pipeline ran, "" when it ran none.
    verdict: str = ""
    land_hold: str = ""
    # The PR body's lines whose closing keyword `land.sh` refuses, as the pipeline first read them.
    stray_refs: list[str] = field(default_factory=list)
    # The ruling a reviewer asked the operator for (`operator_hold.hold`), "" when none.
    operator_ask: str = ""
    # The `needs input:` or `failed:` line the implementer ended on beside its PR. Never in the PR
    # comment, because it may describe a security weakness.
    implementer_ask: str = ""
    # The implementer session's total at its last phase, which a resumed unit starts from.
    session_cost: float = 0.0
    # The pipeline landed nothing, so the PR stays a draft with no CI until a person's `land.sh`
    # marks it ready.
    person_lands: bool = False
    ci_gate: str = ""
    ci_resumed: bool = False
    ci_rerun: bool = False
    ci_rerun_jobs: list[str] = field(default_factory=list)
    # Per phase: wall-clock seconds, and the tool calls the classifier denied.
    durations: dict[str, float] = field(default_factory=dict)
    permission_denials: dict[str, int] = field(default_factory=dict)
    # The batch's first record carries the rest, so `review_stats` counts this one's cost and no
    # second batch.
    resumed: bool = False

    def settle(self, report: dict, has_pr: bool) -> None:
        """Set `outcome` and `blocker` from the report the batch's last phase printed."""
        self.outcome = outcome(report, has_pr)
        self.blocker = blocker(report)


def outcome(report: dict, has_pr: bool) -> str:
    """The `Record.outcome` for a batch whose last phase printed `report`."""
    if report.get("is_error"):
        return "failed"
    blocker = BLOCKER.search(str(report.get("result") or ""))
    if blocker:
        return (
            "needs-input" if blocker.group(0).lower().startswith("needs") else "failed"
        )
    return "pr" if has_pr else BatchState.NO_PR


def blocker(report: dict) -> str:
    """The `needs input:` or `failed:` line in `report`'s result, capped at `BLOCKER_CHARS`."""
    text = str(report.get("result") or "")
    found = BLOCKER.search(text)
    if not found:
        return ""
    return text[found.start() :].split("\n", 1)[0].strip()[:BLOCKER_CHARS]


def is_held(finding: dict) -> bool:
    """Whether a finding stays off the public PR and tracker for disclosure reasons."""
    return finding.get("category") == "security"


def actionable(findings: Sequence[dict]) -> list[dict]:
    """The findings the fix round acts on, all at or above the confidence floor.

    A finding of medium severity or worse, or a vacuous `test` finding at any severity.
    """
    return [
        f
        for f in findings
        if float(f.get("confidence") or 0) >= CONFIDENCE_FLOOR
        and (
            f.get("severity") in ACTIONABLE_SEVERITIES
            or (
                f.get("category") == "test"
                and f.get("subkind") in ACTED_ON_TEST_SUBKINDS
            )
        )
    ]


def survivors(remaining: Sequence[dict]) -> list[dict]:
    """The findings left after a delta review that earn a second fix round.

    Medium severity or worse, which excludes a vacuous `test` finding that `actionable` takes
    at any severity. 12 of the 13 batches that ended `needs-input` over 2026-10-25 to
    2026-11-08 with findings left held a real defect, so the confidence floor stays.
    """
    return [f for f in remaining if f.get("severity") in ACTIONABLE_SEVERITIES]


def blocking(findings: Sequence[dict]) -> list[dict]:
    """The leftovers that hold a PR instead of landing it: medium or worse, confidence 0.8+.

    Above the fix round's 0.5 floor on purpose, so only a confident leftover stops a landing.
    Across 68 batches, 10 medium-or-worse findings survived the fix round and all 9
    of their PRs merged, three of them later named broken by a follow-up.
    """
    return [
        f
        for f in findings
        if f.get("severity") in ACTIONABLE_SEVERITIES
        and float(f.get("confidence") or 0) >= HOLD_CONFIDENCE
    ]


def findings_of(phase: Phase, record: Record) -> tuple[list[dict] | None, str]:
    """The reviewer's findings, or None and the reason the review produced none.

    Also keeps the reviewer's `operator_ruling` in `record.operator_ask`. The first ask
    stays: a later review that asks for none does not answer it.
    """
    if phase.failed:
        return (
            None,
            f"the review session failed ({phase.report.get('subtype') or 'error'})",
        )
    out = phase.report.get("structured_output")
    if not isinstance(out, dict) or not isinstance(out.get("findings"), list):
        return None, "the review session returned no structured findings"
    ask = out.get("operator_ruling")
    if isinstance(ask, str) and ask.strip() and not record.operator_ask:
        record.operator_ask = ask.strip()
    return [f for f in out["findings"] if isinstance(f, dict)], ""


def held_for_findings(
    record: Record, state_dir: _Path, after: str = "the fix round"
) -> dict | None:
    """A `needs input:` report holding the open PR on a confident leftover, else None.

    For every batch: a PR its pipeline does not land is landed by the orchestrator from
    `status`'s `done` line, which would land it just the same. A security finding is counted rather
    than named, because this text reaches `status` and the orchestrator's transcript.
    """
    left = blocking(record.remaining)
    if not left:
        return None
    named = [f"{f.get('title')} ({f.get('file')})" for f in left if not is_held(f)]
    held = len(left) - len(named)
    if held:
        named.append(f"{held} security findings in {state_dir}")
    return {
        "type": "result",
        "is_error": False,
        "result": (
            "needs input: the review left a confident medium-or-worse finding after "
            f"{after}, so the PR was not landed: {'; '.join(named)}.\n{record.pr}"
        ),
    }


class Reviewed(NamedTuple):
    """What a saved record says the last review of a batch read, asked and held.

    Attributes:
        head: the head the review read.
        operator_ask: the ruling it asked the operator for.
        held: the reason the batch ended on, when an unfinished review or a confident finding
            held the PR; else "".
        saved: the time in the record's file name.
        session_cost: `Record.session_cost`.
    """

    head: str = ""
    operator_ask: str = ""
    held: str = ""
    saved: str = ""
    session_cost: float = 0.0

    def landed_since(self, landed: str) -> bool:
        """Whether a landing whose log carries the time `landed` ran after the record.

        Both are UTC to the second, and the two are punctuated differently.
        """
        return re.sub(r"\D", "", landed) > re.sub(r"\D", "", self.saved)


def last_review(state_dir: _Path, batch: str) -> Reviewed:
    """The newest record of `batch` under `state_dir` naming a head, as its review left it."""
    for name, record in saved_records(state_dir, batch):
        if record.get("head"):
            held = ""
            if record.get("review_error") or blocking(record.get("remaining") or []):
                # A record from before the pipeline held such a PR names no blocker.
                ended = BLOCKER.sub("", str(record.get("blocker") or "")).strip()
                held = ended or "the last review did not pass the PR."
            return Reviewed(
                str(record["head"]),
                str(record.get("operator_ask") or ""),
                held,
                name.rsplit("-", 1)[-1],
                float(record.get("session_cost") or 0),
            )
    return Reviewed()


def issues_section(brief: str) -> str:
    """The brief's fenced issue text, which is all the reviewer learns about intent."""
    _, sep, rest = brief.partition(ISSUES_HEADING)
    return sep + rest if sep else ""


def comment_body(record: Record) -> str:
    """The PR comment: the public trail of the review, its counts and its costs."""
    lines = ["## Fan-out review", ""]
    if record.ci_gate:
        lines.append(f"CI gate: {record.ci_gate}.")
    if record.land_hold:
        lines.append(f"Not landed by the pipeline: {record.land_hold}.")
    if record.person_lands:
        lines.append(
            "It stays a draft: `land.sh` marks it ready and runs its CI at its turn."
        )
    if record.base_tests:
        lines.append(
            f"{len(record.base_passing)} of the PR's {record.base_tests} new tests pass with "
            "its code changes taken out."
        )
    if record.base_tests or record.ci_gate:
        lines.append("")
    held = sum(1 for f in record.findings if is_held(f))
    lines.append(
        f"{len(record.findings)} findings, {len(record.actionable)} actionable "
        f"(severity medium or worse, or a vacuous test, at confidence "
        f"{CONFIDENCE_FLOOR} or more), "
        f"{len(record.remaining)} left after the fix round."
    )
    if record.fix_rounds > 1:
        lines.append(
            "A second fix round ran because the first delta review left a finding of "
            "medium severity or worse."
        )
    if record.unverified:
        lines.append(
            f"{len(record.unverified)} more carried unverified: the delta review reported "
            "them without quoting a line the fix head still has, so they do not hold the PR."
        )
    if held:
        lines.append(
            f"{held} security findings are held off this public page and kept in the "
            "orchestrator's local record."
        )
    shown = [f for f in record.actionable if not is_held(f)]
    below = len(record.findings) - len(record.actionable)
    if below:
        lines.append(
            f"{below} findings below the actionable bar are listed only in the local record."
        )
    if shown:
        lines += [
            "",
            "| Severity | Confidence | Where | Finding |",
            "|---|---|---|---|",
        ]
        for f in shown:
            where = f"`{f.get('file', '')}:{f.get('line', '')}`".replace("|", "\\|")
            title = str(f.get("title", "")).replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {f.get('severity')} | {f.get('confidence')} | {where} | {title} |"
            )
    costs = ", ".join(f"{k} ${v:.2f}" for k, v in record.costs.items())
    lines += ["", f"Cost by phase: {costs}."]
    return "\n".join(lines) + "\n"
