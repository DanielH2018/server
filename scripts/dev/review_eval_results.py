"""Keep `claude code-review eval` results in a host path that outlives the worktree that ran them.

`code-review eval run` writes each run under `.claude/code-review/eval/results/` in the checkout it
runs in, and git ignores that folder. Archiving the session removes the worktree and its results.
This script copies them to `~/.local/state/code-review-eval/results/` and back:

    uv run python scripts/dev/review_eval_results.py save      # after every run or label
    uv run python scripts/dev/review_eval_results.py restore   # before show --compare or --history
    uv run python scripts/dev/review_eval_results.py list      # the runs the host path holds

`save` and `restore` copy every file the other side lacks or holds an older copy of, and delete
nothing. A run that `eval run --continue` or `eval label` changed after an earlier save is
therefore saved again in full. `code-review eval` has no flag for its results folder, only
`--eval-dir` for the whole set, which would take `cases.yaml` out of git; so the results are
copied rather than written to the host path directly.

Exit codes: 0 done, 64 not inside a git checkout.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from lib.cli_help import ArgumentParser
from lib.exit_codes import USAGE_ERROR
from lib.git import git_stdout

RESULTS = Path(".claude") / "code-review" / "eval" / "results"
STORE = Path.home() / ".local" / "state" / "code-review-eval" / "results"


def sync(src: Path, dst: Path) -> list[Path]:
    """Copy each file under `src` that `dst` lacks or holds an older copy of; return them."""
    copied: list[Path] = []
    if not src.is_dir():
        return copied
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src)
        target = dst / rel
        if target.exists() and target.stat().st_mtime >= path.stat().st_mtime:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(rel)
    return copied


def runs(store: Path) -> list[str]:
    """The names of the runs the store holds, oldest first."""
    if not store.is_dir():
        return []
    return sorted(p.name for p in store.iterdir() if p.is_dir())


def main(
    argv: list[str] | None = None,
    cwd: Path | None = None,
    store: Path = STORE,
) -> int:
    parser = ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("action", choices=("save", "restore", "list"))
    args = parser.parse_args(argv)

    if args.action == "list":
        print("\n".join(runs(store)) or f"no runs saved in {store}")
        return 0
    try:
        top = git_stdout("rev-parse", "--show-toplevel", cwd=cwd or Path.cwd())
    except OSError, subprocess.CalledProcessError:
        sys.stderr.write("review_eval_results: not inside a git checkout\n")
        return USAGE_ERROR
    results = Path(top) / RESULTS
    src, dst = (results, store) if args.action == "save" else (store, results)
    copied = sync(src, dst)
    print(f"{args.action}: {len(copied)} file(s) copied from {src} to {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
