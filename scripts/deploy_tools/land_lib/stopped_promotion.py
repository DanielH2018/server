"""Whether the merge's promotion stopped at its CI wait, on a commit whose CI has passed since.

`promote` starts once, on the push, and its `contexts` job waits for that commit's CI. CI that
goes red, and then green on a re-run, or that takes longer than the wait, leaves a green commit
no run promotes. The next merge promotes it, or a dispatch does.
"""

from deploy_tools.land_lib import gh_read
from deploy_tools.land_lib.landing import Landing
from deploy_tools.land_lib.outcome import say
from lib.json_types import as_list, object_or_empty

RUNS = (
    "repos/{owner}/{repo}/actions/workflows/promote.yml/runs?branch=master&per_page=1"
)
JOBS = "repos/{{owner}}/{{repo}}/actions/runs/{run}/jobs?per_page=100"
# The name of the step in promote.yml, which test_land_stopped_promotion.py holds to it.
CI_WAIT_STEP = "Refuse a commit whose CI does not go green"


def stopped(ln: Landing) -> bool:
    """Whether nothing promotes the merge commit until the next merge or a dispatch.

    Only the newest run is read, because a run of any later commit promotes the merge commit too.
    A read that fails answers False, and the landing then waits on the promotion as usual.
    """
    sha = ln.merge_sha
    try:
        newest = object_or_empty(
            ln.read(
                lambda: ln.tools.gh_json(
                    "api",
                    RUNS,
                    "--jq",
                    ".workflow_runs[0] | {id, conclusion, head_sha}",
                ),
                "the newest promote run",
            )
        )
        head = str(newest.get("head_sha") or "")
        if newest.get("conclusion") != "failure" or not head:
            return False
        if ln.git("merge-base", "--is-ancestor", sha, head).returncode:
            return False
        failed = ln.read(
            lambda: ln.tools.gh_json(
                "api",
                JOBS.format(run=newest.get("id")),
                "--jq",
                '[.jobs[].steps[] | select(.conclusion == "failure") | .name]',
            ),
            "the failed steps of the newest promote run",
        )
        return CI_WAIT_STEP in as_list(failed, "failed steps") and (
            ln.tools.ci_passed(sha) is True
        )
    except (gh_read.GhReadFailed, ValueError) as exc:
        say(f"could not read whether promote stopped before {sha[:12]} ({exc})")
        return False
