"""Every exit-code contract this repo's entry points share, named once.

WHY ONE MODULE. A contract decoded in two places drifts: a bare integer in one consumer and
a frozenset in another are tied together by nothing, so a change to one cannot fail the other.
Every consumer imports the names from here.

WHY IT SITS IN `scripts/lib/` RATHER THAN `scripts/deploy_tools/`. `lib/` is the directory
every other script can already import. A scheme kept in `deploy_tools` reads as one tool
family's private business, and the rest of `scripts/` grows codings of its own. A new entry
point takes the spine below instead of inventing another coding.

THE SYSEXITS SPINE. `OK`, `FAILED`, `USAGE_ERROR` and `TEMP_FAIL` are the four values every
family reuses, taken from `sysexits.h` so an operator reading a bare number gets the same
answer from any script here: 64 is always "you typed the command wrong", 75 is always "nothing
happened, try again later", 0 and 1 are the verdicts. Each family defines its own names in
terms of them rather than restating the integer.

THE FAMILIES ARE STILL DISJOINT VOCABULARIES OVER THE SAME SMALL INTEGERS, outside the spine.
2 means "the CI gate is disarmed" to await_ci.py and "the branch is on origin with no PR" to
publish_pr.py; 3 means "the probe does not apply" to probe.py and "nothing was placed" to
`fanout.py place`. The prefixes are what let a reader tell which contract a value belongs to,
so they are not decoration.

`CONTRACTS` AT THE BOTTOM HOLDS THE TWO CONTRACTS A PROGRAM PRINTS. The docs fragment of
`land.sh`'s exit codes and `probe.py --help` render their rows from it, and `test_exit_codes.py`
asserts it covers every `LAND_` and `PROBE_` constant. Every other entry point says what its
codes mean in its own `--help`.

Typical usage example:

    from lib.exit_codes import LAND_GAVE_UP

    if rc == LAND_GAVE_UP:
        ...
"""

import dataclasses

# The spine every family below reuses
# sysexits.h's EX_USAGE and EX_TEMPFAIL, plus the two verdict codes. A family names these
# rather than the integer, so "64 is a usage error" holds for every entry point in the repo.
OK = 0
FAILED = 1
USAGE_ERROR = 64
TEMP_FAIL = 75

# scripts/deploy_tools/await_ci.py
# `land_lib.tools.await_ci_verdict` maps await_ci's own CLI contract onto these.
CI_GREEN = OK
CI_RED = FAILED
CI_DISARMED = 2
CI_UNPROVEN = 4
CI_PENDING = TEMP_FAIL

# scripts/deploy_tools/land.sh
# Documented in land.py's module docstring, which is what `--help` prints.
# LAND_BAD_ARGS is the spine's 64. argparse's own SystemExit(2) would leave a caller unable
# to tell "you typed the command wrong" from `CI_DISARMED` arriving
# through the same pipeline, so `land.py` parses with `lib.cli_help.ArgumentParser`, which
# exits 64.
LAND_SETTLED = OK
LAND_FAILED = FAILED
LAND_BAD_ARGS = USAGE_ERROR
LAND_GAVE_UP = TEMP_FAIL
# sysexits.h's EX_NOPERM. Its own code, because `claude-land@.service.j2` lists it in
# `SuccessExitStatus=`, so nothing but that refusal may exit with it.
LAND_NEEDS_APPROVAL = 77

# scripts/deploy_tools/publish_pr.py
# What state the tree is in afterwards. 1 promises the commit is still local and there is
# nothing to clean up on origin; 2 promises the opposite.
PUBLISH_PUBLISHED = OK
PUBLISH_STILL_LOCAL = FAILED
PUBLISH_PUSHED_NO_PR = 2

# scripts/diagnostics/probe.py
# Every verdict subcommand: 0 and 1 are what the probe observed, and 75 means it observed
# nothing because it could not read its source (a curl, an ssh or a kubectl read that failed,
# or a read that came back empty). A caller retries on 75 and investigates on 1. 64 is
# an argument the probe cannot act on, such as `--since 3x`: no retry can succeed, and nothing
# was observed, so it names no verdict. 3 is `health` reporting that the tag names
# nothing it can check, so a deploy gate skips the tag rather than grading it. 4 is `health`
# reporting a rollout in progress and no other fault, so a later read can pass.
PROBE_OK = OK
PROBE_FAILED = FAILED
PROBE_NOT_APPLICABLE = 3
PROBE_ROLLING = 4
PROBE_USAGE_ERROR = USAGE_ERROR
PROBE_UNREADABLE = TEMP_FAIL

# scripts/dev/fanout_lib/place.py (`fanout.py place`)
# `launch` and `status` share one vocabulary. 3 is "nothing was placed" and nothing else, so a
# launch that started batches while dropping a refused claim exits 7 instead. A
# `status` read that timed out is 75, but only when no batch reports something worse: a failed
# batch (5) or one that needs a hand (1) outranks "read again later" (`status.exit_tier`).
FANOUT_PLACE_OK = OK
FANOUT_PLACE_FAILED = FAILED
FANOUT_PLACE_NOTHING_PLACED = 3
FANOUT_PLACE_NO_HOST_READABLE = 4
FANOUT_PLACE_BATCH_FAILED = 5
FANOUT_PLACE_NO_SIGNING_HOST = 6
FANOUT_PLACE_PARTLY_LAUNCHED = 7
FANOUT_PLACE_LOCK_TIMEOUT = 8
FANOUT_PLACE_BAD_ARGS = USAGE_ERROR
FANOUT_PLACE_UNREAD = TEMP_FAIL

# scripts/docs/build_docs.py
# 2 and 3 name which half failed, because `docs-refresh.sh` answers them oppositely: stale
# pages behind a fresh site against a stale site. 1 is an uncaught crash.
BUILD_DOCS_OK = OK
BUILD_DOCS_GENERATOR_FAILED = 2
BUILD_DOCS_SITE_FAILED = 3

# scripts/dev/findings.py
# 3 is the register refusing the write, which `fanout_lib.abandon` reads as "the claim was
# already gone".
FINDINGS_REFUSED = 3
FINDINGS_BAD_ARGS = USAGE_ERROR

# scripts/dev/fact_status.py
FACT_STATUS_BAD_ARGS = USAGE_ERROR
FACT_STATUS_BAD_REF = 2

# scripts/secrets_mgmt/secret_rotation.py
# A refused argument (a future date for `record`, a key the registry lacks) is usage.
SECRET_ROTATION_BAD_ARGS = USAGE_ERROR

# scripts/secrets_mgmt/recovery_kit.py
RECOVERY_KIT_OK = OK
RECOVERY_KIT_STALE = FAILED
RECOVERY_KIT_BAD_ARGS = USAGE_ERROR

# scripts/dev/renovate_rebase.py
RENOVATE_REBASE_GH_FAILED = 2
RENOVATE_REBASE_SOAKING = 3

# scripts/renderer/homelab_render.py
# C1 in docs/archive/contracts.md fixes 2 for a render refused before it writes.
# The parser exits 64 on a usage error, so 2 always means that refusal.
RENDER_OK = OK
RENDER_FAILED = FAILED
RENDER_REFUSED = 2

# scripts/renderer/shadow_diff.py
SHADOW_OK = OK
SHADOW_DIFFERENT = FAILED
SHADOW_REFUSED = 2


# The contracts a program prints


@dataclasses.dataclass(frozen=True)
class Code:
    """One row of a script's exit contract.

    `meaning` is the line a reader of the contract gets. `verdict` is the one-token name of this
    outcome for probe.py's verdict line, empty where the entry point prints none.
    """

    value: int
    const: str
    meaning: str
    verdict: str = ""


# Keyed by the entry point's path relative to the repo root — the name every doc, skill and
# caller uses. Ordered by code so the rendered table reads in one direction.
CONTRACTS: dict[str, tuple[Code, ...]] = {
    "scripts/deploy_tools/land.sh": (
        Code(
            LAND_SETTLED,
            "LAND_SETTLED",
            "deployed and settled, or nothing to deploy.",
        ),
        Code(
            LAND_FAILED,
            "LAND_FAILED",
            "CI red or unproven, a change needing a hand, a tag no k8s entry declares, "
            "a held or failed promotion, a failed health gate, or a PR closed, conflicting or with red CI.",
        ),
        Code(LAND_BAD_ARGS, "LAND_BAD_ARGS", "the command line is wrong."),
        Code(
            LAND_GAVE_UP,
            "LAND_GAVE_UP",
            "gave up waiting — a budget elapsed, no promotion covered the merge in time, "
            "the health gate could not grade, "
            "or no host package containing the merge is published, "
            "or another landing of the PR is live, so no landing started.",
        ),
        Code(
            LAND_NEEDS_APPROVAL,
            "LAND_NEEDS_APPROVAL",
            "the landing policy needs the operator's approval of the head, and nothing merged.",
        ),
    ),
    "scripts/diagnostics/probe.py": (
        Code(
            PROBE_OK,
            "PROBE_OK",
            "the probe read its source and observed nothing wrong.",
            verdict="ok",
        ),
        Code(
            PROBE_FAILED,
            "PROBE_FAILED",
            "the probe read its source and observed a bad verdict.",
            verdict="fail",
        ),
        Code(
            PROBE_NOT_APPLICABLE,
            "PROBE_NOT_APPLICABLE",
            "`health`: the tag names nothing to check, so a deploy gate skips it.",
            verdict="skip",
        ),
        Code(
            PROBE_ROLLING,
            "PROBE_ROLLING",
            "`health`: a workload's rollout has not finished, and nothing else is wrong.",
            verdict="rolling",
        ),
        Code(
            PROBE_USAGE_ERROR,
            "PROBE_USAGE_ERROR",
            "an argument the probe cannot act on, so it read nothing.",
        ),
        Code(
            PROBE_UNREADABLE,
            "PROBE_UNREADABLE",
            "the probe could not read its source, so it observed nothing.",
            verdict="unreadable",
        ),
    ),
}


def contract(entry_point: str) -> tuple[Code, ...]:
    """`CONTRACTS[entry_point]`, or an empty tuple for an entry point that declares none."""
    return CONTRACTS.get(entry_point, ())
