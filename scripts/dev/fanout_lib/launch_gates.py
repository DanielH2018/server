"""The refusals `launch` applies to a batch grouping before it spends an ssh connection.

Each gate prints its own reason and returns True to refuse, so `cmd_launch` reads as a list of
refusals rather than a nest of conditions. Three read the issue bodies: `refuse_shared_files`,
`refuse_live_shared_files` and `refuse_solo_only`. `over_landing_queue` reads how many
landings deploy-ui lists in flight. The rest read the placement and the live run manifests.

The shared-file check exists because the triage step groups issues so no two batches share an
Ansible role, and that rule never covers the shared code under `scripts/`. Two batches with
different role groupings can both cite `scripts/diagnostics/probe_lib/alerts.py`, and two
agents then fix the same defect. The check reads the same body citations the orchestrator
groups by, so a grouping that missed one is refused here rather than discovered at merge.

`refuse_shared_files` compares the batches of one launch. `refuse_live_shared_files` compares
them with the batches other runs launched, which is the only check that spans two
coordinators: each groups its own project and neither reads the other's grouping.
"""

import re
import subprocess
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path


from dev.fanout_lib.brief import REQUIRED_LABEL
from dev.fanout_lib.manifest import Batch, Manifest, live_batches, standing_batches
from dev.findings_lib.issue_model import Issue
from dev.fanout_lib.placement import HostReading
from dev.fanout_lib.batch_state import BatchState
from dev.fanout_lib.status import BatchStatus, parse_status
from dev.fanout_lib.target import SERVER
from dev.fanout_lib.transport import Tools, error_text, read_host
from dev.findings_lib.cited_refs import cited_paths
from dev.findings_lib.solo_only import solo_only_reasons
from lib.inventory_lists import LANDING_HOST
from lib.cli_help import error, warn
from lib.role_paths import CLUSTER_VARS_PREFIX, SECRETS_FILE, VALUES_PATH

# `fanout.py place` normally runs here over `bash -c`, never ssh, so the ssh budget does not apply;
# moving the orchestrator makes this name the wrong host.
LOCAL_HOST = LANDING_HOST
# `ufw limit ssh` REJECTs a 6th connection to one host within 30s; two of the five go to the
# headroom and health reads, leaving this many launches.
MAX_BATCHES_PER_REMOTE_HOST = 3
# A different constraint from the ssh budget: each agent reserves RESERVATION_BYTES against a login
# plane capped at 14 to 23 GiB, and this one stacks across runs, because a second launch measures a
# memory.current the first run's agents have not yet grown into. Counted from the run manifests,
# less batches whose unit has stopped.
MAX_LIVE_BATCHES_PER_HOST = 6
# DECIDED: the operator set both caps at 6 on 2026-11-13 to leave about 8 GiB of RAM free per
# node (`claude_code_fleet_memory_high` derives the floor). CPU on daniel-server (8 cores) is
# the known risk at 6: the earlier week measured a p95 of 6.0 of 8 cores at 4 batches.
LIVE_BATCH_CAP_BY_HOST = {"daniel-server": 6}
# DECIDED: refuse a launch while more than 6 landings are in flight (2026-11-27). Of 90 batches
# launched 2026-11-22..27, the 78 launched at depth 0-6 ended `merge-conflict` 2 times, with a
# median 0.65 h from PR to merge; the 12 launched at depth 7-9 conflicted 5 times, at 2.42 h
# (one-sided hypergeometric p=0.0003). The limit holds 13% of those launches. All 12 came from
# one burst on 2026-11-26, whose batches may also have shared files.
MAX_LANDINGS_IN_FLIGHT = 6
# The only host holding the operator's age key (`~/.config/sops/age/keys.txt`). The same host as
# LANDING_HOST, but a different fact: moving the landing host would not move the key.
OPERATOR_KEY_HOST = "daniel-box"
SECRETS_DIR = "secrets/"
# The pytest marker `pyproject.toml` gives the live route checks. Their login fixtures in
# `scripts/diagnostics/ui_login.py` read credentials with `core.sops_extract`, so a run of
# them needs OPERATOR_KEY_HOST's age key.
UI_MARKER = "ui"
_MARKER_EXPRESSION = re.compile(r"""(?<![^\s`])-m\s*(?:"([^"]*)"|'([^']*)'|(\S+))""")


def live_batch_cap(host: str) -> int:
    """How many running batches `host` fits; `MAX_LIVE_BATCHES_PER_HOST` by default."""
    return LIVE_BATCH_CAP_BY_HOST.get(host, MAX_LIVE_BATCHES_PER_HOST)


def over_ssh_budget(placed: list[tuple[str, str]], multiplexed: bool = False) -> bool:
    """Print and return True when the placement puts too many batches on one remote host.

    A `multiplexed` transport spends one connection per host however many batches it
    launches (`lib.ssh.control_dir`), so the budget does not bind and nothing is refused.
    """
    if multiplexed:
        return False
    counts: dict[str, int] = {}
    for _, host in placed:
        counts[host] = counts.get(host, 0) + 1
    over = False
    for host, n in counts.items():
        if host != LOCAL_HOST and n > MAX_BATCHES_PER_REMOTE_HOST:
            error(
                f"{n} batches would land on {host}, more than "
                f"{MAX_BATCHES_PER_REMOTE_HOST} fits the ssh budget there — split the "
                "fan-out"
            )
            over = True
    return over


def _stopped(s: BatchStatus) -> bool:
    """Whether `s` shows the batch's agent has stopped, so it no longer holds its reservation.

    `parse_status` reads a block that never arrived, or arrived without unit properties, as
    `failed` with no exit code. That is a read that failed rather than a unit that did, so it
    stays live. Only a unit that ended with an exit status counts as `failed` here.
    """
    return s.state != BatchState.RUNNING and not (
        s.state == BatchState.FAILED and s.exit_code is None
    )


def live_by_host(root: Path) -> dict[str, list[tuple[str, Batch]]]:
    """Every uncleaned batch under `root` by the host it runs on, each with its run id."""
    live: dict[str, list[tuple[str, Batch]]] = {}
    for run_id, b in live_batches(root).values():
        live.setdefault(b.host, []).append((run_id, b))
    return live


def still_running(
    standing: list[tuple[str, Batch]], unit_states: str
) -> list[tuple[str, Batch]]:
    """The `standing` (run id, batch) pairs whose agent has not stopped.

    The unit state is the oracle, the one `place status` reads: a finished agent holds no
    memory, and neither a standing worktree nor an unset `removed_at` says it has finished.
    Fails closed: a batch with no block in `unit_states`, or none at all, stays running, so a
    gate that cannot tell refuses as it always did.

    Args:
        standing: the host's uncleaned batches, each with the run id it was launched under.
        unit_states: the unit blocks `transport.read_host` took on the headroom connection,
            as `HostReading.unit_states` carries them; empty when none came back.
    """
    if not unit_states or not standing:
        return standing
    statuses = {s.batch: s for s in parse_status([b for _, b in standing], unit_states)}
    return [(run_id, b) for run_id, b in standing if not _stopped(statuses[b.batch])]


def live_batch_slots(
    root: Path, readings: Sequence[HostReading] = ()
) -> dict[str, int]:
    """How many more running batches each of `readings`' hosts fits before its live-batch cap.

    Counts as `over_live_batch_cap` does: the uncleaned batches under `root` that
    `still_running` finds running. `placement.place` takes this as its `slots`, so a batch
    falls back to a host with cap room instead of `over_live_batch_cap` refusing the host it
    preferred.

    Args:
        root: the manifest directory to read every run under.
        readings: the headroom readings `read_host` took, carrying each host's unit states.
    """
    live = live_by_host(root)
    return {
        r.host: live_batch_cap(r.host)
        - len(still_running(live.get(r.host, []), r.unit_states))
        for r in readings
    }


def over_live_batch_cap(
    placed: list[tuple[str, str]],
    root: Path,
    readings: Sequence[HostReading] = (),
) -> bool:
    """Print and return True when a host would end up holding too many running batches.

    `over_ssh_budget` above counts only THIS run, which is right for an ssh rate limit that
    refills in 30 seconds. Memory does not refill: a batch launched five minutes ago still
    holds its 2 GiB reservation, and `placement.headroom` cannot see the part of that
    reservation the agent has not yet grown into. So this counts the batches every manifest
    shows uncleaned — no `removed_at` — that `still_running` finds running, and adds this
    run's placements to them.

    A batch whose agent has finished holds no reservation, so it does not count, whether or
    not its worktree still stands, and on either host. The unit states come
    from `readings`: `read_host` asked for them on the headroom connection, which costs no ssh
    the budget lacks. A host with no reading, or one whose states did not come back, keeps
    every batch counted until `clean <run-id>` removes it.

    Args:
        placed: `place`'s (batch, host) pairs for this run.
        root: the manifest directory to read every run under.
        readings: the headroom readings `read_host` took, carrying each host's unit states.
    """
    states = {r.host: r.unit_states for r in readings}
    live = live_by_host(root)
    new: dict[str, int] = {}
    for _, host in placed:
        new[host] = new.get(host, 0) + 1
    over = False
    # DECIDED: no LOCAL_HOST exemption, unlike `over_ssh_budget` above. daniel-box is exempt
    # there because its launches go over `bash -c` and spend no ssh connection at all; that
    # reason does not transfer to memory, which a local agent consumes exactly as a remote one
    # does.
    for host, n in sorted(new.items()):
        standing = still_running(live.get(host, []), states.get(host, ""))
        if len(standing) + n <= live_batch_cap(host):
            continue
        held = ", ".join(sorted(f"{b.batch} in run {run_id}" for run_id, b in standing))
        error(
            f"{host} already holds {len(standing)} live batch(es) ({held or 'none'}) and "
            f"this run would place {n} more, over the {live_batch_cap(host)} that "
            "host's memory cap fits — wait for one to finish, run `clean <run-id>` on "
            "the finished ones, or split the fan-out"
        )
        over = True
    return over


def over_landing_queue(tools: Tools, *, hold_unreadable: bool = False) -> bool:
    """Print and return True when more than `MAX_LANDINGS_IN_FLIGHT` landings are in flight.

    A batch launched into a deep landing queue waits longer for the landing turn and meets a
    master that moved further, so it conflicts more. `cc-wait fanout-headroom` reads this gate
    too, so the wait it names ends once the queue drains.

    A read that fails holds nothing by default, as the landing's own reads fail open, and
    says so on stderr: a launch that waited on a dead daemon would never start. The wait
    passes `hold_unreadable`, because an unreadable count is no evidence that the queue
    drained. It then returns True and prints the read error.
    """
    try:
        depth = tools.landings()
    except Exception as exc:
        unread = f"could not read how many landings are in flight ({type(exc).__name__}: {exc})"
        if hold_unreadable:
            error(f"{unread}; the queue is not known to have drained")
            return True
        warn(f"{unread}; launching without the landing-queue gate")
        return False
    if depth <= MAX_LANDINGS_IN_FLIGHT:
        return False
    error(
        f"{depth} landings are in flight, over the {MAX_LANDINGS_IN_FLIGHT} a launch waits "
        "behind: a batch launched into a deeper queue waits longer to land and conflicts "
        "more — wait with `cc-wait fanout-headroom`, then launch again"
    )
    return True


def fetch_issues(
    tools: Tools, batches: dict[str, list[int]], repo: str = SERVER
) -> dict[int, Issue] | None:
    """Fetch every batch's issues up front, or return None having said why it refused.

    Every fetch completes before the first launch on purpose: a fetch that failed inside the
    placement loop left the batches already launched running under `auto`, in worktrees this
    slice locks, with no manifest naming them.
    """
    fetched: dict[int, Issue] = {}
    for number in [n for numbers in batches.values() for n in numbers]:
        try:
            fetched[number] = tools.gh_issue(number, repo)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            error(f"could not fetch issue {number}: {error_text(exc)}")
            return None
        except KeyError as exc:
            error(f"could not read issue {number}: gh's answer has no {exc} field")
            return None
        except ValueError as exc:
            error(f"could not read issue {number}: {exc}")
            return None
    unlabelled = [
        n for n, issue in fetched.items() if REQUIRED_LABEL not in issue.labels
    ]
    for number in unlabelled:
        error(
            f"issue {number} does not carry the `{REQUIRED_LABEL}` label — only "
            "issues findings.py filed are fan-out work"
        )
    return None if unlabelled else fetched


def live_elsewhere(batches: dict[str, list[int]], root: Path, repo: str) -> bool:
    """Print and return True when a new batch shares an issue with one still live.

    `exists_check_command` guards the host a batch is placed on, which is not the same
    question: placement is free to send a relaunch to the OTHER host, where no worktree of
    that name exists, and a second agent then starts on issues the first is still holding.
    The manifests are the only record that spans both hosts, and reading them costs no ssh.

    The test is the issue set, not the batch id, because the id is derived from the spec as
    typed: `--batch 1386,1345` and `--batch 1345` both miss a live `1345-1386` by name while
    putting a second agent on issues it holds. What must not happen twice is an issue, so
    that is what is compared.

    Only batches in the same repo are compared: issue numbers collide across repos, so a
    live dotfiles batch on #12 says nothing about server #12.

    Args:
        batches: `_parse_batches`' mapping of batch id to the issue numbers it would take.
        root: the manifest directory to read every run under.
        repo: the repo this launch works, as `OWNER/NAME`.
    """
    live = standing_batches(repo, root)
    refused = False
    for spec, issues in batches.items():
        for run, b in live:
            overlap = sorted(set(issues) & set(b.issues))
            if not overlap:
                continue
            shared = ", ".join(f"#{n}" for n in overlap)
            error(
                f"batch {spec} shares {shared} with batch {b.batch}, live in "
                f"run {run.run_id} on {b.host}; run clean {run.run_id} first"
            )
            refused = True
            break
    return refused


def batch_paths(
    issues: Iterable[Issue], tracked: Collection[str] = ()
) -> tuple[str, ...]:
    """The files `issues`' bodies cite, sorted, each resolved against `tracked`.

    One definition of what a batch was briefed on: the two shared-file gates compare it, and
    `launch` records it on the batch.
    """
    return tuple(
        sorted({path for issue in issues for path in cited_paths(issue.body, tracked)})
    )


def shared_files(
    batches: Mapping[str, Sequence[int]],
    issues: Mapping[int, Issue],
    tracked: Collection[str] = (),
) -> list[tuple[str, list[str]]]:
    """Every file cited by issues in two or more batches, with the batches that cite it.

    Args:
        batches: batch id → the issue numbers in it, as `_parse_batches` returns them.
        issues: every fetched issue by number; a number a batch names but this lacks is
            skipped, since `fetch_issues` has already refused that launch.
        tracked: the target repo's tracked files, which a path cited from a subdirectory
            resolves against. Empty leaves every path as the body spells it.

    Returns:
        `[(path, [batch, ...]), ...]` sorted by path, each batch list sorted. Empty when the
        grouping is clean.
    """
    cited: dict[str, set[str]] = {}
    for batch, numbers in batches.items():
        fetched = [issues[n] for n in numbers if n in issues]
        for path in batch_paths(fetched, tracked):
            cited.setdefault(path, set()).add(batch)
    return [
        (path, sorted(names)) for path, names in sorted(cited.items()) if len(names) > 1
    ]


def refuse_shared_files(
    batches: Mapping[str, Sequence[int]],
    issues: Mapping[int, Issue],
    allowed: Sequence[str] = (),
    tracked: Collection[str] = (),
) -> bool:
    """Whether `launch` must refuse this grouping, having printed every collision to stderr.

    Runs before the first ssh, like the label gate: a refusal here costs nothing. `allowed`
    is the `--allow-shared-file PATH` override, one path per use, for a citation that is
    context rather than an edit target — `docs/claude/claude-tooling.md` cited by three findings
    that each edit a different script. It names the file it excuses, so a wave that trips on
    a doc path cannot switch the check off for the script collision beside it; that collision
    still refuses. An excused collision still prints, so the override is on the record.
    """
    collisions = shared_files(batches, issues, tracked)
    refused = False
    for path, names in collisions:
        if path in allowed:
            warn(
                f"batches {', '.join(names)} all cite {path} — allowed by "
                "--allow-shared-file"
            )
            continue
        refused = True
        error(
            f"batches {', '.join(names)} all cite {path} — two agents editing one "
            "file is the #1798 conflict; regroup them into one batch, or pass "
            f"--allow-shared-file {path} if the citation is context rather than an edit"
        )
    return refused


def excusable(path: str) -> bool:
    """Whether `--allow-shared-file` may excuse a cross-run collision on `path`.

    Never the SOPS file, a cluster-vars file or a secret's own file. Each is one encrypted
    document, so two branches that both edit it conflict on every line and neither rebases
    over the other.
    """
    return path != SECRETS_FILE and not path.startswith(
        (CLUSTER_VARS_PREFIX, VALUES_PATH)
    )


def operator_key_homes(
    batches: Mapping[str, Sequence[int]],
    issues: Mapping[int, Issue],
    tracked: Collection[str] = (),
) -> dict[str, str]:
    """`OPERATOR_KEY_HOST`, keyed by each batch that needs the operator's age key.

    A batch needs it when one of its issues cites a file under `secrets/`, or runs the
    `ui` marker. A `secrets/` change waits on the operator's SOPS steps (`sops set`,
    `cluster_vars.py write`, `host_secrets.py sync`) in the batch's own worktree. A `ui`
    run logs in with credentials that `core.sops_extract` reads. Only `OPERATOR_KEY_HOST`
    holds the key both need.
    """
    return {
        batch: OPERATOR_KEY_HOST
        for batch, numbers in batches.items()
        if any(runs_ui_marker(issues[n].body) for n in numbers)
        or any(
            path.startswith(SECRETS_DIR)
            for path in batch_paths((issues[n] for n in numbers), tracked)
        )
    }


def runs_ui_marker(body: str) -> bool:
    """Whether `body` passes pytest a `-m` expression that selects the `ui` marker.

    `-m 'not ui and not image'`, the default `addopts`, deselects it and does not count.
    """
    for match in _MARKER_EXPRESSION.finditer(body):
        expression = next(group for group in match.groups() if group is not None)
        tokens = re.findall(r"\w+", expression)
        if any(
            token == UI_MARKER and (i == 0 or tokens[i - 1] != "not")
            for i, token in enumerate(tokens)
        ):
            return True
    return False


def _with_running_unit(tools: Tools, batches: Sequence[Batch]) -> set[tuple[str, str]]:
    """The (host, unit) of each of `batches` whose agent has not stopped.

    One read per host that holds one, with `still_running`'s rule: a host that cannot be
    read, or a unit with no block in the reply, counts as running.
    """
    running: set[tuple[str, str]] = set()
    for host in sorted({b.host for b in batches}):
        there = [("", b) for b in batches if b.host == host]
        reading = read_host(tools, host, [b for _, b in there])
        states = "" if isinstance(reading, str) else reading.unit_states
        running |= {(b.host, b.unit) for _, b in still_running(there, states)}
    return running


def refuse_live_shared_files(
    batches: Mapping[str, Sequence[int]],
    issues: Mapping[int, Issue],
    root: Path,
    repo: str,
    tools: Tools,
    allowed: Sequence[str] = (),
    tracked: Collection[str] = (),
) -> dict[str, tuple[str, ...]] | None:
    """Refuse a launch citing a file that a live batch in another run holds.

    A batch holds the files it cites, and the files its open PR has changed, while its unit
    is active or its branch has an open PR. A batch that has opened no PR holds its cited
    files only: its agent pushes when it opens the PR, so nothing it has edited is readable
    before then. A batch whose agent ended with no PR holds nothing, however long its
    worktree stands: "uncleaned" is not the rule, because a finished batch can stand for
    weeks. The new batches are compared by their cited files, having edited nothing yet.

    Reads the open PRs and their files in one `gh pr list` call, and only when another run
    has an uncleaned batch (`transport.open_pr_files` says when a PR costs a second read).
    Reads a unit's state only for a batch with no open PR that could collide, at one
    connection per host holding one. A batch
    saved before `Batch.cited_paths` existed has its issue bodies fetched, once each. Every
    read that fails refuses the launch, because it cannot tell who holds what.

    The caller holds the launch lock (`fanout_lib.launch_lock`), so no other launch can add
    a batch between this read and the caller's own manifest save.

    Args:
        batches: batch id to the issue numbers it would take.
        issues: every fetched issue by number.
        root: the manifest directory to read every run under.
        repo: the repo this launch works; a path means nothing in another repo's tree.
        tools: the process boundary.
        allowed: the `--allow-shared-file` paths. One excuses a collision on that path
            unless `excusable` rules it out, and the collision is still printed.
        tracked: the repo's tracked files, which a cited fragment resolves against.

    Returns:
        None having printed why the launch is refused. Otherwise each new batch's excused
        paths, for `Batch.excused_paths`; a batch that needed no excuse has no entry.
    """
    new = {
        batch: set(batch_paths([issues[n] for n in numbers if n in issues], tracked))
        for batch, numbers in batches.items()
    }
    standing = standing_batches(repo, root)
    if not standing or not any(new.values()):
        return {}
    edited = tools.open_pr_files(repo, {b.branch for _, b in standing})
    if edited is None:
        error(
            f"could not read the open PRs of {repo} and the files they change, so cannot "
            "tell which batches in other runs hold which files — run launch again"
        )
        return None

    def could_collide(b: Batch) -> bool:
        if b.cited_paths is None:
            return True
        held = set(b.cited_paths) | edited.get(b.branch, frozenset())
        return any(paths & held for paths in new.values())

    candidates = [(run, b) for run, b in standing if could_collide(b)]
    running = _with_running_unit(
        tools, [b for _, b in candidates if b.branch not in edited]
    )
    holders = [
        (
            run,
            b,
            "an open PR" if b.branch in edited else "an agent not read as stopped",
        )
        for run, b in candidates
        if b.branch in edited or (b.host, b.unit) in running
    ]
    collisions: list[tuple[str, str, Manifest, Batch, str, str]] = []
    for run, b, why in holders:
        cited = b.cited_paths
        if cited is None:
            try:
                cited = batch_paths(
                    [tools.gh_issue(n, repo) for n in b.issues], tracked
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                error(
                    f"could not fetch the issues of batch {b.batch} (run {run.run_id}) to "
                    f"read the files it holds: {error_text(exc)}"
                )
                return None
        held = set(cited) | edited.get(b.branch, frozenset())
        collisions += [
            (path, batch, run, b, why, "cites" if path in cited else "has edited")
            for batch, paths in new.items()
            for path in sorted(paths & held)
        ]
    excused: dict[str, set[str]] = {}
    refused = []
    for path, batch, run, b, why, how in sorted(collisions, key=lambda c: c[:2]):
        holder = (
            f"batch {b.batch} {how} it and holds it with {why} (run {run.run_id}, "
            f"orchestrator branch `{run.orchestrator_branch}`)"
        )
        if path in allowed and excusable(path):
            warn(
                f"{path}: batch {batch} cites it; {holder} — allowed by --allow-shared-file"
            )
            excused.setdefault(batch, set()).add(path)
            continue
        way_out = (
            f"pass --allow-shared-file {path} if the citation is context rather than an edit"
            if excusable(path)
            else "--allow-shared-file cannot excuse this path"
        )
        refused.append(f"{path}: batch {batch} cites it; {holder}; {way_out}")
    if not refused:
        return {batch: tuple(sorted(paths)) for batch, paths in excused.items()}
    error(
        f"{len(refused)} cited file(s) held by live batches in other runs — ask the "
        "coordinator on the orchestrator branch named to finish or release the batch, and "
        "do not clean another coordinator's run"
    )
    for line in refused:
        error(line)
    return None


def refuse_solo_only(
    batches: Mapping[str, Sequence[int]], issues: Mapping[int, Issue], repo: str
) -> bool:
    """Whether `launch` must refuse because a batch holds an issue citing the fan-out tooling.

    `next` marks such an issue `[solo-only]`. A batch that edits the pipeline runs
    under its own edited copy of the reviewer and the Stop hook, which is why
    the held-settings machinery exists. Refused before the first ssh, like the shared-file
    check, and a solo session claims and works the issue instead. `repo` is the register the
    batches come from; another repo's issue is never solo-only.
    """
    refused = False
    for batch, numbers in batches.items():
        for number in numbers:
            issue = issues.get(number)
            cited = solo_only_reasons(issue.title, issue.body, repo) if issue else []
            if not cited:
                continue
            refused = True
            error(
                f"batch {batch}: #{number} cites the fan-out tooling "
                f"({', '.join(cited)}) — it is solo-only (#3959); drop it from the batch "
                "and work it in a session of its own"
            )
    return refused
