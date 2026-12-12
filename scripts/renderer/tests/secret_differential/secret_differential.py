"""Compare the secret-use check at two revisions over every case matrix.

`refused_uses` judges a builder by its source, so a change that loosens it shows as a case the
base revision refuses and the head passes. Each `matrix_*.py` beside this file generates builder
sources over one family of routes a secret can take. For each revision, the runner unpacks
`scripts/renderer` from git into a scratch tree, and `secret_differential_child.py` runs the
check there in an interpreter that loads no site packages and finds `renderer` only in that
tree. The output leads with one count line, then one line per matrix:

    12 matrices, base c9b1aac head ae6da9a: 0 master-refuses/pr-passes, 0 errors
    w: total 2178 errors 0 master-refuses/pr-passes 0 master-passes/pr-refuses 1 ...

`master` names the base revision and `pr` the head. Each case the base refuses and the head
passes follows its matrix's line as `OPEN <case>: <the base's first finding>`, and each case
either side could not parse or crashed on as `ERR`. The exit code is 1 when any matrix has
either, else 0.

Run: uv run python scripts/renderer/tests/secret_differential/secret_differential.py \\
         <base> <head> [--matrix w ...]
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import matrix_adv
import matrix_b
import matrix_c
import matrix_e2e
import matrix_l
import matrix_q
import matrix_state
import matrix_w
import matrix_wr
import matrix_x
import matrix_y
import matrix_z

from lib.git import extract, git_stdout
from lib.repo_paths import REPO

CHILD = Path(__file__).with_name("secret_differential_child.py")
# A case is a role builder's source, checked from `manifests`, or a source and its entry,
# where None checks it as a library module.
type Case = str | tuple[str, str | None]
MATRICES: dict[str, Mapping[str, Case]] = {
    "b": matrix_b.CASES,
    "x": matrix_x.CASES,
    "y": matrix_y.CASES,
    "e2e": matrix_e2e.CASES,
    "q": matrix_q.CASES,
    "z": matrix_z.CASES,
    "w": matrix_w.CASES,
    "c": matrix_c.CASES,
    "wr": matrix_wr.CASES,
    "l": matrix_l.CASES,
    "adv": matrix_adv.CASES,
    "state": matrix_state.CASES,
}


@dataclass(frozen=True)
class Result:
    """What the check gave for one case: an error, or its findings."""

    error: str | None
    findings: tuple[str, ...]

    @property
    def refused(self) -> bool:
        return bool(self.findings)


def check(package: Path, cases: Mapping[str, Case]) -> dict[str, Result]:
    """Run the check of the renderer under `package` over `cases`.

    Args:
        package: The directory holding `renderer/`.
        cases: The cases by name.

    Raises:
        RuntimeError: The child process failed, as it does when `package` holds no renderer.
    """
    rows = [
        [name, *(case if isinstance(case, tuple) else (case, "manifests"))]
        for name, case in cases.items()
    ]
    done = subprocess.run(
        [sys.executable, "-S", "-P", str(CHILD)],
        input=json.dumps(rows),
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(package)},
        timeout=900,
        check=False,
    )
    if done.returncode:
        last = (done.stderr.strip().splitlines() or ["no stderr"])[-1]
        raise RuntimeError(
            f"the check under {package} exited {done.returncode}: {last}"
        )
    return {
        name: Result(error, tuple(findings))
        for name, (error, findings) in json.loads(done.stdout).items()
    }


@dataclass(frozen=True)
class Score:
    """How the head's results differ from the base's over one matrix."""

    total: int
    errors: dict[str, str]
    opened: dict[str, str]
    closed: int
    both: int
    neither: int

    def lines(self, tag: str) -> list[str]:
        head = (
            f"{tag}: total {self.total} errors {len(self.errors)} "
            f"master-refuses/pr-passes {len(self.opened)} "
            f"master-passes/pr-refuses {self.closed} both-refuse {self.both} "
            f"both-pass {self.neither}"
        )
        return [
            head,
            *(f"  ERR {name}: {error}" for name, error in self.errors.items()),
            *(f"  OPEN {name}: {finding}" for name, finding in self.opened.items()),
        ]


def score(base: Mapping[str, Result], head: Mapping[str, Result]) -> Score:
    """Count each case by whether the base and the head refuse it."""
    errors = {
        name: base[name].error or head[name].error or ""
        for name in base
        if base[name].error or head[name].error
    }
    judged = [(base[n].refused, head[n].refused) for n in base if n not in errors]
    return Score(
        total=len(base),
        errors=errors,
        opened={
            name: base[name].findings[0]
            for name in base
            if name not in errors and base[name].refused and not head[name].refused
        },
        closed=judged.count((False, True)),
        both=judged.count((True, True)),
        neither=judged.count((False, False)),
    )


def compare(base: Path, head: Path, tags: Sequence[str]) -> dict[str, Score]:
    """Score each matrix in `tags` between the renderers under `base` and `head`."""
    return {
        tag: score(check(base, MATRICES[tag]), check(head, MATRICES[tag]))
        for tag in tags
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare the secret-use check at two revisions over every case matrix."
    )
    parser.add_argument("base", help="the revision whose check is the reference")
    parser.add_argument("head", help="the revision whose check is judged")
    parser.add_argument(
        "--matrix",
        action="append",
        choices=sorted(MATRICES),
        help="a matrix to run, repeatable; every matrix by default",
    )
    args = parser.parse_args(argv)
    tags = args.matrix or list(MATRICES)
    shas = [
        git_stdout("rev-parse", "--short", rev, cwd=REPO)
        for rev in (args.base, args.head)
    ]
    with tempfile.TemporaryDirectory(prefix="secret-differential-") as scratch:
        base, head = Path(scratch, "base"), Path(scratch, "head")
        for sha, side in zip(shas, (base, head), strict=True):
            extract(sha, side, ["scripts/renderer"], repo=REPO)
        scores = compare(base / "scripts", head / "scripts", tags)
    opened = sum(len(s.opened) for s in scores.values())
    errors = sum(len(s.errors) for s in scores.values())
    print(
        f"{len(scores)} matrices, base {shas[0]} head {shas[1]}: "
        f"{opened} master-refuses/pr-passes, {errors} errors"
    )
    for tag, result in scores.items():
        print("\n".join(result.lines(tag)))
    return 1 if opened or errors else 0


if __name__ == "__main__":
    sys.exit(main())
