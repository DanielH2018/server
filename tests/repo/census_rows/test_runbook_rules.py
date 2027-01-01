"""The operator-only runbooks say their steps in a safe order, one `RunbookRule` row each.

Every step these sections describe needs `sudo k3s kubectl` or the `DEPLOY_HOLD` variable, so
no test can run them, and each rule reads its section as text (D5 step 29, ADR-0020). Each
rule is a mistake that leaves the cluster worse than the failure the runbook answers.

Run: uv run pytest tests/repo/census_rows/test_runbook_rules.py
"""

import re
from dataclasses import replace

import pytest
from _runbook_rule import (
    COMMANDS,
    ITEMS,
    LINES,
    STEPS,
    RunbookRule,
    check,
    edit,
    edit_words,
    move_line_after,
    move_step,
    proof_problems,
)

FLUX = "docs/deploy/flux-deploy-plane.md"
SNAPSHOT_DRILLS = "docs/recovery/drills/volume-snapshot-drills.md"
BREAK_GLASS = "docs/recovery/break-glass.md"
ALERT_RUNBOOKS = "docs/monitoring/alerting/alert-runbooks.md"

RECOVERY = "## Recovering Flux by hand"
UPGRADE = "### A broken controller upgrade"
SYNC = "### A broken sync object"
BOOTSTRAP = "## Bootstrapping Flux on a rebuilt cluster"
REVERT_RUNBOOK = "## The revert runbook"
BRANCH_1 = "### Branch 1: a snapshot role failed"
HOLD = "### Before you clear `DEPLOY_HOLD` or resume a suspended tag"
STOP = "## Stopping one service: `flux_suspend`"
PLANNED_SHUTDOWN = "### Scenario: a planned shutdown of the whole lab"
POWER_RETURN = "### Scenario: power returns after both nodes went down"
DAMAGED_IMAGES = "#### Images damaged by the power loss"
K3S_HANG = "### Scenario: `systemctl restart k3s` never returns after an API-server flag change"
UNBALANCED = "### `K8sNodesUnbalanced`"
RESTART_ONE_APP = "### An app does not start or keeps restarting"

OPERATOR_MANAGER = "--field-manager=homelab-operator"
KUSTOMIZE_MANAGER = "--field-manager=kustomize-controller"

_SUSPEND = re.compile(r'\bpatch\b.*"suspend":\s*(true|false)')
_SERVER_SIDE_APPLY = re.compile(r"\bkubectl apply\b.*--server-side")
_HOLD_SET = re.compile(r"gh variable set DEPLOY_HOLD --body (?!none\b)")
_HAND_APPLY = re.compile(r"\bkubectl apply\b")
_ROOT_APPLY = re.compile(r"\bkubectl apply\b.*\broot\.yaml\b")
_KUBECTL_PATCH = re.compile(r"\bkubectl\b.*\bpatch\b")

_HAND_PATCH_REASON = (
    "A hand suspend or resume under kubectl's default manager is taken back by "
    "kustomize-controller at the next reconcile of the Kustomization that applies the "
    f"suspended object. `{OPERATOR_MANAGER}` matches none of the managers it cleans."
)
_HOLD_FIRST_REASON = (
    "A hand-apply branch sets DEPLOY_HOLD before its apply, so a promotion cannot move `prod` "
    "past the reset while the operator works."
)
_OFFLINE_ORDER = (
    "Once the WAN returns, run this step's `gh variable set DEPLOY_HOLD` first, before any "
    "resume, because a queued `promote` run can start as soon as GitHub answers."
)
ROWS = (
    RunbookRule(
        name="recovery-hand-patch-names-the-operator-manager",
        reason=_HAND_PATCH_REASON,
        doc=FLUX,
        heading=(RECOVERY,),
        unit=LINES,
        select=_SUSPEND,
        require=(OPERATOR_MANAGER,),
        red=(
            edit(
                f'{OPERATOR_MANAGER} -p \'{{"spec":{{"suspend":false}}}}\'',
                '-p \'{"spec":{"suspend":false}}\'',
            ),
        ),
    ),
    RunbookRule(
        name="recovery-server-side-apply-forces-conflicts",
        reason=(
            "The API server refuses a server-side apply on exactly the fields that broke, "
            "unless it carries `--force-conflicts`."
        ),
        doc=FLUX,
        heading=(RECOVERY,),
        unit=LINES,
        select=_SERVER_SIDE_APPLY,
        require=("--force-conflicts",),
        red=(edit("apply --server-side --force-conflicts", "apply --server-side"),),
    ),
    *(
        RunbookRule(
            name=f"recovery-hold-precedes-the-apply:{branch}",
            reason=_HOLD_FIRST_REASON,
            doc=FLUX,
            heading=(RECOVERY, branch),
            unit=LINES,
            select=_SERVER_SIDE_APPLY,
            precede=_HOLD_SET,
            red=(move_line_after(_HOLD_SET, _SERVER_SIDE_APPLY),),
        )
        for branch in (UPGRADE, SYNC)
    ),
    RunbookRule(
        name="bootstrap-restore-precedes-the-root-apply",
        reason=(
            "The root Kustomization provisions every stateful tag's PVC. Applied before the "
            "Longhorn restore, it provisions empty volumes under the backed-up names."
        ),
        doc=FLUX,
        heading=(BOOTSTRAP,),
        unit=LINES,
        select=_ROOT_APPLY,
        precede=re.compile(r"runbook_gates\.py longhorn-dr"),
        red=(move_step(9, before=7),),
    ),
    RunbookRule(
        name="bootstrap-hand-apply-names-the-root-manager",
        reason=(
            f"`{KUSTOMIZE_MANAGER}` is the root's own manager. A hand apply under another "
            "conflicts with the root's first apply."
        ),
        doc=FLUX,
        heading=(BOOTSTRAP,),
        unit=LINES,
        select=_HAND_APPLY,
        require=(KUSTOMIZE_MANAGER,),
        red=(edit(f"{KUSTOMIZE_MANAGER} -f <out>/root.yaml", "-f <out>/root.yaml"),),
    ),
    RunbookRule(
        name="bootstrap-reset-names-its-condition-and-exception",
        reason=(
            "A reset to `last-good` across a snapshot role or a forward-only tag applies an "
            "older image onto restored data, so a step naming the reset states that condition "
            "and the recorded judgment that excepts it."
        ),
        doc=FLUX,
        heading=(BOOTSTRAP,),
        unit=STEPS,
        select=re.compile(r"reset_to_last_good"),
        require=(
            "only when no tag changed between `last-good` and `prod` is a snapshot role or "
            "a forward-only tag",
            "The one exception",
            "recorded in the hold's thread before the dispatch",
        ),
        red=(
            edit_words(
                "only when no tag changed between `last-good` and `prod` is a snapshot role "
                "or a forward-only tag",
                "",
            ),
        ),
    ),
    *(
        RunbookRule(
            name=f"hand-patch-names-the-operator-manager:{doc}",
            reason=_HAND_PATCH_REASON,
            doc=doc,
            heading=(heading,),
            unit=COMMANDS,
            select=select,
            require=(OPERATOR_MANAGER,),
            red=(edit(f"\n      {OPERATOR_MANAGER} -p", "\n      -p"),),
        )
        for doc, heading, select in (
            (SNAPSHOT_DRILLS, REVERT_RUNBOOK, _KUBECTL_PATCH),
            (BREAK_GLASS, HOLD, _SUSPEND),
            (FLUX, STOP, _SUSPEND),
        )
    ),
    *(
        RunbookRule(
            name=f"{scenario}-clear-follows-a-read-of-the-hold",
            reason=(
                "A scenario clears DEPLOY_HOLD only after reading it, because a clear that "
                "does not first read the hold can erase a failure hold set meanwhile."
            ),
            doc=BREAK_GLASS,
            heading=(heading,),
            unit=COMMANDS,
            select=re.compile(r"gh variable set DEPLOY_HOLD --body none"),
            precede=re.compile(r"gh variable get DEPLOY_HOLD"),
            red=(
                edit("`gh variable get DEPLOY_HOLD -R DanielH2018/server`", "nothing"),
            ),
        )
        for scenario, heading in (("hold", HOLD), ("power-return", POWER_RETURN))
    ),
    *(
        RunbookRule(
            name=f"{section}-restart-names-the-operator-manager",
            reason=(
                "Flux takes over each field manager whose name starts with `kubectl` and drops the "
                "restart annotation it wrote, so a restart under the default manager rolls the pod "
                "twice."
            ),
            doc=ALERT_RUNBOOKS,
            heading=(heading,),
            unit=LINES,
            select=re.compile(r"\bkubectl\b.*\brollout restart\b"),
            require=(OPERATOR_MANAGER,),
            red=(edit(f" {OPERATOR_MANAGER}", ""),),
        )
        for section, heading in (
            ("unbalanced", UNBALANCED),
            ("one-app", RESTART_ONE_APP),
        )
    ),
    RunbookRule(
        name="planned-shutdown-sets-the-hold-before-the-checks",
        reason=(
            "The hold comes before the read for work in flight, so no promotion starts after "
            "the read found none."
        ),
        doc=BREAK_GLASS,
        heading=(PLANNED_SHUTDOWN,),
        unit=STEPS,
        select=re.compile(r"probe\.py landing"),
        precede=_HOLD_SET,
        red=(move_step(2, before=1),),
    ),
    RunbookRule(
        name="planned-shutdown-sets-the-wake-hold-before-the-poweroff",
        reason=(
            "A planned shutdown sets daniel-pi0's wake hold before either node powers off, or "
            "the Pi can take the work for an outage and wake a node that is being worked on."
        ),
        doc=BREAK_GLASS,
        heading=(PLANNED_SHUTDOWN,),
        unit=STEPS,
        select=re.compile(r"systemctl poweroff"),
        precede=re.compile(r"/pi-power-wake hold\b"),
        red=(move_step(4, before=3),),
    ),
    RunbookRule(
        name="k3s-hang-masks-the-updater-before-the-older-package",
        reason=(
            "The updater installs the newest package at its next fire, so an older one "
            "stays only while `homelab-updater.timer` is masked."
        ),
        doc=BREAK_GLASS,
        heading=(K3S_HANG,),
        unit=LINES,
        select=re.compile(r"apt-get install"),
        precede=re.compile(r"mask --now homelab-updater\.timer"),
        red=(
            move_line_after(
                re.compile(r"mask --now homelab-updater\.timer"),
                re.compile(r"apt-get install"),
            ),
        ),
    ),
    RunbookRule(
        name="damaged-image-pods-are-deleted-before-the-rmi",
        reason=(
            "The damaged-image fix deletes the failing pods before `crictl rmi`, because a "
            "container that still runs the image holds its damaged layers."
        ),
        doc=BREAK_GLASS,
        heading=(POWER_RETURN, DAMAGED_IMAGES),
        unit=STEPS,
        select=re.compile(r"crictl rmi"),
        precede=re.compile(r"\bdelete pod\b"),
        red=(move_step(2, before=1),),
    ),
    RunbookRule(
        name="hand-suspend-offline-branch-sets-the-hold-before-any-resume",
        reason=(
            "When GitHub cannot be reached, the hand suspend sets DEPLOY_HOLD before any "
            "resume, because a queued `promote` run can start as soon as GitHub answers. To "
            "reword the sentence, reword `_OFFLINE_ORDER` in the same commit."
        ),
        doc=FLUX,
        heading=(STOP,),
        unit=ITEMS,
        select=re.compile(r"^- \*\*When GitHub cannot be reached\*\*"),
        require=(_OFFLINE_ORDER,),
        red=(edit_words(_OFFLINE_ORDER, ""),),
    ),
    RunbookRule(
        name="classify-step-names-its-comparison-value",
        reason=(
            "A step that reads `lastAttemptedRevision` names the `prod@sha256:` value it is "
            "compared with, or the operator compares it with a SHA it never matches."
        ),
        doc=SNAPSHOT_DRILLS,
        heading=(REVERT_RUNBOOK,),
        unit=ITEMS,
        select=re.compile(r"lastAttemptedRevision"),
        require=("prod@sha256:",),
        red=(edit("`prod@sha256:<digest of sha-<R>>`", "R's SHA"),),
    ),
    RunbookRule(
        name="last-good-wait-reads-the-origin-key",
        reason=(
            "`.status.artifact.revision` is a digest, never a commit, so the wait for "
            "`last-good` reads the `org.opencontainers.image.revision` key."
        ),
        doc=SNAPSHOT_DRILLS,
        heading=(REVERT_RUNBOOK, BRANCH_1),
        unit=COMMANDS,
        select=re.compile(r"ocirepository homelab"),
        require=(r"org\.opencontainers\.image\.revision",),
        red=(
            edit(
                r"{.status.artifact.metadata.org\.opencontainers\.image\.revision}",
                "{.status.artifact.revision}",
            ),
        ),
    ),
)

_IDS = [row.name for row in ROWS]


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_runbook_rule_holds_on_its_section(row: RunbookRule):
    problems = check(row)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("row", ROWS, ids=_IDS)
def test_runbook_rule_flags_each_red_fixture(row: RunbookRule):
    problems = proof_problems(row)
    assert not problems, problems


_TOY = RunbookRule(
    name="toy",
    reason="toy",
    doc=FLUX,
    heading=(BOOTSTRAP,),
    unit=LINES,
    select=_HAND_APPLY,
    require=(KUSTOMIZE_MANAGER,),
    red=(edit(KUSTOMIZE_MANAGER, ""),),
)


def test_a_rule_whose_heading_is_gone_reports_its_subject_gone():
    [problem] = check(replace(_TOY, heading=(BOOTSTRAP, "### No such heading")))
    assert problem.startswith("toy: subject gone: delete this row"), problem


def test_commands_keeps_inline_spans_and_fenced_lines_in_document_order():
    text = "Read `gh variable get X`.\n\n```bash\nkubectl apply \\\n  -f a\n```\n\nThen `b`.\n"
    assert COMMANDS(text) == ["gh variable get X", "kubectl apply -f a", "b"]
