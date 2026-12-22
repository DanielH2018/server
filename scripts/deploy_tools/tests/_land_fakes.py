"""Fakes for every land_lib boundary; the two fixtures that use them live in conftest.py.

Every fake appends `(name, args, kwargs)` to a shared `calls` list, which is how ordering
tests prove "classify before the CI wait" without reading source.

`build_classifier` is separate from `build_tools` because the two answer different kinds of
question: `Tools` is the process boundaries, `Classifier` is pure path-list logic. A test
that wants the REAL derivation passes `Classifier()` and keeps the fake boundaries --
`test_land_pipeline.py` has one that does.
"""

import atexit
import contextlib
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict
from typing import Any

from deploy_tools.land_lib.health_gate import GateResult
from deploy_tools.land_lib import fresh, landing as landing_mod
from deploy_tools.land_lib import next_grant, pr_json, slots, turn
from _land_attempt_fakes import Attempts
from _land_host_fakes import host_fakes
from deploy_tools.land_lib.options import Options
from deploy_tools.land_lib.land_flux import FluxReads
from deploy_tools.land_lib.pin_reads import PinReads
from lib.json_types import JsonValue
from lib.cluster_pin import Pin
from deploy_tools.land_lib.tools import Classifier, CiVerdict, Tools
from deploy_tools.land_lib.land_tags import Derivation, DeriveSource

MERGE_SHA = "0123456789abcdef0123456789abcdef01234567"
# What `git rev-parse --verify <MERGE_SHA>^1` prints.
FIRST_PARENT = "89abcdef0123456789abcdef0123456789abcdef"
# The commit `last-good` names unless a test says otherwise.
LAST_GOOD = "1" * 40
# The epoch second `tools.now` reads at the fake clock's zero.
EPOCH = 1_764_000_000.0
# Where every faked pin lives; the gate reads only the value.
PIN_FILE = "k8s/roles/system-upgrade/defaults/main.yml"


# A real directory, because the pipeline refuses a primary checkout that is not one.
# TemporaryDirectory with an explicit atexit `.cleanup()`: its own finalizer's `ResourceWarning`
# becomes an exception under `filterwarnings = ["error"]`.
_PRIMARY_TMP = tempfile.TemporaryDirectory(
    prefix="land-primary-", ignore_cleanup_errors=True
)
atexit.register(_PRIMARY_TMP.cleanup)
PRIMARY = Path(_PRIMARY_TMP.name)


def _cp(rc: int = 0, out: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=out, stderr="")


@dataclass
class Fakes:
    """What each fake answers; every field is a per-test override.

    A list is consumed one entry per call, the last entry repeating.
    """

    gh_views: dict[str, Any] = field(default_factory=dict)
    gh_merge_rc: list[int] = field(default_factory=lambda: [0])
    fetch_rc: list[int] = field(default_factory=lambda: [0])
    pull_ref_rc: int = 0
    tip: str = MERGE_SHA
    await_ci: list[tuple[int, str]] = field(default_factory=lambda: [(0, "CI green")])
    # What each CI read counts, (finished, listed); None is a read that lists no check-run.
    checks: tuple[int, int] | None = None
    # `tools.ci_passed` by SHA: one commit's own CI. A SHA absent here has no verdict.
    ci_passed: dict[str, bool] = field(default_factory=dict)
    # `git diff --name-only <since>..<merge>`: its exit code and the paths it prints.
    changed: str = ""
    changed_rc: int = 0
    gate: tuple[bool, list[str]] | GateResult = field(
        default_factory=lambda: (True, ["sonarr: healthy"])
    )
    gate_snapshot: Path | None = Path("/snap")
    plane: str = ""
    derived: tuple[list[str], str] = field(default_factory=lambda: (["sonarr"], "pr"))
    # None is the read having failed, which every land_lib reader answers by falling back to its own
    # tree.
    declared_at: set[str] | None = None
    is_ancestor_rc: int = 0
    is_ancestor_of: dict[str, int] = field(default_factory=dict)
    merge_applied_rc: int = 1
    # `tools.stale_code`: the landing's own modules that lag master; None is git failing.
    stale_code: list[str] | None = field(default_factory=list)
    # The same, for the commits master took after the merge (`after=`).
    stale_after_merge: list[str] | None = field(default_factory=list)
    # The exit code of the landing `tools.fresh_landing` runs from a fresh checkout.
    fresh_rc: int = 0
    # Why `tools.fresh_landing` could not start that landing; "" starts it.
    fresh_fails: str = ""
    # Runs while that landing does, with the landing that started it still waiting on it.
    during_fresh: Callable[[], None] | None = None
    # `git show <ref>:<path>` text by ref. An absent ref answers as a missing file.
    show_at: dict[str, str] = field(default_factory=dict)
    hostname: str = "daniel-box"
    # A SHA absent from `pins` holds neither pin.
    pins: dict[str, dict[str, str]] = field(default_factory=dict)
    # A list of DEPLOY_HOLD values is read one per call, the last repeating.
    deploy_hold: str | None | Exception | list[str | None] = "none"
    last_good: str | None | Exception = LAST_GOOD
    # The first-parent commits in (last-good, tip], oldest first, as `git rev-list` prints them.
    walk: list[str] = field(default_factory=list)
    # What each `runbook_gates.py <set>` run answers: (exit code, output).
    gates: list[tuple[int, str]] = field(
        default_factory=lambda: [(0, "gate 1 ok\nall 4 gates passed")]
    )
    # What `gh api repos/{owner}/{repo}` answers: the visibility --arm-merge refuses on.
    repo: dict[str, Any] = field(default_factory=lambda: {"visibility": "public"})
    # What the REST `pulls/<n>/files` listing answers, as one page: the landing policy's input.
    pr_files: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"status": "modified", "filename": "docs/deploy/landing/landing.md"}
        ]
    )
    # None answers every listed path but a removed one as a regular file.
    head_tree: dict[str, str] | None = None
    ls_tree_rc: int = 0
    # What the REST `pulls/<n>/reviews` listing answers, as one page.
    pr_reviews: list[dict[str, Any]] = field(default_factory=list)
    # A head absent here has an unreadable run log, so the merge base stands.
    tested_base: dict[str, str] = field(default_factory=dict)
    compare: list[list[str] | Exception] = field(default_factory=lambda: [[]])
    record: Attempts = field(default_factory=Attempts)
    # What compare from master's tip to the head answers: the commits the head is behind.
    behind_by: int = 1
    # What `closing_refs`' GraphQL read answers, one entry per call.
    closing_refs: list[dict | Exception] = field(default_factory=lambda: [{}])
    # What each try for the turn answers; a process is a turn held over that ssh session.
    turn: list[bool | subprocess.Popen[str] | Exception] = field(
        default_factory=lambda: [True]
    )
    # The same, for each try for a landing slot.
    slot: list[bool | subprocess.Popen[str] | Exception] = field(
        default_factory=lambda: [True]
    )
    # The same, for each call on the serial lock.
    serial: list[bool | subprocess.Popen[str] | Exception] = field(
        default_factory=lambda: [True]
    )
    # Whether `tools.in_reboot_window` reads now as inside the reboot's no-promotion window.
    in_window: bool = False
    # The core quota's `(remaining, reset epoch)` as `gh api rate_limit` answers it.
    core_quota: tuple[int, int] = (5000, 0)
    # The stderr of a `gh` call that `gh_merge_rc` fails.
    gh_stderr: str = "boom"
    # The answer each `join` and `stand` reads, then any `\n<pr> <ticket>` rows of other
    # places. The fake gives this landing ticket 1.
    line: list[str | Exception] = field(default_factory=lambda: [""])
    head_runs: Any = field(
        default_factory=lambda: [
            {"id": 1, "status": "completed", "conclusion": "skipped"}
        ]
    )
    check_runs: Any = field(default_factory=list)
    completed_suites: Any = field(default_factory=list)
    # The contexts master's ruleset requires, as `failing_checks.find` reads them.
    required_contexts: Any = field(default_factory=list)
    # A ref absent here keeps an entry for every derived tag, so a test retires a tag only by saying
    # so.
    k8s_tags: dict[str, set[str] | Exception] = field(default_factory=dict)
    host_targets: list[Any] = field(default_factory=list)
    host_wait_outcome: tuple[str, int, str] | None = None
    # What `tools.land_wait` returns, one entry per call.
    land_wait: list[WaitResult] = field(
        default_factory=lambda: [
            WaitResult(
                verdict=WaitVerdict.SETTLED,
                cause="",
                detail="1 applied",
                revision="",
                widened="",
            )
        ]
    )


def _page(rows: Iterable[JsonValue]) -> JsonValue:
    """`gh api --paginate --slurp`'s answer for one page of `rows`."""
    return [list(rows)]


def _seq(values: list, calls: list, name: str):
    it = iter(values)
    last = values[-1]

    def answer(*args, **kwargs):
        nonlocal last
        calls.append((name, args, kwargs))
        try:
            last = next(it)
        except StopIteration:
            pass
        return last

    return answer


def build_classifier(f: Fakes, calls: list | None = None) -> Classifier:
    """The pure classifiers, each answering from `Fakes` instead of the real tree.

    `calls` is the list `build_tools` returned, so a classifier call lands in the same
    ordering record as a boundary call.
    """
    return Classifier(
        plane_note=lambda paths, range_="", deployed="": f.plane,
        derive=lambda files, changed_files, declared=None, quiet=(): Derivation(
            list(f.derived[0]), DeriveSource(f.derived[1])
        ),
        quiet_paths=lambda paths, range_: set(),
    )


def build_tools(f: Fakes) -> tuple[Tools, list]:
    calls: list = []
    views = {
        k: (list(v) if isinstance(v, list) else [v]) for k, v in f.gh_views.items()
    }
    views.setdefault("mergeCommit", [{"mergeCommit": {"oid": MERGE_SHA}}])
    # What `merge._start_run` reads before the first poll: the PR as that poll finds it, ready.
    polls = views.get("state,mergeable,headRefOid")
    if polls:
        views.setdefault(
            "isDraft,state,mergeable,headRefOid", [{"isDraft": False, **polls[0]}]
        )
    views.setdefault("headRefOid", [{"headRefOid": list(f.record.heads)[-1]}])
    views.setdefault("commits", [{"commits": []}])
    views.setdefault("body,commits", [{"body": "", "commits": []}])
    # What a wait for the serial landing reads (`slots._conflict_reads`).
    views.setdefault("mergeable", [{"mergeable": "MERGEABLE"}])
    # What `Landing.changed_paths` reads for the merge wait's rules: no file, so no rule bars.
    head = polls[0].get("headRefOid", "") if polls else ""
    views.setdefault("files,headRefOid", [{"files": [], "headRefOid": head}])
    views.setdefault(
        "files,changedFiles",
        [
            {
                "files": [{"path": "k8s/roles/sonarr/defaults/main.yml"}],
                "changedFiles": 1,
            }
        ],
    )
    view_seq = {k: _seq(v, calls, f"gh:{k}") for k, v in views.items()}
    # The views `Landing.view` reads from the REST pull object, by the filter it sends.
    rest_seq = {
        asked: seq for k, seq in view_seq.items() if (asked := pr_json.rest_filter(k))
    }
    compare_seq = _seq(f.compare, calls, "gh:compare")
    closing_refs_seq = _seq(f.closing_refs, calls, "gh:closing-refs")

    def gh_json(*args, **kwargs) -> JsonValue:
        if args[:2] == ("api", "graphql"):
            answer = closing_refs_seq(*args, **kwargs)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if args[:2] == ("api", "rate_limit"):
            remaining, reset = f.core_quota
            return {"remaining": remaining, "reset": reset}
        if args[:2] == ("api", "repos/{owner}/{repo}"):
            calls.append(("gh:repo", args, kwargs))
            return f.repo
        if args[0] == "api" and args[-1].endswith("/files"):
            calls.append(("gh:files", args, kwargs))
            return _page(f.pr_files)
        if args[0] == "api" and args[-1].endswith("/reviews"):
            calls.append(("gh:reviews", args, kwargs))
            return _page(f.pr_reviews)
        if args[0] == "api" and "/compare/master..." in args[1]:
            calls.append(("gh:behind", args, kwargs))
            return f.behind_by
        if args[0] == "api" and "/compare/" in args[1]:
            answer = compare_seq(*args, **kwargs)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if args[0] == "api" and "/workflows/ci.yml/runs?head_sha=" in args[1]:
            calls.append(("gh:head-runs", args, kwargs))
            runs: Any = f.head_runs
            if callable(runs):
                runs = runs(args[1].split("head_sha=")[1].split("&")[0])
            if isinstance(runs, Exception):
                raise runs
            return runs
        for route, answer in (
            ("/check-runs?", f.check_runs),
            ("/check-suites?", f.completed_suites),
            ("/rules/branches/", f.required_contexts),
        ):
            if args[0] == "api" and route in args[1]:
                calls.append((f"gh:{route[1:-1]}", args, kwargs))
                if isinstance(answer, Exception):
                    raise answer
                return answer
        if args[0] == "api" and args[1].rpartition("/")[0].endswith("/pulls"):
            return rest_seq[args[args.index("--jq") + 1]]()
        return view_seq[args[args.index("--json") + 1]]()

    gh_rc = _seq(f.gh_merge_rc, calls, "gh")
    # `git_run` records the fetch itself, so this sequence records into a list nothing reads.
    fetch_rc = _seq(f.fetch_rc, [], "fetch")

    def gh_run(*args, **kwargs):
        rc = gh_rc(*args, **kwargs)
        if rc:
            raise subprocess.CalledProcessError(rc, args, stderr=f.gh_stderr)
        return _cp()

    def git_run(*args, cwd=None, check=True, **kwargs):
        calls.append(("git", args, {"cwd": cwd}))
        if args[0] == "fetch" and "refs/pull" in args[-1]:
            return _cp(f.pull_ref_rc)
        if args[0] == "fetch":
            return _cp(fetch_rc())
        if args == ("rev-parse", "--verify", f"{MERGE_SHA}^1"):
            return _cp(0, FIRST_PARENT + "\n")
        if args == ("rev-parse", "FETCH_HEAD"):
            return _cp(0, "prhead\n")
        if args[0] == "ls-tree":
            tree = f.head_tree
            if tree is None:
                tree = {
                    e["filename"]: "100644"
                    for e in f.pr_files
                    if isinstance(e.get("filename"), str)
                    and e.get("status") != "removed"
                }
            rows = (f"{mode} blob {'0' * 40}\t{path}\0" for path, mode in tree.items())
            return _cp(f.ls_tree_rc, "".join(rows))
        if args[0] == "show":
            ref = args[1].split(":", 1)[0]
            return _cp(0 if ref in f.show_at else 128, f.show_at.get(ref, ""))
        if args[0] == "merge-base" and "--is-ancestor" in args:
            if args[-1] == "HEAD":
                return _cp(f.merge_applied_rc)
            return _cp(f.is_ancestor_of.get(args[-1], f.is_ancestor_rc))
        if args[0] == "merge-base":
            return _cp(0, "prbase\n")
        if args[0] == "diff":
            return _cp(f.changed_rc, f.changed)
        if args[0] == "rev-list":
            return _cp(0, "".join(f"{sha}\n" for sha in f.walk))
        if args == ("rev-parse", f"origin/{landing_mod.BRANCH}"):
            return _cp(0, f.tip + "\n")
        return _cp()

    def gate(tags, cwd=None):
        calls.append(("gate", (tags,), {"cwd": cwd}))
        return f.gate if isinstance(f.gate, GateResult) else GateResult(*f.gate)

    @contextlib.contextmanager
    def snapshot(primary, sha):
        """The real one makes a worktree; this one only records that it was asked for.

        `f.gate_snapshot` is None for a snapshot that could not be taken, which is the
        degraded path the caller must still gate from.
        """
        calls.append(("snapshot", (primary, sha), {}))
        yield f.gate_snapshot

    await_ci_seq = _seq(f.await_ci, calls, "await_ci")

    def await_ci(sha, timeout, on_checks):
        if f.checks:
            on_checks(*f.checks)
        return CiVerdict(*await_ci_seq(sha, timeout))

    def k8s_tags_at(primary, ref):
        calls.append(("k8s_tags_at", (ref,), {"cwd": primary}))
        if ref not in f.k8s_tags:
            # Every `containers_list` entry is k8s, so whatever the landing derived is one.
            return set(f.derived[0]) | {"sonarr", "radarr"}
        answer = f.k8s_tags[ref]
        if isinstance(answer, Exception):
            raise answer
        return answer

    land_wait = _seq(f.land_wait, calls, "land_wait")

    def pins_at(checkout, sha):
        calls.append(("pins_at", (sha,), {}))
        return {key: Pin(PIN_FILE, value) for key, value in f.pins.get(sha, {}).items()}

    def answer(name, values):
        seq = values if isinstance(values, list) else [values]

        def read():
            calls.append((name, (), {}))
            value = seq[min(sum(c[0] == name for c in calls), len(seq)) - 1]
            if isinstance(value, Exception):
                raise value
            return value

        return read

    pins = PinReads(
        pins_at=pins_at,
        hold=answer("hold", f.deploy_hold),
        last_good=answer("last_good", f.last_good),
        run_gates=_seq(f.gates, calls, "run_gates"),
    )

    t = [0.0]

    def clock() -> float:
        t[0] += 1.0
        return t[0]

    def sleep(seconds: float) -> None:
        t[0] += seconds
        calls.append(("sleep", (seconds,), {}))

    turn_seq = _seq(f.turn, calls, "try_turn")

    def release_turn() -> None:
        calls.append(("release_turn", (), {}))

    def try_turn():
        answer = turn_seq()
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, subprocess.Popen):
            return turn.SshLock(answer, release_turn)
        return release_turn if answer else None

    slot_seq = _seq(f.slot, calls, "try_slot")
    serial_seq = _seq(f.serial, calls, "try_serial")

    def try_slot(names, cap):
        if list(names) == [next_grant.LOCK_NAME]:
            calls.append(("try_next", (), {}))
            return lambda: calls.append(("release_next", (), {}))
        serial = list(names) == [slots.SERIAL_NAME]
        answer = (serial_seq if serial else slot_seq)(cap)
        if isinstance(answer, Exception):
            raise answer
        freed = "release_serial" if serial else "release_slot"

        def release() -> None:
            calls.append((freed, (), {}))

        if isinstance(answer, subprocess.Popen):
            return turn.SshLock(answer, release)
        return release if answer else None

    def fresh_landing(primary, argv, turn_fd=None, parent="", pr_lock=None):
        calls.append(
            (
                "fresh_landing",
                (primary, argv),
                {"turn_fd": turn_fd, "parent": parent, "pr_lock": pr_lock},
            )
        )
        if f.fresh_fails:
            raise fresh.CheckoutFailed(f.fresh_fails)
        if f.during_fresh:
            f.during_fresh()
        return f.fresh_rc

    def fork(log, landing, scope_prefix, keep=(), start=lambda: None):
        calls.append(("fork", (log,), {}))
        start()
        landing()
        return 4242

    line_seq = _seq(f.line, calls, "line")

    def line(op, *args):
        # A state record is no move in the line, so it takes no answer from `f.line`. Neither
        # is the holder's tip, which this line never holds.
        if op in ("record", "publish", "tip"):
            calls.append((op, args, {}))
            return ""
        answer = line_seq(op, *args)
        if isinstance(answer, Exception):
            raise answer
        return f"1 {answer}".rstrip(" ") if op in ("join", "stand") else ""

    tools = Tools(
        try_turn=try_turn,
        try_slot=try_slot,
        in_reboot_window=lambda: f.in_window,
        line=line,
        gh_json=f.record.reads(gh_json),
        gh=f.record.writes(gh_run),
        git=git_run,
        await_ci=await_ci,
        ci_passed=lambda sha: f.ci_passed.get(sha),
        tested_base=lambda head: f.tested_base.get(head),
        gate=gate,
        snapshot=snapshot,
        declared_at=lambda ref, primary: f.declared_at,
        flux=FluxReads(land_wait, pins, k8s_tags_at),
        stale_code=lambda base, after="": (
            f.stale_after_merge if after else f.stale_code
        ),
        fresh_landing=fresh_landing,
        fork=fork,
        **host_fakes(f, calls),
        hostname=lambda: f.hostname,
        logger=lambda line: calls.append(("logger", (line,), {})),
        sleep=sleep,
        clock=clock,
        now=lambda: EPOCH + t[0],
    )
    return tools, calls


def annotations(calls: list) -> list[str]:
    """The ledger's annotation lines among the `logger` calls, apart from the transition lines."""
    return [
        c[1][0]
        for c in calls
        if c[0] == "logger" and c[1][0].startswith("event=landing ")
    ]


def make_landing(
    fakes: Fakes | None = None, **opts
) -> tuple[landing_mod.Landing, list]:
    """A Landing over fakes, for driving one phase directly."""
    f = fakes or Fakes()
    tools, calls = build_tools(f)
    o = Options(pr="999", primary=PRIMARY, **opts)
    return landing_mod.Landing(o, tools, build_classifier(f, calls)), calls
