#!/usr/bin/env python3
"""Which roles exist under ``k8s/roles/``, and which of them each reader skips.

``role_dirs`` is the one census of a role tree for code under ``scripts/``: every reader
that lists the roles calls it and passes the names it skips as ``exclude``.
``SKIP_ROLES`` is the half other guards ask about
(``scripts/validate/tests/renders/test_skip_roles_hold.py``,
``scripts/diagnostics/probe_lib/health.py``), which is why it is in its own module rather
than private to the validator.

``K8S_ROLES`` comes from ``lib.repo_paths`` rather than being derived a second time here.
"""

import dataclasses
import functools
import os
import re
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path

import yaml

from lib import yaml_fast
from lib.json_types import JsonObject, as_object
from lib.k8s_role_callers import role_callers
from lib.repo_paths import K8S_ROLES, K8S_SERVICES, builder_constant

__all__ = [
    "K8S_ROLES",
    "RoleDefaults",
    "RoleDefaultsError",
    "ROLLOUT_TIMEOUT_DEFAULT",
    "SKIP_ROLES",
    "declared_secret_file",
    "is_leftover_dir",
    "carries_prune_label",
    "k8s_autodeploy_denylist",
    "k8s_entries",
    "non_manifest_documents",
    "role_callers",
    "resolved_manifest_files",
    "role_defaults",
    "role_dirs",
]


def is_leftover_dir(path: Path | str) -> bool:
    """Whether `path` is a retired role's debris: no file left but compiled Python.

    checkout-sync's fast-forward removes a retired role's tracked files, but a gitignored
    `__pycache__/` left by a pytest run keeps `roles/<plane>/<role>/` on disk. A walker that
    read that shell as a role would render it, census it or credit it.

    The predicate is "nothing real is left", not "it looks like a role" (no `tasks/`, no
    `defaults/`). A shape test would skip a genuine role that carries neither directory, and
    `k8s_autodeploy_denylist` would then leave it off the list. A real role always holds at
    least one non-`.pyc` file.

    An EMPTY directory is not debris. git removes a directory the moment its last tracked file
    goes, so one exists only because a person or a script made it, which is worth failing on.
    """
    found_debris = False
    for dirpath, dirnames, filenames in os.walk(path):
        if os.path.basename(dirpath) == "__pycache__":
            dirnames[:] = []
            found_debris = found_debris or bool(filenames)
            continue
        for name in filenames:
            if not name.endswith(".pyc"):
                return False
            found_debris = True
    return found_debris


def role_dirs(roles_dir: Path = K8S_ROLES, exclude: Collection[str] = ()) -> list[Path]:
    """Every real role directory under `roles_dir`, sorted, minus the names in `exclude`.

    A retired role's debris is always dropped (`is_leftover_dir`). `exclude` is how a reader
    states the roles it skips on purpose: the validator passes `SKIP_ROLES`. `roles_dir` may be
    any plane's tree, so the setup-role readers walk through here too.
    """
    return sorted(
        d
        for d in roles_dir.iterdir()
        if d.is_dir() and d.name not in exclude and not is_leftover_dir(d)
    )


def k8s_autodeploy_denylist(roles_dir: Path | str = K8S_ROLES) -> list[str]:
    """The k8s roles declaring `k8s_autodeploy: false`, sorted.

    Renovate may automerge an image bump only for a role this list leaves out, and the lander
    (`land_renovate_pr.py`) refuses a PR under a role it names. A role absent from the list is
    therefore eligible, so anything this cannot read with certainty raises rather than drop out.

    Args:
        roles_dir: the directory holding one subdirectory per k8s role.

    Raises:
        ValueError: a role declares no boolean stance or no reason, its defaults cannot be
            read, an entry is not a directory, or the list is empty.
    """
    roles_dir = Path(roles_dir)
    if not roles_dir.is_dir():
        raise ValueError(f"k8s_autodeploy_denylist: no such directory: {roles_dir}")

    denied = []
    for entry in sorted(roles_dir.iterdir()):
        role = entry.name
        if role.startswith(".") or role == "__pycache__":
            continue
        if not entry.is_dir():
            raise ValueError(
                f"k8s_autodeploy_denylist: '{entry}' is not a directory. Every entry under "
                f"k8s/roles/ must be a real role directory declaring `k8s_autodeploy`; a "
                f"dangling symlink is one likely cause."
            )
        if is_leftover_dir(entry):
            continue

        path = entry / "defaults" / "main.yml"
        if not path.is_file():
            raise ValueError(
                f"k8s_autodeploy_denylist: role '{role}' has no defaults/main.yml and so "
                f"declares no `k8s_autodeploy` stance. Add one (copy the shape from a "
                f"sibling role)."
            )
        try:
            data = yaml_fast.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise ValueError(
                f"k8s_autodeploy_denylist: cannot read '{role}' defaults ({path}): {exc}"
            ) from exc

        if not isinstance(data, dict) or "k8s_autodeploy" not in data:
            raise ValueError(
                f"k8s_autodeploy_denylist: role '{role}' does not set `k8s_autodeploy` in "
                f"{path}. Every role under k8s/roles/ must declare whether Renovate may "
                f"automerge its image bumps."
            )
        value = data["k8s_autodeploy"]
        if not isinstance(value, bool):
            raise ValueError(
                f"k8s_autodeploy_denylist: role '{role}' sets `k8s_autodeploy: {value!r}`, "
                f"which is not a boolean. Use true or false."
            )
        reason = data.get("k8s_autodeploy_reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f"k8s_autodeploy_denylist: role '{role}' sets `k8s_autodeploy` but no "
                f"`k8s_autodeploy_reason`. A bare boolean cannot be audited."
            )
        if value is False:
            denied.append(role)

    if not denied:
        raise ValueError(
            f"k8s_autodeploy_denylist: derived an EMPTY denylist from {roles_dir}, which "
            "means the derivation is broken."
        )
    return denied


# Helper roles, which no service entry names. None has a builder, and
# `test_skip_roles_hold.py` holds that, so a role that grows one stops being exempt.
SKIP_ROLES = {
    # Applies one Longhorn Snapshot CR per claim, which the renderer builds
    # (`scripts/renderer/tests/bundle/test_renderer_snapshot.py`).
    "volume-snapshot",
    # declares sonarr's/radarr's Discord Connect notification over the app's own API — a row in
    # the app's database, which no manifest can express
    "arr-notification",
    # Holds the defaults of every image build. The renderer writes each build's context
    # (`scripts/renderer/builders/image_context.py:context_data`).
    "image-builder",
}


def non_manifest_documents(docs: Iterable[object]) -> list:
    """The parsed documents of a rendered manifest file that are not Kubernetes objects.

    A manifest renders one object per document, each carrying `kind`. A dict without one, a
    list, or a scalar is app config written as a manifest. An empty document (`None`) is not
    counted.
    """
    return [
        d for d in docs if d is not None and not (isinstance(d, dict) and "kind" in d)
    ]


def k8s_entries(services: Path = K8S_SERVICES) -> dict[str, dict]:
    """The entries of the service list `services`, keyed by service name."""
    from lib.render_guard import k8s_services

    return {e["name"]: e for e in k8s_services(services)}


def k8s_tags(services: Path = K8S_SERVICES) -> set[str]:
    """Every deploy tag of a k8s entry in `services`, each one Flux applies (C4).

    The tags rather than the entry names: an entry that declares `tags` is selected by each of
    them, and its name need not be one.
    """
    from lib.render_guard import entry_tags

    return {
        tag for entry in k8s_entries(services).values() for tag in entry_tags(entry)
    }


# The Flux timeout of a role that sets no timeout of its own.
ROLLOUT_TIMEOUT_DEFAULT = "600s"

# The containers_list key that earns a role each default file its builder must write.
SHARED_DEFAULT_TRIGGERS = {"service.yaml": "port", "ingressroute.yaml": "hostname"}


def _real_entry(role: str) -> dict:
    """`role`'s containers_list entry in the k8s host's vars, or {} when it has none."""
    return _cached_k8s_entries().get(role, {})


@functools.cache
def _cached_k8s_entries() -> dict[str, dict]:
    return k8s_entries()


def resolved_manifest_files(
    role: str, k8s_roles: Path | None = None, entry: Mapping[str, object] | None = None
) -> set[str]:
    """The shared default files `role`'s builder must write.

    They are `service.yaml` and `ingressroute.yaml` when its containers_list entry carries a
    `port` or a `hostname`, minus those its builder's `OMITTED_DEFAULTS` lists.

    `entry` is the containers_list entry. Omitted, it is read from the k8s host's vars for the
    real tree, and taken as `{}` for any other `k8s_roles`, whose caller holds its own entries
    and passes the one it means.
    """
    roles_dir = Path(k8s_roles or K8S_ROLES)
    if entry is None:
        entry = _real_entry(role) if roles_dir == K8S_ROLES else {}
    earned = {
        basename for basename, key in SHARED_DEFAULT_TRIGGERS.items() if key in entry
    }
    none: list[str] = []
    return earned - set(builder_constant(roles_dir / role, "OMITTED_DEFAULTS", none))


def carries_prune_label(role_dir: Path) -> bool:
    """Whether each document of the role at `role_dir` carries `homelab/role`.

    True unless its builder sets `PRUNE_LABEL = False`.
    """
    return builder_constant(role_dir, "PRUNE_LABEL", True)


def declared_secret_file(name: str) -> str:
    """The file a `render_secrets` entry named `name` renders to: `secret-<name>.yaml`."""
    return f"secret-{name}.yaml"


class RoleDefaultsError(ValueError):
    """A role's `defaults/main.yml` that cannot be read, or sets a field to a non-literal."""


@dataclasses.dataclass(frozen=True)
class RoleDefaults:
    """The fields a role sets on its Flux Kustomizations, in `defaults/main.yml` but for one.

    C3 *Per-role fields* lets a role set them (H1.1a). `flux_files` in
    `renderer_lib/bundle.py` decides which Kustomization each one reaches.

    Attributes:
        prune: `flux_prune`; False renders `prune: false` on `<tag>` alone. A plumbing tag
            sets it, so a render that drops an object leaves it serving
            (docs/deploy/flux-deploy-plane.md, *Plumbing tags are never pruned*).
        suspend: `flux_suspend`; True renders `suspend: true` on every kind (C3
            *Suspension*, D5.1b), because a suspended role runs none of its Jobs either.
        timeout: `flux_timeout`, else the builder's `ROLLOUT_TIMEOUT`, rendered as `timeout`
            on `<tag>` and `<tag>-deferred`; None takes the bundle's default. A builder also
            reads `ROLLOUT_TIMEOUT` as its Deployments' `progressDeadlineSeconds`, and
            `flux_timeout` is for a role whose Kustomization waits longer than its rollout
            does (H6.1b).
        snapshot_pvcs: `k8s_autodeploy_snapshot_pvcs`, sorted: the claims the manifests role
            snapshots before each apply. A non-empty tuple calls for `<tag>-snapshot`
            (D5.2a), so `digests.json`'s `claims` and the publish census
            (`deploy_tools/bundle_census.py`) read this one field.
        snapshot_migrators: `flux_snapshot_migrators`, each snapshot claim whose data another
            pod migrates over the network, mapped to the container that does. The snapshot
            Job records that container's image as the claim's app image.
        health_check_exprs: `flux_health_check_exprs`, written as `spec.healthCheckExprs` on
            `<tag>` alone (H6.1b).
        prepull_timeout: `flux_prepull_timeout`, which alone calls for `<tag>-prepull` and
            is that Kustomization's `timeout`; None renders no pre-pull.
        prepull_workloads: `flux_prepull_workloads`, the workloads `<tag>-prepull` pulls
            for; None pulls for all. A role sets it only beside `flux_prepull_timeout`.
        cronjob_gates: `flux_cronjob_gates`, each CronJob the role renders mapped to its
            gate's class, `{kind: verify}` or `{kind: mutation, rerun_safe:
            <path>::<function>}`. A gate calls for `<tag>-verify`, which holds the gate Job
            `cronjob_gate.py` copies from the CronJob.
        verify_after: `flux_verify_after`, sorted: the other tags whose rolled workload the
            role's verify Jobs probe, so `<tag>-verify` waits on each one's last
            Kustomization too. crowdsec names `traefik`, because its ban proof reads the edge.
    """

    prune: bool = True
    suspend: bool = False
    timeout: str | None = None
    snapshot_pvcs: tuple[str, ...] = ()
    snapshot_migrators: dict[str, str] = dataclasses.field(default_factory=dict)
    health_check_exprs: tuple[dict, ...] = ()
    prepull_timeout: str | None = None
    prepull_workloads: tuple[str, ...] | None = None
    cronjob_gates: dict[str, dict] = dataclasses.field(default_factory=dict)
    verify_after: tuple[str, ...] = ()


# A Go duration as Flux parses `spec.timeout`, such as `600s` or `1h30m`.
_DURATION = re.compile(r"(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h))+")


# A duration of whole hours, minutes and seconds, the form `chained_timeout.seconds` reads.
WHOLE_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


_CHECK_KEYS = frozenset({"apiVersion", "kind", "inProgress", "failed", "current"})


_GATE_KINDS = frozenset({"verify", "mutation"})


def _bool(defaults: JsonObject, key: str, default: bool) -> bool:
    value = defaults.get(key, default)
    if not isinstance(value, bool):
        raise RoleDefaultsError(f"{key} is {value!r}, not a literal bool")
    return value


def _duration(
    defaults: JsonObject, key: str, example: str, grammar: re.Pattern = _DURATION
) -> str | None:
    value = defaults.get(key)
    if value is not None and not (
        isinstance(value, str) and value and grammar.fullmatch(value)
    ):
        raise RoleDefaultsError(
            f"{key} is {value!r}, not a literal duration such as {example}, so its "
            "Kustomization timeout cannot be read"
        )
    return value


def _rollout_timeout(role_dir: Path) -> str | None:
    """The builder's `ROLLOUT_TIMEOUT`, None for a role that sets none."""
    try:
        value = builder_constant(role_dir, "ROLLOUT_TIMEOUT", "")
    except (SyntaxError, ValueError) as err:
        raise RoleDefaultsError(str(err)) from err
    return _duration({"ROLLOUT_TIMEOUT": value or None}, "ROLLOUT_TIMEOUT", "900s")


def _snapshot_pvcs(defaults: JsonObject) -> tuple[str, ...]:
    value = defaults.get("k8s_autodeploy_snapshot_pvcs")
    if value is not None and not isinstance(value, list):
        raise RoleDefaultsError(
            f"k8s_autodeploy_snapshot_pvcs is {value!r}, not a literal list"
        )
    return tuple(sorted(str(claim) for claim in value or []))


def _snapshot_migrators(defaults: JsonObject) -> dict[str, str]:
    value = defaults.get("flux_snapshot_migrators")
    if value is None:
        return {}
    claims = _snapshot_pvcs(defaults)
    if not (
        isinstance(value, dict)
        and value
        and all(claim in claims for claim in value)
        and all(isinstance(name, str) and name for name in value.values())
    ):
        raise RoleDefaultsError(
            f"flux_snapshot_migrators is {value!r}, not a non-empty mapping of claims in "
            "k8s_autodeploy_snapshot_pvcs to container names"
        )
    return {str(claim): str(name) for claim, name in value.items()}


def _health_check_exprs(defaults: JsonObject) -> tuple[dict, ...]:
    """The role's `flux_health_check_exprs`, refusing one that holds a Jinja expression.

    Flux can reconcile `<tag>` at a new revision before the root Kustomization applies that
    revision's `<tag>` spec. The running health check then keeps the old expressions until
    its timeout, so a value that changes with the revision never matches. An
    expression reads such a value from the object it judges.
    """
    raw = defaults.get("flux_health_check_exprs")
    if raw is None:
        return ()
    if not (isinstance(raw, list) and all(isinstance(item, dict) for item in raw)):
        raise RoleDefaultsError(
            f"flux_health_check_exprs is {raw!r}, not a list of mappings"
        )
    checks = []
    for item in (entry for entry in raw if isinstance(entry, dict)):
        if not {"apiVersion", "current"} <= set(item) or set(item) - _CHECK_KEYS:
            raise RoleDefaultsError(
                f"flux_health_check_exprs item {sorted(item)} is not a CustomHealthCheck"
            )
        check = {k: str(v) for k, v in item.items()}
        templated = sorted(k for k, v in check.items() if "{{" in v or "{%" in v)
        if templated:
            raise RoleDefaultsError(
                f"flux_health_check_exprs templates {templated}; read the value from the "
                "judged object, because a running health check keeps the old expression"
            )
        checks.append(check)
    return tuple(checks)


def _prepull_workloads(defaults: JsonObject) -> tuple[str, ...] | None:
    value = defaults.get("flux_prepull_workloads")
    if value is None:
        return None
    if not (
        isinstance(value, list)
        and value
        and all(isinstance(name, str) and name for name in value)
    ):
        raise RoleDefaultsError(
            f"flux_prepull_workloads is {value!r}, not a non-empty list of workload names, "
            "so its pre-pull cannot be scoped"
        )
    if "flux_prepull_timeout" not in defaults:
        raise RoleDefaultsError(
            "flux_prepull_workloads is set with no flux_prepull_timeout, so no pre-pull "
            "renders for the names to scope"
        )
    return tuple(str(name) for name in value)


def _gate_problems(value: object) -> list[str]:
    """Why `value` is not a literal `flux_cronjob_gates` mapping, empty when it is one."""
    if not isinstance(value, dict) or not value:
        return [
            f"{value!r} is not a non-empty mapping of CronJob names to gate classes"
        ]
    problems = []
    for name, gate in value.items():
        if not isinstance(gate, dict) or gate.get("kind") not in _GATE_KINDS:
            problems.append(f"{name}: {gate!r} names no kind of {sorted(_GATE_KINDS)}")
            continue
        extra = set(gate) - {"kind", "rerun_safe"}
        rerun = gate.get("rerun_safe")
        if extra:
            problems.append(f"{name}: unknown keys {sorted(extra)}")
        elif gate["kind"] == "mutation" and not (
            isinstance(rerun, str) and "::" in rerun
        ):
            problems.append(
                f"{name}: a mutation gate names its rerun_safe test as <path>::<function>"
            )
        elif gate["kind"] == "verify" and rerun is not None:
            problems.append(
                f"{name}: a verify gate never re-runs, so takes no rerun_safe"
            )
    return problems


def _cronjob_gates(defaults: JsonObject) -> dict[str, dict]:
    value = defaults.get("flux_cronjob_gates")
    if value is None:
        return {}
    wrong = _gate_problems(value)
    if wrong:
        raise RoleDefaultsError(
            "; ".join(f"flux_cronjob_gates: {line}" for line in wrong)
        )
    return {
        str(name): dict(as_object(gate, f"flux_cronjob_gates {name}"))
        for name, gate in as_object(value, "flux_cronjob_gates").items()
    }


def _verify_after(defaults: JsonObject, tag: str) -> tuple[str, ...]:
    value = defaults.get("flux_verify_after")
    if value is None:
        return ()
    if not (
        isinstance(value, list)
        and value
        and all(isinstance(name, str) and name and name != tag for name in value)
    ):
        raise RoleDefaultsError(
            f"flux_verify_after is {value!r}, not a literal non-empty list of other "
            "tags' names"
        )
    return tuple(sorted({str(name) for name in value}))


@functools.cache
def _role_defaults(roles: Path, tag: str) -> RoleDefaults:
    """`tag`'s `RoleDefaults`, loaded once per role tree; a role with no file sets none.

    Raises:
        RoleDefaultsError: The file does not parse, or a field is not a literal of its type.
    """
    path = roles / tag / "defaults" / "main.yml"
    try:
        loaded = yaml_fast.safe_load(path.read_text()) if path.is_file() else {}
    except (OSError, yaml.YAMLError) as err:
        raise RoleDefaultsError(f"defaults cannot be read: {err}") from err
    defaults = as_object(loaded or {}, str(path))
    own_timeout = _duration(defaults, "flux_timeout", "100m")
    return RoleDefaults(
        prune=_bool(defaults, "flux_prune", True),
        suspend=_bool(defaults, "flux_suspend", False),
        timeout=own_timeout or _rollout_timeout(roles / tag),
        snapshot_pvcs=_snapshot_pvcs(defaults),
        snapshot_migrators=_snapshot_migrators(defaults),
        health_check_exprs=_health_check_exprs(defaults),
        prepull_timeout=_duration(
            defaults, "flux_prepull_timeout", "3600s", WHOLE_DURATION
        ),
        prepull_workloads=_prepull_workloads(defaults),
        cronjob_gates=_cronjob_gates(defaults),
        verify_after=_verify_after(defaults, tag),
    )


def role_defaults(
    tags: Iterable[str], roles: Path = K8S_ROLES
) -> tuple[dict[str, RoleDefaults], list[str]]:
    """Each tag's `RoleDefaults`, and one line per tag whose defaults cannot be read.

    A value must be a literal: a bool for `flux_prune` and `flux_suspend`, a Go duration
    for either timeout and a whole h/m/s one for `flux_prepull_timeout`, a list for
    `k8s_autodeploy_snapshot_pvcs`, a mapping of those claims to container names for
    `flux_snapshot_migrators`, a list of CustomHealthCheck mappings for
    `flux_health_check_exprs`, a non-empty list of names for `flux_prepull_workloads` and
    `flux_verify_after`, and a mapping of gate classes for `flux_cronjob_gates`. A Jinja expression is a
    problem rather than a guess, and its tag is left out of the mapping.

    Returns:
        Each readable tag mapped to its `RoleDefaults`, the class defaults for a tag whose
        role sets none, and one problem per tag left out, starting `<tag>'s `.
    """
    found: dict[str, RoleDefaults] = {}
    problems = []
    for tag in sorted(set(tags)):
        try:
            found[tag] = _role_defaults(roles, tag)
        except RoleDefaultsError as err:
            problems.append(f"{tag}'s {err}")
    return found, problems


def k8s_tags_in(repo_root: Path, at: str = "") -> set[str]:
    """Every k8s entry's deploy tag, in `repo_root`'s tree or, given `at`, at that commit.

    Raises:
        subprocess.CalledProcessError: `at` does not hold the service list.
    """
    import tempfile

    from lib.git import git
    from lib.repo_paths import REPO

    rel = K8S_SERVICES.relative_to(REPO)
    if not at:
        return k8s_tags(repo_root / rel)
    shown = git("show", f"{at}:{rel.as_posix()}", cwd=repo_root)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / rel.name
        path.write_text(shown.stdout)
        return k8s_tags(path)
