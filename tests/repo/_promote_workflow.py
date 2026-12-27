"""What the promote workflow's rows read: its jobs, guards and scopes, and the judges over them.

`_promote_workflow_rows.py` and the other promote row modules hold the rows. ADR-0020 records
the decision behind each property.
"""

import copy

from _row_table import Subject, tracked
from _workflow_rows import (
    PROMOTE,
    Workflow,
    checkouts,
    condition,
    jobs,
    step_index,
    steps,
    triggers,
)

COSIGN_RELEASE = "sigstore/cosign/releases/download/$COSIGN_VERSION/"
PINNED_TOOL = "$/.github/actions/pinned-tool"

RESET_JOBS = ("reset-check", "reset-move")
# The job that fails a run started by an account off the starter list.
REFUSE_JOB = "refuse-starter"
NEEDS = {
    "reset-move": "reset-check",
    "images": "contexts",
    "render": ["contexts", "images"],
    "publish": ["contexts", "render"],
    "promote": "publish",
    "tag": "promote",
    "verify": ["promote", "tag"],
    "verdict-status": ["promote", "tag", "verify"],
    "settle": ["promote", "tag", "verify"],
    "post": ["promote", "tag", "verify", "settle"],
    "reconcile": "promote",
}

# Every job runs only for a successful push run of CI on master in this repository.
TRIGGER_GUARDS = (
    "github.event.workflow_run.conclusion == 'success'",
    "github.event.workflow_run.event == 'push'",
    "github.event.workflow_run.head_branch == 'master'",
    "github.event.workflow_run.head_repository.full_name == github.repository",
)
# DanielClaudeBot holds write access, so without this it could dispatch reset_to_last_good.
STARTER_GUARD = (
    "(github.event_name != 'workflow_dispatch' && github.run_attempt == '1' || "
    'contains(fromJSON(\'["DanielH2018", "github-actions[bot]"]\'), github.triggering_actor))'
)
# A dispatch reaches every job, so every job also requires master's copy of the file.
REF_GUARD = "github.ref == 'refs/heads/master'"
# The reset jobs run only for a dispatch of master's copy that sets the input.
RESET_GUARDS = (
    "inputs.reset_to_last_good",
    REF_GUARD,
    "github.event_name == 'workflow_dispatch'",
)
RESET_SKIP = "!inputs.reset_to_last_good"
SCHEDULED = "github.event_name == 'schedule'"
SCHEDULED_PROMOTE = f"({SCHEDULED} && needs.publish.result == 'skipped')"
# Replaces the implicit success(), which a skipped ancestor fails. Not always(), which would
# also move `prod` on a cancelled run.
STATUS_CHECK = "!cancelled()"
PROMOTED = "needs.promote.result == 'success'"
# `tag` moves `prod` only when `decide` said so.
VERDICT_GATE = "needs.promote.outputs.verdict == 'promote'"
MOVED_GATE = "needs.tag.outputs.moved == 'true'"
POST_GATE = "needs.settle.outputs.stateful_hold != ''"
# Weighed even when an earlier job failed or was cancelled, so a moved `prod` always settles.
ONCE_MOVED = ("always()", MOVED_GATE, SCHEDULED)
# What a job's `if` must hold beside the guards every job carries.
CLAUSES = {
    "contexts": (RESET_SKIP,),
    "promote": (STATUS_CHECK, SCHEDULED_PROMOTE),
    "tag": (STATUS_CHECK, PROMOTED, VERDICT_GATE, SCHEDULED),
    "verify": ONCE_MOVED,
    "verdict-status": ONCE_MOVED,
    "settle": ONCE_MOVED,
    "post": ("always()", POST_GATE, SCHEDULED),
    "reconcile": (STATUS_CHECK, PROMOTED, SCHEDULED),
}
# On the schedule these would publish a tip no CI run checked.
NEVER_SCHEDULED = ("contexts", "render")
PERMISSIONS = {
    "contexts": {"contents": "read", "checks": "read", "packages": "read"},
    "render": {"contents": "read", "packages": "read"},
    "images": {"contents": "read", "packages": "write"},
    "publish": {"packages": "write", "id-token": "write"},
    "promote": {
        "contents": "read",
        "checks": "read",
        "packages": "read",
        "pull-requests": "read",
        "statuses": "read",
        "actions": "read",
    },
    "tag": {"packages": "write"},
    "verify": {"contents": "read", "statuses": "read", "packages": "read"},
    "verdict-status": {"statuses": "write"},
    "settle": {"packages": "write", "actions": "write"},
    "post": {"contents": "read"},
    "reconcile": {"packages": "write", "statuses": "read", "actions": "write"},
    "reset-check": {"contents": "read", "packages": "read", "actions": "read"},
    "reset-move": {"packages": "write"},
    REFUSE_JOB: {},
}
# A pending job can be evicted from a group, so `verify` and `settle` join none.
CONCURRENCY = {
    "promote": "promote",
    "tag": "promote",
    "verify": None,
    "settle": None,
    "reset-check": "promote-reset",
    "reset-move": "promote-reset",
}

RENDER_REF = "${{ inputs.sha || github.event.workflow_run.head_sha || github.sha }}"
CHECKED_REF = "${{ needs.contexts.outputs.sha }}"
PROMOTE_REF = "${{ github.sha }}"
# Each job that checks out, the ref it checks out, and whether it needs the full history.
# `verify` and `post` read no history: what they read came from `decide`. Nor does
# `reset-check`, which reads only the registry and DEPLOY_HOLD.
CHECKOUTS = {
    "contexts": (RENDER_REF, True),
    "render": (CHECKED_REF, False),
    "promote": (PROMOTE_REF, True),
    "verify": (PROMOTE_REF, False),
    "post": (PROMOTE_REF, False),
    "reset-check": (PROMOTE_REF, False),
}
NO_CHECKOUT = ("publish", "tag", "verdict-status", "settle", "reconcile", "reset-move")
# The ancestry step must read the dispatched commit, never the workflow's own `github.sha`.
DISPATCHED_SHA = "inputs.sha"
HEAD_SHA = "workflow_run.head_sha"
WEBHOOK = "DEPLOY_DISCORD_WEBHOOK"
SUSPENDED_POST = "Post the suspended-changed hold"
# (job, the reading step's id or name, its env key, the output it reads).
HANDOFFS = (
    ("promote", SUSPENDED_POST, "HOLD", "steps.decide.outputs.suspended_hold"),
    ("promote", SUSPENDED_POST, WEBHOOK, f"secrets.{WEBHOOK}"),
    ("tag", "move", "TARGET", "needs.promote.outputs.target"),
    ("tag", "move", "DIGEST", "needs.promote.outputs.digest"),
    ("tag", "move", "PRIOR_DIGEST", "needs.promote.outputs.prior_digest"),
    ("tag", "move", "RESET_DIGEST", "needs.promote.outputs.reset_digest"),
    ("tag", "move", "SUPERSEDES", "needs.promote.outputs.supersedes"),
    ("tag", "move", "HOLD_READ", "needs.promote.outputs.hold_read"),
    ("verify", "verify", "TARGET", "needs.promote.outputs.target"),
    ("verify", "verify", "MOVED_AT", "needs.tag.outputs.moved_at"),
    (
        "verdict-status",
        "Post the verdict status",
        "HOLD_FORM",
        "needs.promote.outputs.hold_form",
    ),
    ("settle", "apply", "HOLD_FORM", "needs.promote.outputs.hold_form"),
    ("settle", "apply", "RESET_DIGEST", "needs.promote.outputs.reset_digest"),
    ("settle", "apply", "SUPERSEDES", "needs.promote.outputs.supersedes"),
    ("settle", "apply", "CLEARS_HOLD", "needs.promote.outputs.clears_hold"),
    ("reconcile", "apply", "HOLD_FORM", "needs.promote.outputs.hold_form"),
    ("reconcile", "apply", "COMMIT", "needs.promote.outputs.lost_settle"),
    ("reconcile", "apply", "DIGEST", "needs.promote.outputs.lost_settle_digest"),
    (
        "post",
        "Post the stateful hold",
        "HOLD",
        "needs.settle.outputs.stateful_hold",
    ),
)
# The step each job's outputs come from.
WRITERS = {"promote": "decide", "tag": "move", "settle": "apply"}
AFTER_DECIDE = ("tag", "verify", "verdict-status", "settle", "post", "reconcile")


def promote_row(**rows) -> dict:
    """The arguments every promote row shares: its selector, floor and named member."""
    return {
        "files": lambda: tracked(PROMOTE),
        "must_find": frozenset({PROMOTE}),
        "green": (Subject(PROMOTE),),
        **rows,
    }


def job(wf: Workflow, name: str) -> dict:
    return jobs(wf).get(name, {})


def permission_problems(wf: Workflow, wanted: dict[str, dict]) -> list[str]:
    """Each job whose scopes are not exactly `wanted`'s, unlisted jobs included."""
    found = []
    if wf.get("permissions") != {}:
        found.append("the workflow grants permissions above the job level")
    return found + [
        f"{name}: permissions are {job(wf, name).get('permissions')}, not "
        f"{wanted.get(name, 'listed')}"
        for name in sorted(jobs(wf).keys() | wanted.keys())
        if job(wf, name).get("permissions") != wanted.get(name, "listed")
    ]


def trigger_problems(wf: Workflow) -> list[str]:
    found = []
    run = triggers(wf).get("workflow_run") or {}
    if run.get("workflows") != ["CI"] or run.get("types") != ["completed"]:
        found.append("the workflow_run trigger is not CI's completed runs")
    if run.get("branches") != ["master"]:
        found.append("the workflow_run trigger is not filtered to master")
    for banned in ("pull_request", "pull_request_target"):
        if banned in triggers(wf):
            found.append(f"the workflow triggers on {banned}")
    return found


def guard_problems(wf: Workflow) -> list[str]:
    found = []
    for name in PERMISSIONS:
        cond = condition(job(wf, name))
        if name == REFUSE_JOB:
            if cond != f"!{STARTER_GUARD}":
                found.append(f"{name}: its `if` is not the negated starter guard")
            continue
        if STARTER_GUARD not in cond:
            found.append(f"{name}: its `if` lacks the starter guard")
            continue
        guards = RESET_GUARDS if name in RESET_JOBS else (*TRIGGER_GUARDS, REF_GUARD)
        guards += CLAUSES.get(name, ())
        found += [
            f"{name}: its `if` lacks the guard {guard}"
            for guard in guards
            if guard not in cond
        ]
        if name in NEVER_SCHEDULED and SCHEDULED in cond:
            found.append(f"{name}: runs on the schedule")
    if "needs" in job(wf, "reset-check"):
        found.append("reset-check: waits on a job, so a reset can skip with it")
    return found


def checkout_problems(wf: Workflow) -> list[str]:
    found = []
    for name, (ref, full_history) in CHECKOUTS.items():
        checked_out = checkouts(job(wf, name))
        if len(checked_out) != 1:
            found.append(f"{name}: has {len(checked_out)} checkout steps, not one")
            continue
        args = checked_out[0].get("with") or {}
        if args.get("ref") != ref:
            found.append(f"{name}: checks out {args.get('ref')!r}, not {ref!r}")
        if full_history and args.get("fetch-depth") != 0:
            found.append(f"{name}: checks out without fetch-depth: 0")
    found += [
        f"{name}: checks out the repository"
        for name in NO_CHECKOUT
        if checkouts(job(wf, name))
    ]
    return found


def ancestry_problems(wf: Workflow) -> list[str]:
    contexts = job(wf, "contexts")
    ancestry, build = step_index(contexts, "ancestry"), step_index(contexts, "build")
    recheck = step_index(contexts, "ci-recheck")
    if build is None:
        return ["contexts: has no step with id `build`"]
    if ancestry is None or "git merge-base --is-ancestor" not in str(
        steps(contexts)[ancestry].get("run", "")
    ):
        return [
            "contexts: runs no `git merge-base --is-ancestor` step with id `ancestry`"
        ]
    found = []
    if ancestry > build:
        found.append("contexts: checks ancestry after the build step")
    if DISPATCHED_SHA not in str(steps(contexts)[ancestry].get("env")):
        found.append(f"contexts: the ancestry step does not read {DISPATCHED_SHA}")
    if recheck is None or "promote.py ci-verdict" not in str(
        steps(contexts)[recheck].get("run", "")
    ):
        found.append(
            "contexts: runs no `promote.py ci-verdict` step with id `ci-recheck`"
        )
    elif recheck > build:
        found.append(
            "contexts: re-checks a dispatched commit's CI after the build step"
        )
    return found


def handoff_problems(wf: Workflow) -> list[str]:
    promote = job(wf, "promote")
    decide = step_index(promote, "decide")
    if decide is None:
        return ["promote: has no step with id `decide`"]
    found = []
    for reader, step_name, env_key, source in HANDOFFS:
        step = next(
            (
                s
                for s in steps(job(wf, reader))
                if step_name in (s.get("id"), s.get("name"))
            ),
            {},
        )
        if (step.get("env") or {}).get(env_key) != f"${{{{ {source} }}}}":
            found.append(
                f"{reader}: {step_name!r} does not take {env_key} from {source}"
            )
        parts = source.split(".")
        kind, writer, key = parts[0], parts[1], parts[-1]
        if kind == "steps" and f"{source} != ''" not in condition(step):
            found.append(f"{reader}: {step_name!r} does not run on {source}")
        if kind == "needs" and job(wf, writer).get("outputs", {}).get(key) != (
            f"${{{{ steps.{WRITERS[writer]}.outputs.{key} }}}}"
        ):
            found.append(f"{writer}: output {key} is not its {WRITERS[writer]} step's")
    later = [job(wf, name) for name in AFTER_DECIDE]
    after_decide = steps(promote)[decide + 1 :] + [s for j in later for s in steps(j)]
    if any(HEAD_SHA in str(step) for step in after_decide) or any(
        HEAD_SHA in str(job.get("if", "")) for job in later
    ):
        found.append(f"a step after decide reads github.event.{HEAD_SHA}")
    return found


def fetches_cosign(step: dict) -> bool:
    """Whether the step fetches the pinned cosign, inline or through pinned-tool."""
    if step.get("uses") == PINNED_TOOL:
        return (step.get("with") or {}).get("tool") == "cosign"
    return COSIGN_RELEASE in str(step.get("run", ""))


def remove_from(job: str, needle: str):
    """A mutation that replaces the clause `needle` of the job's `if` with `true`."""

    def mutate(wf: Workflow) -> None:
        wf["jobs"][job]["if"] = wf["jobs"][job]["if"].replace(needle, "true")

    return mutate


def schedule_it(job: str):
    def mutate(wf: Workflow) -> None:
        wf["jobs"][job]["if"] = f"{SCHEDULED} || {wf['jobs'][job]['if']}"

    return mutate


def drop_steps(job: str, keep):
    def mutate(wf: Workflow) -> None:
        wf["jobs"][job]["steps"] = [s for s in wf["jobs"][job]["steps"] if keep(s)]

    return mutate


def add_checkout(job: str):
    def mutate(wf: Workflow) -> None:
        checkout = copy.deepcopy(checkouts(wf["jobs"]["render"])[0])
        wf["jobs"][job]["steps"].insert(0, checkout)

    return mutate


def the_bot_on_the_starter_list(wf: Workflow) -> None:
    for job in wf["jobs"].values():
        job["if"] = job["if"].replace(
            '"github-actions[bot]"]', '"github-actions[bot]", "DanielClaudeBot"]'
        )


def step_by(wf: Workflow, job: str, **match) -> dict:
    return next(
        s
        for s in wf["jobs"][job]["steps"]
        if all(s.get(k) == v for k, v in match.items())
    )


def move_build_before_ancestry(wf: Workflow) -> None:
    contexts = wf["jobs"]["contexts"]["steps"]
    build = step_by(wf, "contexts", id="build")
    contexts.remove(build)
    contexts.insert(1, build)
