"""The hold on a role that keeps state: the no-reset rule in `decide`, and the post `promote.py hold` sends.

THE NO-RESET RULE. In CI, `promote` cannot reach Longhorn, so resetting `prod` after a failed
revision R would apply the old image onto data R may have migrated. So when R changes the data version
of a snapshot role, a failed verification writes DEPLOY_HOLD as `<R> stateful=<names>`
and leaves `prod` on R. `<names>` are the expected names that failed or timed out, and
`unverified` when `verify` ended with no usable verdict. The value never takes C2's `failed=`
form, and only the operator clears it. `settle` writes it
and tags R's digest `held`, as H1.1b's forward-only hold does, and wins over that hold when
both apply. docs/deploy/flux-deploy-plane.md, *Snapshot roles hold without a
reset*, is the operator's view, and contracts.md C2 states it as *A hold without a reset*.

  - A tag CHANGES when its `own` digest in `digests.json` differs from `last-good`'s, or one
    side lacks it. `own` covers `cluster/<tag>/` alone, and it is the digest that renames the
    snapshot Job, so a tag whose `own` is unchanged took no snapshot for R. A bundle with no
    readable `digests.json` counts as every tag changed.
  - A tag is a SNAPSHOT ROLE when R's bundle holds `cluster/<tag>-snapshot/job.yaml`, the Job
    D5.2a renders. Its `digest8` and claims come from that Job's `SNAPSHOT_DIGEST8` and
    `SNAPSHOT_CLAIMS`, so the post names exactly the snapshots the Job took or kept.
  - A changed snapshot role is STATEFUL when its data version changed too (`_data_version`): an
    image any of its workloads runs, a claim it renders or snapshots, or its
    `snapshot.DATA_VERSION` annotation. The same versions with other settings read the same
    data, so a reset is safe. A `last-good` bundle that is missing, unreadable or lacks the
    role counts as changed.
  - The TRIGGER is a stateful role, not a failed one. A revision that gives sonarr a new image
    and breaks traefik holds without a reset too, because a reset would roll sonarr back onto
    data R may have migrated.

THE RECORD. `decide` computes it from R's bundle and `last-good`'s before `prod` moves, and
writes it under `--bundle-dir` as STATEFUL_FILE beside the bundles. It holds every changed tag,
each stateful role's `digest8` and claims, every snapshot role R renders, the soak Job's
name when R renders one, and `sha-<R>`'s manifest digest, which `decide` read from GHCR.

THE POST. `promote.py hold` runs in its own job after `settle`, once `settle` has written the
stateful hold. It posts to the deploy Discord channel:
  - the held SHA, the hold's form and how many names it holds, and that `prod` was not reset;
  - every changed tag and every Kustomization that failed or timed out, each marked as a
    snapshot role or not, so the operator can pick the runbook's branch;
  - when `soak` failed, the soak Job's name and the read-only command that prints the
    services it named;
  - for each stateful role, its `digest8`, each claim's snapshot prefix, and a command
    block in Branch 1's order: classify, two suspends, the `volume_revert.py` run, two
    resumes. Beside the classify command it prints `prod@sha256:<digest>`, the string a role
    that attempted R reads in `.status.lastAttemptedRevision`. CI cannot read the cluster, so
    there is a block for EVERY stateful role, and the classify step picks which to revert.
Discord refuses a message over `forge.DISCORD_MAX` characters, so the header takes as many
messages as its listings need, which a revision that changes every tag does, and then each
stateful role takes one message, or two when its prefixes and its block together pass
the limit. No line and no block is cut. Each block runs the revert once per claim namespace,
and the header says when the revert script is not in the tree. Any failed send
exits 1, so GitHub shows a red run.

THE SUSPENDED-CHANGED POST (D5.1d). `decide` writes `<R> suspended-changed=<tags>` itself, in
the `promote` job, and hands the value on as its `suspended_hold` output. A step after Decide
runs `promote.py hold` on it with no `--bundle-dir`, and posts one message: the hold, the tags,
that `prod` did not move, and the way out. That step holds the webhook and no token, so no
code that posts can write DEPLOY_HOLD. Later runs stop at the hold before they reach the
suspended-tag check, so only the run that wrote the hold posts it.

Like `promote.py`, this module reaches the network only through `forge.py`
(scripts/deploy_tools/tests/promote/test_promote_forge_boundary.py).

Run: uv run python scripts/deploy_tools/promote.py hold <sha> --hold '<sha> stateful=<names>'
     --bundle-dir <dir> --verdict failed --failed <names>
     uv run python scripts/deploy_tools/promote.py hold <sha> --hold '<sha> suspended-changed=<tags>'
"""

import argparse
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml

from lib import yaml_fast
from lib.cli_help import ArgumentParser, error
from lib.exit_codes import FAILED, OK, USAGE_ERROR
from lib.repo_paths import REPO

from deploy_tools import forge
from deploy_tools.changed_set import own_digests
from deploy_tools.promote_lib.prune import ReadError
from deploy_tools.promote_lib.verify_promotion import VerifyVerdict, bundle_digests
from lib.tag_kinds import split_kind
from renderer.renderer_lib.bundle import CLUSTER_DIR
from renderer.renderer_lib.snapshot import DATA_VERSION

STATEFUL_FILE = "stateful.json"
SUSPENDED = "suspended-changed="
# The environment variable the `post` job sets from the repository secret of the same name.
WEBHOOK_ENV = "DEPLOY_DISCORD_WEBHOOK"
SOAK = "soak"
RUNBOOK = "docs/recovery/drills/volume-snapshot-drills.md"
# The revert entry point each block runs. The post says when the checkout lacks it.
REVERT_SCRIPT = "scripts/backup/volume_revert.py"
_LISTING_MAX = 1500
_SNAPSHOT_JOB = re.compile(r"cluster/([a-z0-9][a-z0-9-]*)-snapshot/job\.yaml")
_SOAK_DIR = f"cluster/{SOAK}/"
_SHA = re.compile(r"[0-9a-f]{40}")
_NAMES = re.compile(r"[a-z0-9-]+(?:,[a-z0-9-]+)*")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _snapshot_job(tag: str) -> str:
    return f"{CLUSTER_DIR}/{tag}-snapshot/job.yaml"


def _jobs(raw: bytes) -> list[dict]:
    return [
        doc
        for doc in yaml_fast.safe_load_all(raw)
        if isinstance(doc, dict) and doc.get("kind") == "Job"
    ]


def snapshot_roles(bundle: dict[str, bytes]) -> dict[str, dict]:
    """Each snapshot role in `bundle`, mapped to `{"digest8": ..., "claims": [...]}`.

    Each claim is `{"name": ..., "namespace": ...}`, read from the Job's `SNAPSHOT_CLAIMS`.

    Raises:
        ReadError: a snapshot directory's `job.yaml` holds no Job whose env carries the tag,
            an 8-hex `SNAPSHOT_DIGEST8` and a JSON list of claims. A half-read role would
            print a block that reverts the wrong snapshots, so `decide` stops instead.
    """
    roles = {}
    for name in sorted(bundle):
        match = _SNAPSHOT_JOB.fullmatch(name)
        if match is None:
            continue
        tag = match.group(1)
        try:
            jobs = _jobs(bundle[name])
            container = jobs[0]["spec"]["template"]["spec"]["containers"][0]
            env = {e["name"]: e["value"] for e in container["env"] if "value" in e}
            claims = json.loads(env["SNAPSHOT_CLAIMS"])
            digest8 = env["SNAPSHOT_DIGEST8"]
        except (IndexError, KeyError, TypeError, ValueError) as err:
            raise ReadError(f"{name}: the snapshot Job is unreadable: {err!r}") from err
        if (
            env.get("SNAPSHOT_TAG") != tag
            or not re.fullmatch(r"[0-9a-f]{8}", str(digest8))
            or not isinstance(claims, list)
            or not all(
                isinstance(c, dict)
                and isinstance(c.get("name"), str)
                and isinstance(c.get("namespace"), str)
                for c in claims
            )
        ):
            raise ReadError(
                f"{name}: the snapshot Job does not carry {tag}'s tag, an 8-hex digest8 "
                "and a list of claims"
            )
        roles[tag] = {
            "digest8": digest8,
            "claims": [
                {"name": c["name"], "namespace": c["namespace"]} for c in claims
            ],
        }
    return roles


def _data_version(bundle: dict[str, bytes], tag: str) -> frozenset[tuple[str, str]]:
    """What of `tag` in `bundle` decides which data its workloads can read, as (kind, value).

    Raises:
        yaml.YAMLError: a manifest of the tag is not YAML.
        ReadError: its snapshot Job is unreadable (`snapshot_roles`).
    """
    found: set[tuple[str, str]] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            meta = node.get("metadata")
            if node.get("kind") == "PersistentVolumeClaim" and isinstance(meta, dict):
                found.add(("claim", str(meta.get("name"))))
            for key, value in node.items():
                if key in ("image", DATA_VERSION) and isinstance(value, str):
                    found.add((key, value))
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for name in sorted(bundle):
        if name.startswith(f"{CLUSTER_DIR}/{tag}/") and name.endswith(".yaml"):
            for doc in yaml_fast.safe_load_all(bundle[name]):
                walk(doc)
    own = {n: raw for n, raw in bundle.items() if n == _snapshot_job(tag)}
    for role in snapshot_roles(own).values():
        found.update(("snapshot", claim["name"]) for claim in role["claims"])
    return frozenset(found)


def _same_data(
    target: dict[str, bytes], base: dict[str, bytes] | None, tag: str
) -> bool:
    """Whether `tag` reads the same data in both bundles; False when `base` cannot say."""
    if base is None or _snapshot_job(tag) not in base:
        return False
    try:
        before = _data_version(base, tag)
    except yaml.YAMLError, ReadError:
        return False
    return before == _data_version(target, tag)


def soak_job(bundle: dict[str, bytes]) -> str:
    """The name of the soak Job R's bundle renders under `cluster/soak/`, or "" for none."""
    for name in sorted(bundle):
        if name.startswith(_SOAK_DIR) and name.endswith(".yaml"):
            for job in _jobs(bundle[name]):
                found = str((job.get("metadata") or {}).get("name", ""))
                if found.startswith(f"{SOAK}-"):
                    return found
    return ""


def changed_tags(target: object, base: object | None) -> tuple[list[str], str]:
    """The names whose `own` digest differs between two parsed `digests.json`, and why all.

    Returns `(names, widened)`. `widened` is "" when the digests decided, else why every
    name in R counts as changed: R or `last-good` has no readable `digests.json`, or there is
    no `last-good` yet.
    """
    ours, theirs = own_digests(target), own_digests(base)
    ours.pop("_unclassified", None)
    theirs.pop("_unclassified", None)
    if not ours or base is None or not theirs:
        why = "R has no readable digests.json" if not ours else "last-good has none"
        return sorted(ours), why
    names = ours.keys() | theirs.keys()
    return sorted(n for n in names if ours.get(n) != theirs.get(n)), ""


def record(
    target: dict[str, bytes], base: dict[str, bytes] | None, digest: str
) -> dict:
    """The stateful record for R: what the post prints, and `stateful`, the roles that trigger.

    Args:
        target: R's bundle files.
        base: `last-good`'s bundle files, or None when there is no `last-good`.
        digest: `sha-<R>`'s manifest digest, as `decide` read it from GHCR.

    Raises:
        ReadError: a snapshot Job in R's bundle is unreadable (`snapshot_roles`).
    """
    roles = snapshot_roles(target)
    changed, widened = changed_tags(bundle_digests(target), bundle_digests(base))
    if widened:
        # Unknown changes count every snapshot role as changed: the side that never resets.
        changed = sorted(set(changed) | set(roles))
    stateful = [
        tag
        for tag in changed
        if tag in roles and (widened or not _same_data(target, base, tag))
    ]
    return {
        "digest": digest,
        "changed": changed,
        "widened": widened,
        "snapshot_roles": sorted(roles),
        "stateful": {tag: roles[tag] for tag in stateful},
        "soak_job": soak_job(target),
    }


def write(directory: Path, found: dict) -> None:
    """Write the record under `directory` as STATEFUL_FILE.

    Raises:
        OSError: the write failed.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / STATEFUL_FILE).write_text(
        json.dumps(found, sort_keys=True) + "\n", encoding="utf-8"
    )


@dataclass(frozen=True)
class StatefulRecord:
    """The record `decide` wrote beside R's bundles, as `read` parsed it for the post.

    Attributes:
        digest: `sha-<R>`'s manifest digest, `sha256:` and 64 hex.
        changed: every changed name, as `decide` sorted them.
        snapshot_roles: every snapshot role R's bundle renders.
        stateful: each snapshot role whose data version changed, mapped to its `digest8` and
            claims in `snapshot_roles`'s shape. Never empty.
        soak_job: the soak Job R's bundle renders, or "" for none.
        widened: why every name counts as changed, or "" when the digests decided it.
    """

    digest: str
    changed: tuple[str, ...]
    snapshot_roles: frozenset[str]
    stateful: Mapping[str, dict]
    soak_job: str
    widened: str


def _names(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(n, str) for n in value)


def _role(value: object) -> bool:
    """Whether `value` has the shape `snapshot_roles` gives one role."""
    return (
        isinstance(value, dict)
        and isinstance(value.get("digest8"), str)
        and isinstance(value.get("claims"), list)
        and all(
            isinstance(c, dict)
            and isinstance(c.get("name"), str)
            and isinstance(c.get("namespace"), str)
            for c in value["claims"]
        )
    )


def read(directory: Path) -> StatefulRecord:
    """The record `decide` wrote under `directory`.

    Raises:
        ValueError: the file is missing, not JSON, or lacks a field the post prints, or a
            field has the wrong shape. The post then fails red rather than posting blocks it
            cannot fill.
    """
    path = directory / STATEFUL_FILE
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except OSError as err:
        raise ValueError(f"{path}: {err}") from err
    fields = ("digest", "changed", "snapshot_roles", "stateful", "soak_job")
    if not isinstance(found, dict) or any(f not in found for f in fields):
        raise ValueError(f"{path} lacks one of {fields}")
    if not _DIGEST.fullmatch(str(found["digest"])):
        raise ValueError(f"{STATEFUL_FILE}: digest {found['digest']!r} is not sha256")
    stateful, widened = found["stateful"], found.get("widened", "")
    if (
        not _names(found["changed"])
        or not _names(found["snapshot_roles"])
        or not isinstance(stateful, dict)
        or not all(_role(role) for role in stateful.values())
        or not isinstance(found["soak_job"], str)
        or not isinstance(widened, str)
    ):
        raise ValueError(f"{path}: a field does not have the shape `record` writes")
    if not stateful:
        raise ValueError(f"{STATEFUL_FILE} names no stateful role")
    return StatefulRecord(
        digest=found["digest"],
        changed=tuple(found["changed"]),
        snapshot_roles=frozenset(found["snapshot_roles"]),
        stateful=stateful,
        soak_job=found["soak_job"],
        widened=widened,
    )


def _patch(name: str, suspend: bool) -> str:
    body = json.dumps({"spec": {"suspend": suspend}}, separators=(",", ":"))
    return (
        f"sudo k3s kubectl -n flux-system patch kustomization {name} --type merge "
        f"--field-manager=homelab-operator -p '{body}'"
    )


def prefix(tag: str, digest8: str, claim: str) -> str:
    """A claim's snapshot prefix, by the rule `renderer_lib/snapshot.py:snapshot_name` uses."""
    short = claim.removeprefix(f"{tag}-") or claim
    return f"autodeploy-{tag}-{digest8}-{short}-"


def comparison(digest: str) -> str:
    """The string `.status.lastAttemptedRevision` reads on a role that attempted R."""
    return f"prod@{digest}"


def block(tag: str, role: dict, digest: str) -> str:
    """One stateful role's commands, in Branch 1's order, as a fenced block."""
    namespaces: dict[str, list[str]] = {}
    for claim in role["claims"]:
        namespaces.setdefault(claim["namespace"], []).append(claim["name"])
    # One run per namespace, because the script reverts every claim in its `--namespace`.
    reverts = [
        f"sudo .venv/bin/python -B {REVERT_SCRIPT} --service {tag} "
        f"--namespace {namespace} --sha {role['digest8']} "
        + " ".join(f"--claim {name}" for name in names)
        + " --apply"
        for namespace, names in sorted(namespaces.items())
    ]
    lines = [
        "```",
        f"# 1. classify: {tag} attempted R only when this prints {comparison(digest)}",
        f"kubectl -n flux-system get kustomization {tag} -o "
        "jsonpath='{.status.lastAttemptedRevision}'",
        "# 2. suspend, before any revert",
        _patch(f"{tag}-snapshot", True),
        _patch(tag, True),
        "# 3. revert the volumes",
        *reverts,
        "# 4. resume, only after the reset_to_last_good dispatch and its OCIRepository wait",
        _patch(f"{tag}-snapshot", False),
        _patch(tag, False),
        "```",
    ]
    return "\n".join(lines)


def _mark(name: str, snapshot: Iterable[str]) -> str:
    tag = split_kind(name)[0]
    if tag in snapshot:
        return (
            f"{name} (snapshot role {tag})"
            if tag != name
            else f"{name} (snapshot role)"
        )
    return f"{name} (not a snapshot role)"


def _listing(label: str, names: list[str]) -> list[str]:
    """`<label>: <names>` as one line, or as numbered lines of at most _LISTING_MAX each."""
    lines, current = [], ""
    for name in names:
        if current and len(current) + 2 + len(name) > _LISTING_MAX:
            lines.append(current)
            current = name
        else:
            current = f"{current}, {name}" if current else name
    lines.append(current)
    if len(lines) == 1:
        return [f"{label}: {lines[0]}"]
    return [f"{label} ({n}/{len(lines)}): {line}" for n, line in enumerate(lines, 1)]


def _pack(marker: str, lines: list[str]) -> list[str]:
    """`lines` joined into as few messages as fit `forge.DISCORD_MAX`, never splitting one."""
    posts, current = [], ""
    for line in lines:
        if current and len(current) + 1 + len(line) > forge.DISCORD_MAX:
            posts.append(current)
            current = f"{marker} (continued)\n{line}"
        else:
            current = f"{current}\n{line}" if current else line
    posts.append(current)
    return posts


def messages(
    target: str,
    hold: str,
    verdict: VerifyVerdict | None,
    failed: list[str],
    found: StatefulRecord,
    script_present: bool = True,
) -> list[str]:
    """The post: the header, then one message per stateful role.

    The header takes as many messages as its listings need: a revision whose `changed` holds
    every tag must still post. A role whose prefixes and block together pass
    `forge.DISCORD_MAX` takes two messages.

    Args:
        target: R, the held commit.
        hold: the DEPLOY_HOLD value `settle` wrote.
        verdict: `verify`'s verdict, or None when verify ended with none.
        failed: the names `verify` printed as failed or timed out.
        found: the record `decide` wrote (`read`).
        script_present: whether REVERT_SCRIPT is in the checkout; the header says when not.
    """
    snapshot = found.snapshot_roles
    stateful = found.stateful
    marker = f"promote hold {target[:8]}:"
    changed = [_mark(n, snapshot) for n in found.changed] or ["none"]
    if found.widened:
        changed.append(f"(every name counts as changed: {found.widened})")
    if verdict == VerifyVerdict.FAILED and failed:
        failing = [_mark(n, snapshot) for n in failed]
    else:
        failing = ["none named, because verify ended with no verdict"]
    # The value's names alone can pass Discord's limit. The listings below carry every one.
    form, _, names = hold.partition("=")
    header = [
        f"{marker} DEPLOY_HOLD set to `{form}=` and {len(names.split(','))} name(s). prod was "
        f"NOT reset and stays on sha-{target}, because it changes the version or the claims of "
        "a snapshot role.",
        *_listing("Changed snapshot roles", sorted(stateful)),
        *_listing("Changed tags", changed),
        *_listing("Failed or timed out", failing),
    ]
    if not script_present:
        header.append(
            f"{REVERT_SCRIPT} is not in this checkout, so step 3 of each block cannot run "
            "until it lands. Suspend, then wait for it before any reset."
        )
    if SOAK in failed:
        job = found.soak_job
        if job:
            header += [
                f"soak failed. Its Job is {job}; this prints the services it named:",
                f"```\nkubectl -n flux-system get pods -l job-name={job} -o "
                "jsonpath='{.items[*].status.containerStatuses[0].state.terminated.message}'"
                "\n```",
            ]
        else:
            header.append("soak failed, and R's bundle renders no soak Job to read.")
    header.append(
        f"Pick the branch in {RUNBOOK} from these reads, before any reset. Branch 1 runs "
        "each block below whose classify step prints the comparison string; the reset "
        "(reset_to_last_good) runs once, between every block's step 3 and any step 4. "
        "Clearing DEPLOY_HOLD is operator-only."
    )
    posts = _pack(marker, header)
    for tag in sorted(stateful):
        role = stateful[tag]
        state = "FAILED" if any(split_kind(n)[0] == tag for n in failed) else "changed"
        info = [
            f"{marker} snapshot role {tag} ({state}), digest8 {role['digest8']}",
            f"Compare its classify output with: {comparison(found.digest)}",
            "Snapshot prefix per claim:",
            *(
                f"- {c['name']} ({c['namespace']}): "
                f"{prefix(tag, role['digest8'], c['name'])}"
                for c in role["claims"]
            ),
        ]
        whole = "\n".join(info) + "\n" + block(tag, role, found.digest)
        if len(whole) <= forge.DISCORD_MAX:
            posts.append(whole)
        else:
            # A role with many claims splits between its prefixes and its block, never inside the
            # block.
            posts += [
                "\n".join(info),
                f"{marker} {tag}'s commands:\n" + block(tag, role, found.digest),
            ]
    return posts


def suspended_message(target: str, hold: str, tags: list[str]) -> str:
    """The one message for the hold `decide` wrote because R changes a suspended tag."""
    return (
        f"promote hold {target[:8]}: DEPLOY_HOLD set to `{hold}`. prod did not move to "
        f"sha-{target}, because it changes {', '.join(tags)}, suspended at last-good and at "
        "it, so the change would apply nothing until the resume.\n"
        "The way out: merge a commit that reverts the change or resumes the tag, then clear "
        "DEPLOY_HOLD (operator-only). A clear without either holds again at the next "
        "decide. docs/deploy/flux-deploy-plane.md, *Stopping one service: `flux_suspend`*, has the rule."
    )


def verify_verdict(value: str) -> VerifyVerdict | None:
    """`--verdict`'s value: None for "", which promote.yml passes when verify wrote no output.

    Raises:
        ValueError: any other value outside VerifyVerdict, which argparse refuses.
    """
    return VerifyVerdict(value) if value else None


def add_parser(
    commands: argparse._SubParsersAction[ArgumentParser],
) -> None:
    """Add the `hold` subcommand to `promote.py`'s subparsers."""
    cmd = commands.add_parser(
        "hold",
        help="post the stateful hold settle wrote, or the suspended-changed hold decide "
        "wrote, to the deploy Discord channel",
    )
    cmd.add_argument("target", help="R, the held commit")
    cmd.add_argument("--hold", required=True, help="the DEPLOY_HOLD value written")
    cmd.add_argument(
        "--bundle-dir",
        type=Path,
        help="where decide wrote its record; required for a stateful hold",
    )
    cmd.add_argument(
        "--verdict",
        type=verify_verdict,
        default=None,
        help=f"verify's verdict: {', '.join(VerifyVerdict)}, or empty for none",
    )
    cmd.add_argument("--failed", default="", help="verify's failed names, comma-joined")


def run(args: argparse.Namespace, post: Callable[[str], None]) -> int:
    """`promote.py hold`: build the post for the hold's form, send each message.

    A stateful hold reads the record under `--bundle-dir`. A suspended-changed hold reads
    nothing: its value names the tags.

    Returns FAILED when the record is unreadable or any send fails, so the run reads red.
    """
    tags = args.hold.removeprefix(f"{args.target} {SUSPENDED}")
    if (
        _SHA.fullmatch(args.target)
        and args.hold.startswith(f"{args.target} {SUSPENDED}")
        and _NAMES.fullmatch(tags)
    ):
        posts = [suspended_message(args.target, args.hold, tags.split(","))]
        return _send(args.target, posts, post)
    if (
        not _SHA.fullmatch(args.target)
        or not args.hold.startswith(f"{args.target} stateful=")
        or args.bundle_dir is None
    ):
        error(
            "hold takes R's 40-hex SHA and its suspended-changed hold, or its stateful "
            f"hold with --bundle-dir, not {args.hold!r}"
        )
        return USAGE_ERROR
    failed = args.failed.split(",") if _NAMES.fullmatch(args.failed) else []
    try:
        found = read(args.bundle_dir)
    except ValueError as err:
        error(f"hold: {err}")
        return FAILED
    present = (REPO / REVERT_SCRIPT).is_file()
    posts = messages(args.target, args.hold, args.verdict, failed, found, present)
    return _send(args.target, posts, post)


def _send(target: str, posts: list[str], post: Callable[[str], None]) -> int:
    """Send each message in order; FAILED at the first send that fails."""
    for n, content in enumerate(posts, 1):
        try:
            post(content)
        except forge.ForgeError as err:
            error(f"hold: message {n} of {len(posts)} was not posted: {err}")
            return FAILED
    print(f"promote.py: posted the hold for {target} in {len(posts)} messages")
    return OK
