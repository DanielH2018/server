"""The promote workflow's render bundle and its uv environment.

Each row's red half is the real `promote.yml` with that one property broken. The other promote
row modules hold the workflow's guards, permissions and handoffs.
"""

from _promote_render_workflow import (
    NEEDS_A_BUILD,
    RENDER_BUNDLE,
    USES_RENDER_BUNDLE,
    branch_problems,
    bundle_row,
    bundle_source_problems,
    check_order_problems,
    drop_bundle_step,
    move_step_after,
    render_bundle_step,
    replace_in_build,
    uv_group_flag_problems,
    uv_override_problems,
)
from _promote_workflow import drop_steps, promote_row, remove_from, step_by
from _row_table import Census, Subject, tracked
from _workflow_rows import PROMOTE, judge, mutants

PROMOTE_RENDER_ROWS = (
    Census(
        **bundle_row(
            name="promote-render-censuses-the-bundle-before-gitleaks",
            reason=(
                "The census and gates step, `promote.py check-bundle`, and `secret.py check` "
                "over the SOPS copies, which `.gitleaks.toml` skips, run after the build and "
                "before gitleaks. The upload that hands `out/` to `publish`, the job that "
                "pushes, comes after all three. `--against-prod` carries the tag rule."
            ),
            offence=judge(check_order_problems),
            red=mutants(
                RENDER_BUNDLE,
                the_census_after_gitleaks=move_step_after("check-bundle", "gitleaks"),
                the_ciphertext_check_after_gitleaks=move_step_after(
                    "ciphertext", "gitleaks"
                ),
                no_ciphertext_check=drop_bundle_step("ciphertext"),
                gitleaks_after_the_handoff=move_step_after("gitleaks", None),
                no_census_step=drop_bundle_step("check-bundle"),
                a_census_that_skips_the_tag_rule=lambda action: next(
                    s for s in action["runs"]["steps"] if s.get("id") == "check-bundle"
                ).update(
                    run="uv run python scripts/deploy_tools/promote.py check-bundle out"
                ),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-publishes-the-bundle-one-job-checked",
            reason=(
                "`contexts` hands the bundle on when a signed bundle records every image, and "
                "`render` does after `images` otherwise. Both run the render-bundle action, so "
                "both run its checks. `publish` accepts a skipped `render` only on `contexts`' "
                "own word: without that clause it would push nothing or run on a failed render. "
                "`contexts` reads the known digests from the newest bundle cosign verifies, and "
                "`render` takes the map `images` settled."
            ),
            offence=judge(bundle_source_problems),
            red=mutants(
                PROMOTE,
                a_publish_job_that_does_not_need_render=lambda wf: wf["jobs"][
                    "publish"
                ].update(needs="contexts"),
                a_publish_that_runs_whatever_render_did=remove_from(
                    "publish", "needs.render.result == 'success'"
                ),
                a_publish_on_the_implicit_success=remove_from(
                    "publish", "!cancelled()"
                ),
                a_publish_after_a_failed_contexts=remove_from(
                    "publish", "needs.contexts.result == 'success'"
                ),
                images_built_beside_a_finished_bundle=remove_from(
                    "images", NEEDS_A_BUILD
                ),
                contexts_that_renders_with_an_image_unsettled=lambda wf: (
                    render_bundle_step(wf, "contexts").pop("if")
                ),
                contexts_that_pins_digests_nothing_checked=lambda wf: (
                    render_bundle_step(wf, "contexts")["with"].update(
                        {"image-digests": "contexts/known-digests.json"}
                    )
                ),
                a_render_job_that_skips_the_action=drop_steps(
                    "render", lambda s: s.get("uses") != USES_RENDER_BUNDLE
                ),
                contexts_that_never_asks_the_registry=drop_steps(
                    "contexts", lambda s: s.get("id") != "reuse"
                ),
                contexts_that_reads_no_digests=lambda wf: step_by(
                    wf, "contexts", id="known"
                ).update(run="true"),
                a_render_that_takes_the_known_digests=lambda wf: step_by(
                    wf, "render", uses="actions/download-artifact@v8.0.2"
                )["with"].update(name="contexts"),
            ),
        )
    ),
    Census(
        **bundle_row(
            name="promote-render-tag-branch-writes-every-image-context",
            reason=(
                "A `--role` render records only the named tags' images, and the next run "
                "rebuilds an image the bundle does not record, so the tag branch passes "
                "`--all-images` too. With no published tag, `cluster` without `--role` renders "
                "every tag, so that branch alone runs `--shared-only --all-images`."
            ),
            offence=judge(branch_problems),
            red=mutants(
                RENDER_BUNDLE,
                a_tag_branch_that_renders_only_the_named_tags_images=replace_in_build(
                    " --all-images", ""
                ),
                a_no_tag_branch_that_renders_no_shared_kind=replace_in_build(
                    " --shared-only", ""
                ),
                a_no_tag_branch_that_writes_no_image_context=replace_in_build(
                    " --shared-only --all-images", " --shared-only"
                ),
            ),
        )
    ),
    Census(
        **promote_row(
            name="promote-jobs-never-override-the-uv-env",
            reason=(
                "No job or step sets UV_NO_DEV or UV_NO_GROUP again, since the override "
                "reinstalls the group the workflow env drops."
            ),
            offence=judge(uv_override_problems),
            red=mutants(
                PROMOTE,
                render_re_enables_the_dev_group=lambda wf: (
                    wf["jobs"]["render"].setdefault("env", {}).update(UV_NO_DEV="")
                ),
            ),
        )
    ),
    Census(
        name="promote-uv-calls-ask-for-no-group",
        reason=(
            "A `uv run` or `uv sync` with `--dev`, `--only-dev`, `--group` or "
            "`--all-groups` installs a group the workflow env drops, in a job's own step or "
            "in the render-bundle action's."
        ),
        files=lambda: tracked(PROMOTE, RENDER_BUNDLE),
        must_find=frozenset({PROMOTE, RENDER_BUNDLE}),
        green=(Subject(PROMOTE), Subject(RENDER_BUNDLE)),
        offence=judge(uv_group_flag_problems),
        red=(
            *mutants(
                RENDER_BUNDLE,
                a_bundle_step_asks_for_a_group=replace_in_build(
                    "uv run python", "uv run --group dev python"
                ),
            ),
            *mutants(
                PROMOTE,
                a_job_step_asks_for_a_group=lambda wf: step_by(
                    wf, "contexts", id="build"
                ).update(run="uv sync --dev"),
            ),
        ),
    ),
)
