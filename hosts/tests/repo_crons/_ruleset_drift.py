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

from _host_packages import installed_check_list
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


REPO = "DanielH2018/server"
DOTFILES = "DanielH2018/dotfiles"
GATE = 20912512
FENCE = 24517167
FENCE_EXCLUDE = ["refs/heads/master", "refs/heads/worktree-claude+**"]
# Each ruleset as GitHub holds it. A bypass actor is `<actor_type>:<actor_id>:<bypass_mode>`, as
# the role defaults name it.
RULESETS = {
    GATE: {
        "repo": REPO,
        "target": "branch",
        "include": ["refs/heads/master"],
        "rules": ["required_status_checks", "required_signatures", "pull_request"],
        "bypass": [],
    },
    17358590: {
        "repo": REPO,
        "target": "branch",
        "include": ["~ALL"],
        "exclude": ["refs/heads/renovate/**", "refs/heads/worktree-claude+**"],
        "rules": ["deletion", "non_fast_forward"],
        "bypass": ["RepositoryRole:5:always"],
    },
    FENCE: {
        "repo": REPO,
        "target": "branch",
        "include": ["~ALL"],
        "exclude": FENCE_EXCLUDE,
        "rules": ["creation", "update", "deletion"],
        "bypass": ["RepositoryRole:5:always", "Integration:2740:always"],
    },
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


def ruleset(ruleset_id, **overrides):
    """One ruleset in the shape the live endpoint returns to an admin token, as a dict.

    `overrides` replaces top-level keys. `bypass_actors=None` is the anonymous shape.
    """
    live = RULESETS[ruleset_id]
    return {
        "id": ruleset_id,
        "target": live["target"],
        "source_type": "Repository",
        "source": live["repo"],
        "enforcement": "active",
        "conditions": {
            "ref_name": {
                "include": live["include"],
                "exclude": live.get("exclude", []),
            }
        },
        "rules": [{"type": rule} for rule in live["rules"]],
        "bypass_actors": [
            {"actor_type": kind, "actor_id": int(actor_id), "bypass_mode": mode}
            for kind, actor_id, mode in (actor.split(":") for actor in live["bypass"])
        ],
        **overrides,
    }


def merge_gate(contexts=DECLARED, approvals=0, pins=None):
    """The merge gate's ruleset, with the parameters its rules carry.

    `pins` maps a context to the app it is pinned to, and `None` leaves it unpinned, as GitHub
    returns it; every other context is pinned to GitHub Actions.
    """
    parameters = {
        "required_status_checks": {
            "required_status_checks": [_required_check(c, pins or {}) for c in contexts]
        },
        "pull_request": {"required_approving_review_count": approvals},
    }
    return ruleset(
        GATE,
        rules=[
            {"type": rule, "parameters": parameters[rule]}
            if rule in parameters
            else {"type": rule}
            for rule in RULESETS[GATE]["rules"]
        ],
    )


# `repos/{owner}/{repo}` as it answers a token, trimmed to the one field the script reads.
PUBLIC_REPO = json.dumps({"full_name": REPO, "visibility": "public"})
PUBLIC_DOTFILES = json.dumps({"full_name": DOTFILES, "visibility": "public"})
FORK_APPROVAL = "all_external_contributors"
FORK_APPROVAL_BODY = json.dumps({"approval_policy": FORK_APPROVAL})


def _logins(**roles):
    return [{"login": login, "role_name": role} for login, role in roles.items()]


# The six settings reads of each repo, keyed by the path under `repos/{owner}/{repo}/`.
SETTINGS = {
    REPO: {
        "collaborators": _logins(owner="admin", agent="write"),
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
        "collaborators": _logins(owner="admin", helper="write", agent="write"),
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


def run(
    tmp_path,
    rulesets=None,
    curl_rc=0,
    repo_body=PUBLIC_REPO,
    dotfiles_body=PUBLIC_DOTFILES,
    fork_approval_body=FORK_APPROVAL_BODY,
    fork_approval_rc=0,
    setting_bodies=None,
):
    """Render the script, stub curl + the check lib, run it. Returns (exit_code, status, message).

    `status` and `message` come from the `status=<up|down> <message>` line the script logs, the
    last one if it logs several.

    `rulesets` maps a ruleset's id to the dict that replaces its clean one, and `setting_bodies`
    maps a `(repo, path)` in `SETTINGS` to the body that replaces its clean one. `repo_body`
    answers the repo read that precedes them all, and `dotfiles_body` the dotfiles repo's.
    `fork_approval_body` answers the read of the fork approval policy, and `fork_approval_rc` is
    that one read's exit code. Each defaults to a clean body, so a case reads the verdict of the
    arm it is about.
    Every value the template reads comes from the inventory and
    the role's own defaults, which the shared accessor resolves.
    """
    bodies = {
        **{ruleset_id: ruleset(ruleset_id) for ruleset_id in RULESETS},
        GATE: merge_gate(),
        **(rulesets or {}),
    }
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
            'case "${@: -1}" in\n'
            + "".join(
                f"  */rulesets/{ruleset_id}) printf '%s' {shlex.quote(json.dumps(body))} ;;\n"
                for ruleset_id, body in bodies.items()
            )
            + "".join(
                f"  */repos/{repo}/{path}) printf '%s' {shlex.quote(answer)} ;;\n"
                for (repo, path), answer in settings.items()
            )
            + f"  */repos/{REPO}) printf '%s' {json.dumps(repo_body)} ;;\n"
            f"  */repos/{DOTFILES}) printf '%s' {json.dumps(dotfiles_body)} ;;\n"
            f"  */fork-pr-contributor-approval) printf '%s' {json.dumps(fork_approval_body)}; exit {fork_approval_rc} ;;\n"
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
        "CHECK_LIST": installed_check_list(tmp_path),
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
