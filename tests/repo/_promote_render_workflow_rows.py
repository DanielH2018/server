"""The promote workflow's render bundle.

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
)
from _promote_workflow import drop_steps, promote_row, remove_from, step_by
from _row_table import Census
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
                "both run its checks. `promote` starts beside `publish`, on the same clause, and "
                "`decide` waits for that job. `publish` accepts a skipped `render` only on `contexts`' "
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
                a_promote_that_starts_before_an_image_build_ends=lambda wf: wf["jobs"][
                    "promote"
                ].update(needs="contexts"),
                a_promote_that_runs_whatever_render_did=remove_from(
                    "promote", "needs.render.result == 'success'"
                ),
                a_decide_that_waits_for_no_publish=lambda wf: step_by(
                    wf, "promote", id="decide"
                ).update(run="promote.py decide"),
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
)
