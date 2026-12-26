"""File each finding a review left unresolved, and name the issues in the PR body.

Each finding in `record.remaining` already carries the title, file, line, severity and detail
that `findings.py open` takes, so the step runs here with no session. A `security` finding
is never filed (`review_record.is_held`): the repo is public.

`findings.py` runs from `SOURCE_ROOT`, the tree the pipeline itself runs from, so another
repo's batch files into that repo's register with this repo's tool.

A batch run as the agent user files nothing. The session that coordinates the batch files what
the PR comment lists.
"""

import re
from collections.abc import Sequence

from dev.fanout_lib.review.batch_run import SOURCE_ROOT, BatchRun
from dev.fanout_lib.review.review_record import is_held

FINDINGS = SOURCE_ROOT / "scripts" / "dev" / "findings.py"
# `findings.py open` prints `#<n> created  <url>`, or `#<n> <outcome>…` for an issue it matched.
FILED = re.compile(r"^#(\d+) ", re.MULTILINE)
# A review grades `critical`; the register's top severity is `high`.
SEVERITY = {"critical": "high", "high": "high", "medium": "medium", "low": "low"}


def open_argv(finding: dict, repo: str, body_file: str) -> list[str]:
    """The `findings.py open` call that files `finding` in `repo`'s register."""
    argv = [
        "uv", "run", "--project", str(SOURCE_ROOT), "python", str(FINDINGS), "open",
        "--repo", repo, "--review-leftover", "--kind", "gap", "--source", "session",
        "--title", str(finding.get("title") or "Unnamed review finding"),
        "--severity", SEVERITY.get(str(finding.get("severity")), "medium"),
        "--body-file", body_file,
    ]  # fmt: skip
    path, line = finding.get("file"), finding.get("line")
    if path:
        argv += ["--file", f"{path}:{line}" if line else str(path)]
    return argv


def body(finding: dict, pr: str) -> str:
    """The issue body: the reviewer's detail and the PR that left it."""
    detail = str(finding.get("detail") or "").strip()
    return f"{detail}\n\nLeft unresolved by the fan-out review of {pr}.\n"


def with_filed(pr_body: str, numbers: Sequence[int]) -> str:
    """`pr_body` with one `Filed for later: #N` line per number it does not already name."""
    lines = [
        f"Filed for later: #{n}"
        for n in numbers
        if f"Filed for later: #{n}" not in pr_body
    ]
    return pr_body.rstrip() + "\n\n" + "\n".join(lines) + "\n" if lines else pr_body


def file_leftovers(pipe: BatchRun) -> None:
    """File every public finding in `record.remaining`, and name each issue in the PR body.

    A finding whose `findings.py open` call prints no issue number is skipped; the PR comment
    still lists it.
    """
    if pipe.target.account.prefix:
        return
    record = pipe.record
    numbers = []
    pipe.state_dir.mkdir(parents=True, exist_ok=True)
    for i, finding in enumerate(f for f in record.remaining if not is_held(f)):
        path = pipe.state_dir / f"{pipe.batch}-leftover-{i}.md"
        path.write_text(body(finding, record.pr))
        opened = pipe.run(open_argv(finding, pipe.target.repo, str(path)), None)
        filed = FILED.search(opened.stdout)
        if filed:
            numbers.append(int(filed.group(1)))
    if numbers:
        repo = pipe.target.repo
        view = [
            "gh",
            "pr",
            "view",
            record.pr,
            "-R",
            repo,
            "--json",
            "body",
            "-q",
            ".body",
        ]
        current = pipe.run(view, None)
        if current.returncode == 0:
            edit = ["gh", "pr", "edit", record.pr, "-R", repo, "--body-file", "-"]
            pipe.run(edit, with_filed(current.stdout, numbers))
