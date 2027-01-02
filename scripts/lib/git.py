"""One way to run git from a script, with the repository chosen by ``cwd`` alone.

WHY. Private ``_git()`` copies disagree on the two things that matter: whether a non-zero
exit raises, and whether an inherited ``GIT_DIR`` can redirect the call at another
repository. The second one is not hypothetical -- inside a git hook ``GIT_DIR`` and
``GIT_WORK_TREE`` are both set and point at the repo running the hook, and ``git -C`` does
not override them, so ``head_sha()`` would report the hook's repo for every path it was
handed.

Every ``GIT_*`` variable is stripped before the call, so ``cwd`` is the only thing that
decides which tree is read. This is for reads and worktree bookkeeping: a script that
commits and needs ``GIT_AUTHOR_*`` passes its own ``env`` to ``subprocess`` directly.

``git()`` runs one command to completion. ``git_process()`` starts a long-lived one, such as
``git cat-file --batch``, that a caller feeds over its pipes. Both take their environment from
``git_env()``, so the stripping has one definition.
"""

import os
import re
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Collection, Iterable
from glob import translate
from pathlib import Path, PurePosixPath


_PATHSPEC_MAGIC = re.compile(r"[:\\\[]")
_WILDCARD = re.compile(r"[*?\[]")


def is_plain_pathspec(spec: str) -> bool:
    """Whether git reads ``spec``, given from the repository root, as a plain path or glob.

    False for pathspec magic (``:``), an escape (``\\``) or a glob class (``[``), and for an
    empty, ``.`` or ``..`` component or a leading or doubled ``/``, which no tracked path
    spells. A trailing ``/`` is plain: it names a directory. ``*`` and ``?`` are plain globs.
    """
    parts = spec.removesuffix("/").split("/")
    return (
        bool(spec)
        and not _PATHSPEC_MAGIC.search(spec)
        and not {"", ".", ".."} & set(parts)
    )


# The affected-test trace reads a command whose argv strace cut short (past 4096 items) as
# reading the whole index.
_PATHSPECS_PER_CALL = 1000


def pathspec_batches(pathspecs: Iterable[str]) -> list[list[str]]:
    """The plain specs of ``pathspecs``, deduplicated and sorted, as ``["--", *specs]`` batches.

    Each batch goes after a git subcommand that takes pathspecs, one call per batch. A spec
    ``is_plain_pathspec`` refuses is dropped, so no spec left gives no batch: the caller runs
    no git at all, where a bare ``--`` would read the whole tree.
    """
    specs = sorted({p for p in pathspecs if is_plain_pathspec(p)})
    return [
        ["--", *specs[i : i + _PATHSPECS_PER_CALL]]
        for i in range(0, len(specs), _PATHSPECS_PER_CALL)
    ]


def git_env() -> dict[str, str]:
    """The process environment minus every ``GIT_*`` variable, for any git this module starts."""
    # Strips ALL GIT_* vars, including one a cron unit adds on purpose, such as a signing key path.
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(
    *args: str,
    cwd: str | Path | None = None,
    check: bool = True,
    timeout: float | None = None,
    input: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``git <args>`` in ``cwd`` and return the completed process.

    ``input`` is written to git's stdin, for a ``--stdin``/``--batch`` command.

    ``check=True`` raises ``CalledProcessError`` on a non-zero exit, the way most callers
    want a failed ``rev-parse`` to surface. Pass ``check=False`` to read ``returncode``
    yourself, as a ``merge-base --is-ancestor`` test does.
    """
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=git_env(),
        capture_output=True,
        text=True,
        check=check,
        timeout=timeout,
        input=input,
    )


# What git prints when another fetch moved the same remote-tracking ref first.
_FETCH_RACE = re.compile(r"incorrect old value provided|cannot lock ref")
_FETCH_ATTEMPTS = 3


def past_a_fetch_race(
    fetch: Callable[[], subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    """`fetch()`, run again while another fetch of the same ref beat it, three times in all.

    Every worktree shares one set of remote-tracking refs, so two sessions that fetch master in
    the same second race for it. Any other failure is returned at once.
    """
    done = fetch()
    for _ in range(_FETCH_ATTEMPTS - 1):
        if done.returncode == 0 or not _FETCH_RACE.search(done.stdout + done.stderr):
            break
        done = fetch()
    return done


# A fetch of this repo takes seconds, so this only bounds a server that stopped answering.
FETCH_TIMEOUT_S = 120


def fetch(
    *refs: str,
    cwd: str | Path | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = git,
    timeout: float = FETCH_TIMEOUT_S,
) -> subprocess.CompletedProcess[str]:
    """Fetch `refs`, or every branch when none is named, from origin into the checkout at `cwd`.

    It never raises for a failed fetch: the caller reads `returncode`, which is
    124 when origin did not answer within `timeout`. A lost race is run again
    (`past_a_fetch_race`). It writes no `FETCH_HEAD`, one file that every fetch of a checkout
    would share.

    Args:
        run: `git`, or a stand-in with its signature.
    """
    argv = ("fetch", "-q", "--no-write-fetch-head", "origin", *refs)
    try:
        return past_a_fetch_race(
            lambda: run(*argv, cwd=cwd, check=False, timeout=timeout)
        )
    except subprocess.TimeoutExpired:
        why = f"git fetch got no answer from origin in {timeout:g}s"
        return subprocess.CompletedProcess(["git", *argv], 124, "", why)


def git_process(*args: str, cwd: str | Path) -> subprocess.Popen[bytes]:
    """Start ``git <args>`` in ``cwd`` with binary pipes on stdin and stdout, and return it.

    For a batch command that answers one request per line, such as ``cat-file --batch``. The
    caller owns the process: close its stdin and ``wait()`` for it, or git outlives the
    caller's use of it. Stderr is inherited, so an error git prints reaches the caller's own
    stderr.
    """
    return subprocess.Popen(
        ["git", *args],
        cwd=cwd,
        env=git_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )


def git_stdout(*args: str, cwd: str | Path | None = None, **kwargs) -> str:
    """``git(...).stdout`` with surrounding whitespace removed."""
    return git(*args, cwd=cwd, **kwargs).stdout.strip()


def _literal_dir(glob: str) -> str:
    """The directory `glob` starts with before any wildcard, with its `/`; `""` for none."""
    before_wildcard = _WILDCARD.split(glob, maxsplit=1)[0]
    return before_wildcard[: before_wildcard.rfind("/") + 1]


def _ls_files_args(
    globs: Collection[str], skip_dirs: Collection[str] = ()
) -> tuple[str, ...]:
    """The `git ls-files` arguments that list a superset of what `globs` match.

    Each of `skip_dirs` becomes excludes that drop only paths below a directory of that name.
    git matches an exclude with the directory all `globs` share cut off its front, so an
    exclude that does not start with that directory drops the wrong paths. Each exclude
    therefore starts at a glob's own literal directory.
    """
    # git's own `*` crosses `/` and matches empty, so `*` for `**/` lists a superset.
    includes = (glob.replace("**/", "*") for glob in globs)
    excludes = (
        f":(exclude){spec}"
        for root in dict.fromkeys(map(_literal_dir, globs))
        for name in skip_dirs
        for spec in (f"{root}{name}/*", f"{root}*/{name}/*")
    )
    return ("ls-files", "-z", "--", *includes, *excludes)


def _full_match(glob: str) -> re.Pattern[str]:
    """`PurePosixPath.full_match` for `glob`, compiled once.

    `full_match` keeps 512 compiled globs, so a longer list compiles every glob again for
    every path.
    """
    pattern = str(PurePosixPath(glob))
    return re.compile(translate(pattern, recursive=True, include_hidden=True, seps="/"))


def tracked_matching(
    repo: Path, *globs: str, skip_dirs: Collection[str] = ()
) -> list[Path]:
    """The tracked files of the checkout at `repo` that match one of `globs`, absolute and sorted.

    Each glob is repo-relative with `PurePath.full_match` semantics: `*` stays inside one path
    segment and `**` spans any number. A file below a directory named in `skip_dirs` is left
    out. git's index supplies the candidates instead of a directory walk, so the affected-test
    table records the read as a pathspec, and an added file outside the globs or below a
    skipped directory does not select the test that called this
    (`scripts/dev/affected_lib/pathspec.py`).
    """
    if not globs:
        return []
    listed = git(*_ls_files_args(globs, skip_dirs), cwd=repo).stdout
    matchers = [_full_match(glob).match for glob in globs]
    return sorted(
        repo / path
        for path in listed.split("\0")
        if path
        and any(matches(path) for matches in matchers)
        # The excludes miss a skipped name inside a glob's own literal directory.
        and not set(skip_dirs) & set(path.split("/")[:-1])
    )


def extract(
    sha: str, dest: Path, paths: Iterable[str] = (), *, repo: str | Path
) -> None:
    """Unpack `git archive` of `sha` in `repo`, narrowed to `paths` when given, under `dest`.

    A path `sha` does not hold is skipped, so a caller can name `hosts` for a commit before it.
    The archive reads the object store, so `repo`'s working tree may sit at any commit.
    """
    dest.mkdir(parents=True, exist_ok=True)
    if paths := list(paths):
        held = git_stdout("ls-tree", "--name-only", sha, "--", *paths, cwd=repo).split()
        if not (paths := [p for p in paths if p in held]):
            return
    with tempfile.TemporaryDirectory(prefix="git-extract-tar-", dir=dest) as tmp:
        tar_path = Path(tmp) / "tree.tar"
        git("archive", "--format=tar", "-o", str(tar_path), sha, "--", *paths, cwd=repo)
        with tarfile.open(tar_path) as tar:
            tar.extractall(dest, filter="data")


def git_dirty(
    cwd: str | Path,
    *,
    paths: tuple[str, ...] | list[str] | None = None,
    include_untracked: bool = True,
) -> bool:
    """Whether the tree at ``cwd`` has uncommitted changes.

    THE SCOPE IS THE WHOLE POINT, so it is named rather than defaulted into. "Is the tree
    dirty" reads like one question with one obvious implementation, and this repo answers it
    ten different ways across four Python callers and six shell sites -- six counting untracked
    files, three scoped to a tracked list, one scoped to two paths. Each variant is right where
    it sits; the hazard is the next caller copying whichever it meets first. An untracked file
    counted by a ``--porcelain`` check is what parks `homelab-checkout-sync`, and the ``.gitignore``
    fix for that deadlocks.

    Args:
      cwd: the tree to inspect. ``cwd`` alone decides which repository is read -- ``git()``
        strips every ``GIT_*`` variable, so an ambient ``GIT_DIR`` cannot redirect this the way
        it can redirect a bare ``git -C``.
      paths: limit the check to these pathspecs. None checks the whole tree.
      include_untracked: count untracked files as dirty. Pass False for the
        "has anything I track changed" question, which is what a job that commits a known set
        of files wants -- an operator's unrelated scratch file must not make it skip its run.

    Returns:
      True when the selected scope has any change.
    """
    args = ["status", "--porcelain"]
    if not include_untracked:
        args.append("--untracked-files=no")
    if paths:
        args += ["--", *paths]
    return bool(git_stdout(*args, cwd=cwd))
