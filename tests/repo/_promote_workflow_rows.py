"""The promote workflow keeps render code away from every token that can sign or move a tag.

`promote.yml` triggers on `workflow_run`, so GitHub runs master's copy of the file and a PR that
edits it never runs its own edit. Every property is therefore a row here, checked statically
before the edit reaches master. ADR-0020 records the decision behind each one. Each row's red
half is the real file with that one property broken.
"""

import copy

from _promote_workflow import (
    CONCURRENCY,
    NEEDS,
    PERMISSIONS,
    REFUSE_JOB,
    REF_GUARD,
    RENDER_REF,
    RESET_GUARDS,
    RESET_SKIP,
    SCHEDULED,
    SCHEDULED_PROMOTE,
    STATUS_CHECK,
    SUSPENDED_POST,
    TRIGGER_GUARDS,
    VERDICT_GATE,
    MOVED_GATE,
    POST_GATE,
    add_checkout,
    ancestry_problems,
    checkout_problems,
    drop_steps,
    fetches_cosign,
    guard_problems,
    handoff_problems,
    job,
    move_build_before_ancestry,
    permission_problems,
    schedule_it,
    promote_row,
    remove_from,
    step_by,
    the_bot_on_the_starter_list,
    trigger_problems,
)
from _row_table import Census
from _workflow_rows import PROMOTE, checkouts, judge, jobs, mutants, steps, triggers

PROMOTE_ROWS = (
    Census(
        **promote_row(
            name="promote-runs-on-masters-ci-runs",
            reason=(
                "promote publishes and moves `prod`, so it starts only from a completed CI run "
                "on master. A `pull_request` trigger would run a PR author's edit of this file "
                "with its tokens."
            ),
            offence=judge(trigger_problems),
            red=mutants(
                PROMOTE,
                a_pull_request_trigger=lambda wf: triggers(wf).update(
                    pull_request=None
                ),
                a_trigger_on_every_branchs_CI=lambda wf: triggers(wf)[
                    "workflow_run"
                ].pop("branches"),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-jobs-carry-their-guards",
            reason=(
                "Every job runs only for a successful push run of CI on master, from master's "
                "copy of the file, started by an account on the starter list; the reset jobs "
                "only for a dispatch that sets reset_to_last_good. DanielClaudeBot holds write "
                "access, so without the starter guard it could dispatch a reset. "
                "`refuse-starter` runs on exactly the starter guard's negation. CLAUSES holds "
                "what a single job needs beside that. The scheduled run at the reboot window's "
                "end skips every job before `promote`, so each later job names the schedule and "
                "reads its predecessor's result itself; without that the run decides and never "
                "moves `prod`, and stays green. A reset renders and promotes nothing, and waits "
                "on no job that reads the window."
            ),
            offence=judge(guard_problems),
            red=mutants(
                PROMOTE,
                a_trigger_guard_removed=remove_from("render", TRIGGER_GUARDS[2]),
                a_job_without_the_ref_check=remove_from("tag", REF_GUARD),
                the_bot_on_the_starter_list=the_bot_on_the_starter_list,
                a_refusal_that_is_not_the_guards_negation=lambda wf: wf["jobs"][
                    REFUSE_JOB
                ].update({"if": "github.event_name == 'workflow_dispatch'"}),
                reset_check_without_its_input=remove_from(
                    "reset-check", RESET_GUARDS[0]
                ),
                contexts_on_a_reset=remove_from("contexts", RESET_SKIP),
                a_reset_that_needs_promote=lambda wf: wf["jobs"]["reset-check"].update(
                    needs="promote"
                ),
                contexts_on_the_schedule=schedule_it("contexts"),
                render_on_the_schedule=schedule_it("render"),
                promote_on_implicit_success=remove_from("promote", STATUS_CHECK),
                promote_on_a_published_tip_only=remove_from(
                    "promote", SCHEDULED_PROMOTE
                ),
                tag_on_implicit_success=remove_from("tag", STATUS_CHECK),
                tag_without_the_verdict_gate=remove_from("tag", VERDICT_GATE),
                tag_without_the_schedule=remove_from("tag", SCHEDULED),
                verify_without_always=remove_from("verify", "always()"),
                settle_without_the_moved_gate=remove_from("settle", MOVED_GATE),
                settle_without_the_schedule=remove_from("settle", SCHEDULED),
                verdict_status_without_the_schedule=remove_from(
                    "verdict-status", SCHEDULED
                ),
                reconcile_without_the_schedule=remove_from("reconcile", SCHEDULED),
                post_on_a_hold_settle_never_sets=remove_from("post", POST_GATE),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-jobs-hold-only-their-permissions",
            reason=(
                "Code that runs during a render or a decision never holds a token that can "
                "sign, push, move a tag or post a status. Each job's scopes are pinned exactly, "
                "nothing is granted above the job level, and a job PERMISSIONS does not list "
                "is refused, because no row here would hold its guard."
            ),
            offence=judge(lambda wf: permission_problems(wf, PERMISSIONS)),
            red=mutants(
                PROMOTE,
                an_extra_permission=lambda wf: wf["jobs"]["publish"][
                    "permissions"
                ].update(contents="read"),
                verify_holds_packages_write=lambda wf: wf["jobs"]["verify"][
                    "permissions"
                ].update(packages="write"),
                settle_with_id_token_write=lambda wf: wf["jobs"]["settle"][
                    "permissions"
                ].update({"id-token": "write"}),
                a_workflow_level_grant=lambda wf: wf.update(
                    permissions={"contents": "read"}
                ),
                an_unlisted_job=lambda wf: wf["jobs"].update(
                    extra=copy.deepcopy(wf["jobs"]["post"])
                ),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-jobs-need-their-predecessors",
            reason=(
                "The `needs` chain is the order publish, promote, tag, verify, settle. A job "
                "that loses a `needs` starts before the output it reads exists."
            ),
            offence=judge(
                lambda wf: [
                    f"{name}: needs {job(wf, name).get('needs')!r}, not {wanted!r}"
                    for name, wanted in NEEDS.items()
                    if job(wf, name).get("needs") != wanted
                ]
            ),
            red=mutants(
                PROMOTE, tag_without_needs=lambda wf: wf["jobs"]["tag"].pop("needs")
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-moves-share-one-concurrency-group",
            reason=(
                "`promote` and `tag` share the `promote` group and the reset jobs the "
                "`promote-reset` group, none cancelling in progress, so two runs never move "
                "`prod` at once and a reset never waits behind a promotion. `verify` and "
                "`settle` join no group, because a newer run would evict a pending one with "
                "its hold unwritten."
            ),
            offence=judge(
                lambda wf: [
                    f"{name}: its concurrency group is not {group}"
                    for name, group in CONCURRENCY.items()
                    if job(wf, name).get("concurrency")
                    != (group and {"group": group, "cancel-in-progress": False})
                ]
            ),
            red=mutants(
                PROMOTE,
                tag_outside_the_promote_group=lambda wf: wf["jobs"]["tag"].pop(
                    "concurrency"
                ),
                a_reset_job_in_the_promote_group=lambda wf: wf["jobs"]["reset-move"][
                    "concurrency"
                ].update(group="promote"),
                settle_in_the_promote_group=lambda wf: wf["jobs"]["settle"].update(
                    concurrency={"group": "promote", "cancel-in-progress": False}
                ),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-checkouts-name-their-ref",
            reason=(
                "`render` checks out the commit it publishes; the jobs holding a token check "
                "out the workflow's own commit, so a published commit's code never runs beside "
                "a write token. The jobs that sign, tag or settle check out nothing."
            ),
            offence=judge(checkout_problems),
            red=mutants(
                PROMOTE,
                promote_checks_out_head_sha=lambda wf: checkouts(wf["jobs"]["promote"])[
                    0
                ]["with"].update(ref=RENDER_REF),
                a_shallow_promote_checkout=lambda wf: checkouts(wf["jobs"]["promote"])[
                    0
                ]["with"].pop("fetch-depth"),
                publish_checks_out=add_checkout("publish"),
                settle_checks_out_code=add_checkout("settle"),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-contexts-checks-a-dispatched-commit-first",
            reason=(
                "A dispatch names any `sha`, so `contexts` refuses one that is not on master and "
                "re-reads its CI verdict, both before the build step runs its code. `render` "
                "checks out the commit this job hands on."
            ),
            offence=judge(ancestry_problems),
            red=mutants(
                PROMOTE,
                contexts_without_the_ancestry_check=drop_steps(
                    "contexts", lambda s: s.get("id") != "ancestry"
                ),
                a_render_step_before_the_ancestry_step=move_build_before_ancestry,
                an_ancestry_step_that_reads_github_sha=lambda wf: step_by(
                    wf, "contexts", id="ancestry"
                )["env"].update(WANTED="${{ github.sha }}"),
                contexts_with_no_CI_recheck=drop_steps(
                    "contexts", lambda s: s.get("id") != "ci-recheck"
                ),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-later-jobs-read-decides-outputs",
            reason=(
                "`decide` names the target and digest it verified. A step after it that reads "
                "the trigger's head_sha acts on a commit decide did not weigh. HANDOFFS names each "
                "value a later step acts on: a broken link moves `prod` without comparing it, "
                "counts an earlier promotion's statuses, or writes and posts no hold."
            ),
            offence=judge(handoff_problems),
            red=mutants(
                PROMOTE,
                tag_reads_head_sha=lambda wf: step_by(wf, "tag", name="Move prod")[
                    "env"
                ].update(TARGET="${{ github.event.workflow_run.head_sha }}"),
                verify_waits_on_the_triggering_commit=lambda wf: step_by(
                    wf, "verify", id="verify"
                )["env"].update(TARGET="${{ github.event.workflow_run.head_sha }}"),
                lost_settle_not_handed_on=lambda wf: wf["jobs"]["promote"][
                    "outputs"
                ].pop("lost_settle"),
                a_tag_that_moves_prod_without_comparing=lambda wf: step_by(
                    wf, "tag", id="move"
                )["env"].pop("PRIOR_DIGEST"),
                a_verify_that_reads_statuses_from_before_the_move=lambda wf: step_by(
                    wf, "verify", id="verify"
                )["env"].pop("MOVED_AT"),
                settle_reads_a_misspelt_hold_form=lambda wf: step_by(
                    wf, "settle", id="apply"
                )["env"].update(HOLD_FORM="${{ needs.promote.outputs.holdform }}"),
                promote_without_the_hold_form_output=lambda wf: wf["jobs"]["promote"][
                    "outputs"
                ].pop("hold_form"),
                post_reads_a_hold_settle_never_sets=lambda wf: step_by(
                    wf, "post", name="Post the stateful hold"
                )["env"].update(HOLD="${{ needs.settle.outputs.hold }}"),
                the_suspended_post_reads_a_misspelt_output=lambda wf: step_by(
                    wf, "promote", name=SUSPENDED_POST
                )["env"].update(HOLD="${{ steps.decide.outputs.suspended }}"),
                the_suspended_post_runs_on_another_output=lambda wf: step_by(
                    wf, "promote", name=SUSPENDED_POST
                ).update({"if": "${{ steps.decide.outputs.suspended != '' }}"}),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-installs-cosign-only-where-it-signs",
            reason=(
                "cosign signs in `publish` and verifies in `contexts` and `promote`; no other "
                "job needs it."
            ),
            offence=judge(
                lambda wf: (
                    []
                    if {
                        name
                        for name, job in jobs(wf).items()
                        if any(fetches_cosign(s) for s in steps(job))
                    }
                    == {"contexts", "publish", "promote"}
                    else [
                        "cosign is not installed in exactly contexts, publish and promote"
                    ]
                )
            ),
            red=mutants(
                PROMOTE,
                promote_without_its_cosign_fetch=drop_steps(
                    "promote", lambda s: not fetches_cosign(s)
                ),
            ),
        )
    ),
)
