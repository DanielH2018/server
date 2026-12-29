"""The workflow-row table: census rows over the GitHub Actions workflows and actions.

`test_census_rows_workflows.py` runs every row here and in the `_*_workflow_rows.py`
modules. The rows below read a workflow as text; a row that reads one step or job property
parses it with `judge`, and proves its red half on the real file with one property broken,
built by `mutant`.
"""

import copy
import json
import re
from collections.abc import Callable
from functools import cache
from pathlib import Path

import yaml
from _helpers import REPO
from _row_table import Census, Offence, Subject, lines_matching, tracked
from lib import yaml_fast
from lib.json_types import as_object

PROMOTE = ".github/workflows/promote.yml"
CI = ".github/workflows/ci.yml"
SETUP_ACTION = ".github/actions/setup/action.yml"
# The line a step runs before it calls `retry`, which defines the function.
LOAD_RETRY = 'eval "$RETRY_FUNCTIONS"'
_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)

Workflow = dict
Judge = Callable[[Workflow], list[str]]


@cache
def _parse(text: str) -> Workflow:
    return as_object(yaml_fast.safe_load(text) or {}, "workflow")


def parsed(subject: Subject) -> Workflow:
    """`subject` parsed, shared between rows: a judge reads it and never mutates it."""
    return _parse(subject.text)


def load(rel: str | Path) -> Workflow:
    """A tracked workflow or action, parsed into a copy the caller owns."""
    return copy.deepcopy(_parse((REPO / rel).read_text(encoding="utf-8")))


def judge(rule: Judge) -> Offence:
    """An offence that runs `rule` on the parsed document: one line per broken property."""
    return lambda subject: rule(parsed(subject))


class Mutant(Subject):
    """A tracked workflow with one property broken by `mutate`, for a row's `red` half.

    Its `rel` names the source and the case, so a red that passes says which case. Reading
    its text raises when `mutate` changed nothing, since an unchanged file proves nothing.
    """

    def __init__(self, source: str, case: str, mutate: Callable[[Workflow], object]):
        super().__init__(f"{source} [{case}]")
        self._source = source
        self._mutate = mutate

    @property
    def text(self) -> str:
        if self._text is None:
            doc = load(self._source)
            self._mutate(doc)
            if doc == load(self._source):
                raise AssertionError(
                    f"{self.rel}: the mutation left the file unchanged"
                )
            self._text = yaml.dump(doc, Dumper=_DUMPER, sort_keys=False)
        return self._text


def mutants(source: str, **cases: Callable[[Workflow], object]) -> tuple[Mutant, ...]:
    """One `Mutant` of `source` per case, named by its keyword with `_` read as a space."""
    return tuple(
        Mutant(source, case.replace("_", " "), mutate) for case, mutate in cases.items()
    )


def triggers(wf: Workflow) -> dict:
    # YAML 1.1 reads the bare key `on` as the boolean True.
    return wf.get("on", wf.get(True)) or {}


def jobs(wf: Workflow) -> dict[str, dict]:
    return wf.get("jobs") or {}


def steps(job: dict) -> list[dict]:
    return job.get("steps") or []


def uses(step: dict, action: str) -> bool:
    return str(step.get("uses", "")).split("@")[0] == action


def runs(step: dict) -> str:
    """A step's `run` script, or "" for a step that uses an action."""
    return str(step.get("run", ""))


def checkouts(job: dict) -> list[dict]:
    return [s for s in steps(job) if uses(s, "actions/checkout")]


def step_index(job: dict, step_id: str) -> int | None:
    return next((i for i, s in enumerate(steps(job)) if s.get("id") == step_id), None)


def index_of(job: dict, step_id: str) -> int:
    """`step_index` for a mutation, which raises when the job has no step `step_id`."""
    at = step_index(job, step_id)
    if at is None:
        raise KeyError(f"no step with id {step_id!r}")
    return at


_FROM_JSON_FALLBACK = re.compile(r"\$\{\{\s*fromJSON\(\S+ \|\| '(\[.*\])'\)\s*\}\}")


def axis_values(axis: list | str) -> list:
    """A matrix axis's values, reading `fromJSON(<output> || '<list>')` as its fallback list.

    The fallback is every leg the job can start: what a run with no plan starts.

    Raises:
        ValueError: `axis` is an expression with no fallback list.
    """
    if not isinstance(axis, str):
        return axis
    m = _FROM_JSON_FALLBACK.fullmatch(axis.strip())
    if not m:
        raise ValueError(
            f"a matrix axis read from an expression has no fallback: {axis!r}"
        )
    return json.loads(m[1])


def condition(node: dict) -> str:
    """A job's or a step's `if`, with its whitespace collapsed to single spaces."""
    return " ".join(str(node.get("if", "")).split())


_RUNS_ON = re.compile(r"^\s*runs-on:\s*(.+?)\s*$", re.MULTILINE)
_VERSIONED = re.compile(r"^[a-z]+-\d+(\.\d+)?(-[a-z]+)?$")
_TAG_MOVE = re.compile(r"\bflux tag artifact\b")
_BY_DIGEST = re.compile(r'flux tag artifact\s+"?oci://[^\s"@]+@')


DRAFT_SKIPPING = tuple(
    f".github/workflows/{name}"
    for name in (
        "flux-deletion-drill.yml",
        "render-diff.yml",
    )
)
_PR_TYPES = ["opened", "synchronize", "reopened", "ready_for_review"]
_DRAFT_ARM = "github.event.pull_request.draft != true"


def draft_skip_problems(wf: Workflow) -> list[str]:
    """What keeps a workflow from skipping a draft's pushes and running once it is ready."""
    found = []
    if (triggers(wf).get("pull_request") or {}).get("types") != _PR_TYPES:
        found.append(f"pull_request types are not {_PR_TYPES}")
    found += [
        f"job {name} runs on a draft"
        for name, job in jobs(wf).items()
        if _DRAFT_ARM not in condition(job)
    ]
    return found


def _drop_ready_type(wf: Workflow) -> None:
    triggers(wf)["pull_request"]["types"].remove("ready_for_review")


def _drop_job_if(wf: Workflow) -> None:
    for job in jobs(wf).values():
        job.pop("if")


STALL_LIMITS = {"GIT_HTTP_LOW_SPEED_LIMIT", "GIT_HTTP_LOW_SPEED_TIME"}


def hung_checkout_problems(wf: Workflow) -> list[str]:
    """What lets a checkout hang until its job's time limit."""
    found = [
        f"job {name}: a checkout has no `timeout-minutes` below the job's"
        for name, job in jobs(wf).items()
        for step in checkouts(job)
        if not step.get("timeout-minutes", 360) < job.get("timeout-minutes", 360)
    ]
    missing = STALL_LIMITS - set(wf.get("env") or {})
    if missing and any(checkouts(job) for job in jobs(wf).values()):
        found.append(f"the workflow's env lacks {', '.join(sorted(missing))}")
    return found


def _unbound_checkout(wf: Workflow) -> None:
    checkouts(wf["jobs"]["hooks"])[0].pop("timeout-minutes")


WORKFLOW_ROWS = (
    Census(
        name="workflow-checkouts-end-a-hang",
        reason=(
            "`git fetch` waits without end on a connection that goes silent. A hung checkout "
            "held a job to its time limit, which cancels the run, and `promote` skips a "
            "cancelled run, so a good merge deployed nothing (issue 13858). The two git "
            "variables fail a silent fetch, which `actions/checkout` retries; the step's "
            "`timeout-minutes` ends any other hang."
        ),
        files=lambda: tracked(".github/workflows/*.yml"),
        offence=judge(hung_checkout_problems),
        red=mutants(
            CI,
            a_checkout_with_no_limit=_unbound_checkout,
            a_workflow_with_no_stall_limit=lambda wf: wf.pop("env"),
        ),
        green=(Subject("a.yml", "jobs:\n  a:\n    steps:\n      - run: true\n"),),
        must_find=frozenset({CI, PROMOTE}),
    ),
    Census(
        name="workflow-runners-are-pinned",
        reason=(
            "`runs-on: ubuntu-latest` floats: GitHub rolls the alias with no commit here, so a "
            "`language: system` prek hook can change verdict between two runs of one SHA. A "
            "versioned label (`ubuntu-24.04`) moves only through a Renovate PR, which runs the "
            "hooks on the new image before merge (docs/adr/0018)."
        ),
        files=lambda: tracked(".github/workflows/*.yml"),
        offence=lambda s: [
            f"floating runner {label!r}"
            for label in _RUNS_ON.findall(s.text)
            if not _VERSIONED.match(label)
        ],
        red=(
            Subject("a.yml", "jobs:\n  a:\n    runs-on: ubuntu-latest\n"),
            Subject("b.yml", "jobs:\n  b:\n    runs-on: ${{ env.RUNNER }}\n"),
            Subject("c.yml", "jobs:\n  c:\n    runs-on: self-hosted\n"),
        ),
        green=(Subject("a.yml", "jobs:\n  a:\n    runs-on: ubuntu-24.04\n"),),
        must_find=frozenset(
            f".github/workflows/{name}"
            for name in ("ci.yml", "image-leg.yml", "renovate-config-canary.yml")
        ),
    ),
    Census(
        name="workflow-downloads-retry-every-error",
        reason=(
            "`curl --retry` alone retries only 408, 429 and 5xx, so a 403 from GitHub's "
            "release CDN fails the step on its first answer. That 403 turned master red in "
            "run 40160070856 with no change to the code. `--retry-all-errors` retries it, and "
            "the sha256 check after each download still refuses a wrong file. `-L` is the "
            "download shape: promote's registry probes use `-fsS` and read the status code "
            "themselves, so a 404 there is an answer and must not be retried."
        ),
        files=lambda: tracked(
            ".github/workflows/*.yml", ".github/actions/*/action.yml"
        ),
        offence=lines_matching(
            re.compile(r"\bcurl\b(?!.*--retry-all-errors).*\s-fsSL")
        ),
        red=(
            Subject("a.yml", 'run: curl --retry 3 -fsSLo "$RUNNER_TEMP/bin/sops" \\\n'),
            Subject("b.yml", "run: curl -fsSL -o /tmp/vale.tar.gz \\\n"),
        ),
        green=(
            Subject(
                "a.yml",
                "run: curl --retry 5 --retry-all-errors --retry-delay 5 -fsSLo x \\\n",
            ),
            Subject("b.yml", "  | curl --retry 3 -fsS -K - -o out -w '%{http_code}'\n"),
        ),
        must_find=frozenset(
            {".github/workflows/ci.yml", ".github/workflows/promote.yml"}
        ),
    ),
    Census(
        name="workflow-tag-moves-name-the-digest",
        reason=(
            "`decide` verifies a digest, and `prod`, `superseding`, `last-good` and `held` "
            "must land on that digest. A move by the mutable `sha-<T>` tag lands on whatever "
            "`sha-<T>` names at the moment of the move, which nothing re-checks against the "
            "verified digest (#8223). `oci://<repo>@<digest>` names the bytes decide verified."
        ),
        files=lambda: tracked(".github/workflows/*.yml"),
        offence=lambda s: [
            f"line {n}: {line.strip()}"
            for n, line in enumerate(s.text.splitlines(), 1)
            if _TAG_MOVE.search(line) and not _BY_DIGEST.search(line)
        ],
        count=lambda s: len(_TAG_MOVE.findall(s.text)),
        min_matches=10,
        red=(
            Subject(
                "a.yml",
                'run: flux tag artifact "oci://$repo:sha-$TARGET" --tag prod\n',
            ),
            Subject(
                "b.yml",
                "run: flux tag artifact oci://ghcr.io/x/y:sha-abc --tag held\n",
            ),
            Subject("c.yml", 'run: flux tag artifact "$artifact" --tag prod\n'),
            Subject(
                "d.yml", "run: |\n  flux tag artifact \\\n    oci://x@y --tag prod\n"
            ),
        ),
        green=(
            Subject(
                "a.yml",
                'run: flux tag artifact "oci://$repo@$DIGEST" --tag prod\n',
            ),
        ),
        must_find=frozenset({".github/workflows/promote.yml"}),
    ),
    Census(
        name="pr-workflows-skip-draft-pushes",
        reason=(
            "Each workflow beside ci.yml triggered on every push to a draft, about three runs "
            "a merge. A job-level draft skip takes no runner and reads as a pass, which merges "
            "nothing because GitHub refuses a draft. Without `ready_for_review` in `types`, "
            "marking the PR ready starts no run: a required context would read only the draft "
            "head's skip, and an advisory one would never run on the ready head."
        ),
        files=lambda: tracked(*DRAFT_SKIPPING),
        offence=judge(draft_skip_problems),
        red=tuple(
            m
            for rel in DRAFT_SKIPPING
            for m in mutants(
                rel, no_ready_type=_drop_ready_type, no_job_if=_drop_job_if
            )
        ),
        green=tuple(Subject(rel) for rel in DRAFT_SKIPPING),
        must_find=frozenset(DRAFT_SKIPPING),
    ),
)
