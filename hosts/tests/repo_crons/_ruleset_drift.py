"""The harness every github-ruleset-drift.sh test drives: a rendered script, a stubbed GitHub.

Only two things in the script are repointed: the check library it sources, and `curl`, which a
stub on PATH shadows to serve one canned body per ruleset id. The verdict is read back from the
status line the script writes to stderr, which `run` records in `stderr.out`. The fixtures are
the live bodies `gh api repos/DanielH2018/server/rulesets/<id>` returned, less the links, node id
and timestamps, so a case edits a real shape rather than a hand-built one.
"""

import json
import os
import re
import shlex
import subprocess

from _shell_render import render_shell_script
from lib.proc_testing import fake_bin, path_with, write_exec
from lib.repo_paths import REPO as REPO_ROOT

TEMPLATE = ("components", "github-checks", "github-ruleset-drift.sh.j2")
CHECK_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
# Sources the role's copy of the check library so the textfile lands in TEXTFILE_DIR under tmp_path,
# never on the host.
REAL_CHECK_LIB = REPO_ROOT / "hosts/components/check-lib/files/homelab-check-lib.sh"
CRON_PATH_LINE = "export PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# A literal, not read from defaults: a fixture that moves with the thing under test would pass
# whatever the comparison did.
DECLARED = [
    "prek (lint + validate + tests + secrets)",
    "renovate config validator",
    "flux-deletion-drill",
]

# `reachout_verdict` is stubbed to the WAN-reachable answer: every case means the source refused, so
# the tile must page.
CHECK_LIB_STUB = f"""\
. {REAL_CHECK_LIB}
reachout_verdict() {{ REACHOUT_STATUS=down; REACHOUT_NOTE=""; }}
"""


# The GitHub Actions app, which every required context is pinned to. A literal for the same reason.
ACTIONS_APP_ID = 15368


def _required_check(context, pins):
    """One required context, pinned to `pins[context]`; a `None` pin leaves the key out."""
    app = pins.get(context, ACTIONS_APP_ID)
    return (
        {"context": context}
        if app is None
        else {"context": context, "integration_id": app}
    )


def ruleset_body(
    contexts,
    enforcement="active",
    bypass_actors=(),
    approvals: int | None = 0,
    pins=None,
    **overrides,
):
    """A ruleset payload in the shape the live endpoint returns to an admin token.

    `bypass_actors=None` is the anonymous shape, where GitHub returns null for the list.
    `approvals=None` leaves out the pull_request rule. `pins` maps a context to the app it is
    pinned to, and `None` leaves it unpinned, as GitHub returns it; every other context is pinned
    to GitHub Actions. `overrides` replaces top-level keys.
    """
    rules = [
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {
                "required_status_checks": [
                    _required_check(c, pins or {}) for c in contexts
                ]
            },
        },
    ]
    if approvals is not None:
        rules.append(
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": approvals,
                    "dismiss_stale_reviews_on_push": False,
                    "require_code_owner_review": False,
                    "require_last_push_approval": False,
                    "required_review_thread_resolution": False,
                    "allowed_merge_methods": ["merge", "squash", "rebase"],
                },
            }
        )
    return json.dumps(
        {
            "id": 20912512,
            "target": "branch",
            "conditions": {
                "ref_name": {"include": ["refs/heads/master"], "exclude": []}
            },
            "enforcement": enforcement,
            "bypass_actors": None if bypass_actors is None else list(bypass_actors),
            "rules": rules,
            **overrides,
        }
    )


REPO = "DanielH2018/server"
DOTFILES = "DanielH2018/dotfiles"
# `repos/{owner}/{repo}` as it answers a token, trimmed to the one field the script reads.
PUBLIC_REPO = json.dumps({"full_name": REPO, "visibility": "public"})
BRANCH_RULESET_ID = 17358590
RENOVATE_EXCLUDE = "refs/heads/renovate/**"


def branch_ruleset_body(exclude=(RENOVATE_EXCLUDE,), enforcement="active"):
    """The branch-protection ruleset, in the shape the live endpoint returns."""
    return json.dumps(
        {
            "id": BRANCH_RULESET_ID,
            "name": "Default",
            "enforcement": enforcement,
            "conditions": {"ref_name": {"include": ["~ALL"], "exclude": list(exclude)}},
            "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}],
        }
    )


FENCE_RULESET_ID = 24517167
FENCE_EXCLUDE = ["refs/heads/master", "refs/heads/worktree-claude+**"]


def fence_ruleset(**overrides):
    """The agent branch fence as the live endpoint returns it, as a dict.

    Master is among the exclusions, so that the agent's account can merge a PR.
    """
    body = {
        "id": FENCE_RULESET_ID,
        "name": "agent branch fence",
        "target": "branch",
        "source_type": "Repository",
        "source": "DanielH2018/server",
        "enforcement": "active",
        "conditions": {"ref_name": {"exclude": FENCE_EXCLUDE, "include": ["~ALL"]}},
        "rules": [{"type": "creation"}, {"type": "update"}, {"type": "deletion"}],
        "bypass_actors": [
            {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"},
            {"actor_id": 2740, "actor_type": "Integration", "bypass_mode": "always"},
        ],
        "current_user_can_bypass": "always",
    }
    body.update(overrides)
    return body


PUBLIC_DOTFILES = json.dumps({"full_name": DOTFILES, "visibility": "public"})
FORK_APPROVAL = "all_external_contributors"
FORK_APPROVAL_BODY = json.dumps({"approval_policy": FORK_APPROVAL})


def _logins(**roles):
    return [{"login": login, "role_name": role} for login, role in roles.items()]


# The six settings reads of each repo, keyed by the path under `repos/{owner}/{repo}/`.
SETTINGS = {
    REPO: {
        "collaborators": _logins(DanielH2018="admin", claudemachineacct1="write"),
        "keys": [],
        "hooks": [],
        "actions/permissions": {
            "enabled": True,
            "allowed_actions": "selected",
            "sha_pinning_required": True,
        },
        "actions/permissions/workflow": {"default_workflow_permissions": "read"},
        "actions/secrets": {
            "total_count": 2,
            "secrets": [{"name": "PROMOTE_TOKEN"}, {"name": "DEPLOY_DISCORD_WEBHOOK"}],
        },
    },
    DOTFILES: {
        "collaborators": _logins(
            DanielH2018="admin", hunterna2="write", claudemachineacct1="write"
        ),
        "keys": [],
        "hooks": [],
        "actions/permissions": {
            "enabled": True,
            "allowed_actions": "all",
            "sha_pinning_required": False,
        },
        "actions/permissions/workflow": {"default_workflow_permissions": "read"},
        "actions/secrets": {"total_count": 0, "secrets": []},
    },
}


# A bypass actor is `<actor_type>:<actor_id>:<bypass_mode>`, as the role defaults name it.
RESTRICTIONS = {
    27167149: {
        "repo": REPO,
        "target": "branch",
        "include": ["refs/heads/master"],
        "rules": ["update", "deletion", "non_fast_forward"],
        "bypass": ["RepositoryRole:5:always", "Integration:2740:always"],
    },
    27167230: {
        "repo": DOTFILES,
        "target": "branch",
        "include": ["refs/heads/main"],
        "rules": ["update"],
        "bypass": ["RepositoryRole:5:always"],
    },
    27167303: {
        "repo": DOTFILES,
        "target": "tag",
        "include": ["~ALL"],
        "rules": ["deletion", "creation", "update"],
        "bypass": ["RepositoryRole:5:always"],
    },
}


def restriction_ruleset(ruleset_id, **overrides):
    """One update restriction in the live endpoint's shape, as a dict."""
    live = RESTRICTIONS[ruleset_id]
    body = {
        "id": ruleset_id,
        "target": live["target"],
        "source_type": "Repository",
        "source": live["repo"],
        "enforcement": "active",
        "conditions": {"ref_name": {"exclude": [], "include": live["include"]}},
        "rules": [{"type": rule} for rule in live["rules"]],
        "bypass_actors": [
            {"actor_type": kind, "actor_id": int(actor_id), "bypass_mode": mode}
            for kind, actor_id, mode in (actor.split(":") for actor in live["bypass"])
        ],
    }
    body.update(overrides)
    return body


def run(
    tmp_path,
    curl_body=None,
    curl_rc=0,
    branch_body=None,
    fence_body=None,
    repo_body=PUBLIC_REPO,
    restriction_bodies=None,
    dotfiles_body=PUBLIC_DOTFILES,
    fork_approval_body=FORK_APPROVAL_BODY,
    fork_approval_rc=0,
    setting_bodies=None,
):
    """Render the script, stub curl + the check lib, run it. Returns (exit_code, status, message).

    `status` and `message` come from the `status=<up|down> <message>` line the script logs, the
    last one if it logs several.

    `curl_body` answers the merge-gate ruleset fetch, and `branch_body` and `fence_body` the other
    two. `repo_body` answers the repo read that precedes them all, and `dotfiles_body` the
    dotfiles repo's. `fork_approval_body` answers the read of the fork approval policy, and
    `fork_approval_rc` is that one read's exit code.
    `restriction_bodies` maps an update restriction's id to the body that replaces its clean
    one, and `setting_bodies` does the same for a `(repo, path)` in `SETTINGS`. Each defaults to a clean body, so a case reads the verdict of the arm it is about.
    Every value the template reads comes from the inventory and
    the role's own defaults, which the shared accessor resolves.
    """
    if branch_body is None:
        branch_body = branch_ruleset_body()
    if fence_body is None:
        fence_body = json.dumps(fence_ruleset())
    restrictions = {
        ruleset_id: json.dumps(restriction_ruleset(ruleset_id))
        for ruleset_id in RESTRICTIONS
    }
    restrictions.update(restriction_bodies or {})
    settings = {
        (repo, path): json.dumps(answer)
        for repo, answers in SETTINGS.items()
        for path, answer in answers.items()
    }
    settings.update(setting_bodies or {})
    body = render_shell_script(*TEMPLATE)

    assert CHECK_LIB in body, "the script no longer sources homelab-check-lib.sh"
    check_lib = tmp_path / "homelab-check-lib.sh"
    check_lib.write_text(CHECK_LIB_STUB)
    body = body.replace(CHECK_LIB, str(check_lib))

    # The script resets PATH for cron, which would drop the stub dir this harness puts in the
    # environment — so prepend it inside that same line. Asserted rather than best-effort: if the
    # reset moves or changes shape, every case below would silently take the curl-failure branch
    # and still "pass" the DOWN assertions, which is precisely the inert-check shape these tests
    # exist to rule out.
    binstub = tmp_path / "bin"
    binstub.mkdir(parents=True, exist_ok=True)
    assert CRON_PATH_LINE in body, (
        "the cron PATH reset changed shape — this harness prepends its stub dir to that exact "
        "line, and without it the curl stub is never reached"
    )
    body = body.replace(
        CRON_PATH_LINE, f"export PATH={binstub}:/usr/local/bin:/usr/bin:/bin"
    )

    script = write_exec(tmp_path / "github-ruleset-drift.sh", body)

    # `-sf` makes the real curl exit non-zero on an HTTP error, so a transport failure and a 404
    # both arrive as a non-zero rc.
    fake_bin(
        binstub,
        curl=(
            "#!/usr/bin/env bash\n"
            f'case "${{@: -1}}" in\n'
            f"  */rulesets/{BRANCH_RULESET_ID}) printf '%s' {json.dumps(branch_body)} ;;\n"
            f"  */rulesets/{FENCE_RULESET_ID}) printf '%s' {json.dumps(fence_body)} ;;\n"
            + "".join(
                f"  */rulesets/{ruleset_id}) printf '%s' {json.dumps(restriction)} ;;\n"
                for ruleset_id, restriction in restrictions.items()
            )
            + "".join(
                f"  */repos/{repo}/{path}) printf '%s' {shlex.quote(answer)} ;;\n"
                for (repo, path), answer in settings.items()
            )
            + f"  */repos/{REPO}) printf '%s' {json.dumps(repo_body)} ;;\n"
            f"  */repos/{DOTFILES}) printf '%s' {json.dumps(dotfiles_body)} ;;\n"
            f"  */fork-pr-contributor-approval) printf '%s' {json.dumps(fork_approval_body)}; exit {fork_approval_rc} ;;\n"
            f"  *) printf '%s' {json.dumps(curl_body or '')} ;;\n"
            "esac\n"
            f"exit {curl_rc}\n"
        ),
    )

    # Without this stub a unit test reaches a live credential: the real sudo is passwordless and gh
    # is logged in here.
    fake_bin(binstub, sudo="#!/usr/bin/env bash\nexit 1\n")

    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "PATH": path_with(binstub),
        "TEXTFILE_DIR": str(textfile_dir),
    }
    proc = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, timeout=60
    )
    (tmp_path / "stderr.out").write_text(proc.stderr)
    verdicts = (
        re.fullmatch(r"status=(up|down) (.*)", line)
        for line in proc.stderr.splitlines()
    )
    last = [m for m in verdicts if m][-1:]
    assert last, f"the script logged no status=<up|down> verdict; stderr: {proc.stderr}"
    return proc.returncode, last[0].group(1), last[0].group(2).strip()


def textfile_series(tmp_path, check):
    """The `homelab_check_*` samples a run left in the case's textfile directory, by metric."""
    lines = (tmp_path / "textfile" / f"{check}.prom").read_text().splitlines()
    samples = (line.rsplit(" ", 1) for line in lines if not line.startswith("#"))
    return {name.split("{")[0]: value for name, value in samples}
