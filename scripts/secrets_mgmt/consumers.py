"""Who holds a copy of a secret, measured from the tree.

`tree_consumers()` answers "who is still holding the old value?" for every secret — the question
a rotation actually poses, and the one `audit` does not answer. A k8s role counts when one of its
files names the secret. A host counts when its package or components declare the key
(`tree_keys`), because `host_secrets.py sync` writes the declared keys and no others.
`consumer_commands()` turns that answer into the apply command per plane.

Both are pure reads: nothing here decrypts, writes or shells out.
"""

import os
import re
from functools import lru_cache
from pathlib import Path


from secrets_mgmt.rotation_tools import REPO
from lib import secret_store, yaml_fast
from lib.k8s_lookups import k8s_lookup_map


# A k8s role is applied by Flux from the cluster file; a host package carries the value in its
# host's SOPS file, rewritten only by the operator's `host_secrets.py sync`.
K8S_PLANE = "k8s"
HOST_PLANE = "host"

# A host or component name is one plain path piece, which keeps a joined path under its directory.
PLAIN_NAME = re.compile(r"[a-z][a-z0-9-]*")
# The directories under hosts/ that are not a host's own.
_NOT_HOSTS = frozenset({"components", "packages", "lib", "keys"})
# `collections/` is vendored third-party; the registry and secrets file name every secret, so
# counting them would make the check vacuous. `__pycache__` is bytecode, never a render, and CI
# restores it from older runs, so it can still hold the strings of a deleted role's tests.
_CENSUS_SKIP = ("collections", "__pycache__")
# The guard map names about 150 keys and renders none: the guard writes nothing, so a rotation owes
# `manifests` no redeploy.
_CENSUS_SKIP_FILES = {
    "secrets.yml",
    "secret_rotation.yml",
    "standalone_secret_keys.json",
}

# Markdown is excluded: a role's CLAUDE.md names secrets without rendering them, so counting docs
# would send the operator to redeploy a role holding no copy.
_CENSUS_SKIP_SUFFIXES = (".md",)


@lru_cache(maxsize=None)
def _census_corpus(repo: str = REPO) -> tuple[tuple[str, str], ...]:
    """Every censusable k8s role file, read once — (text, role) each.

    The files are those under `k8s/roles/`. A caller that asks about many secrets in one process
    matches each against the one corpus, a fraction of the I/O of walking ~1600 files per name.

    The corpus is cached for the process, which is correct for every caller here — the
    rotation tools and their tests read a tree that does not change under them. A caller that
    edits the tree mid-process must call `_census_corpus.cache_clear()`.
    """
    corpus: list[tuple[str, str]] = []
    roles_dir = os.path.join(repo, "k8s", "roles")
    lookups = k8s_lookup_map(repo)
    for dirpath, dirnames, filenames in os.walk(roles_dir):
        rel = os.path.relpath(dirpath, roles_dir)
        if any(skip in rel for skip in _CENSUS_SKIP):
            dirnames[:] = []
            continue
        parts = rel.split(os.sep)
        if rel == os.curdir:
            continue
        role = parts[0]
        for filename in filenames:
            if filename in _CENSUS_SKIP_FILES or filename.endswith(
                _CENSUS_SKIP_SUFFIXES
            ):
                continue
            try:
                with open(
                    os.path.join(dirpath, filename), encoding="utf-8", errors="ignore"
                ) as handle:
                    text = handle.read()
            except OSError:
                # A file this process cannot read is skipped; failing the census on one would make
                # the tool useless in a worktree.
                continue
            corpus.append((text, role))
            # A k8s role that `lookup()`s this file from another role renders what it holds, so it
            # is a consumer too.
            rel = os.path.relpath(os.path.join(dirpath, filename), repo)
            for reader in sorted(lookups.get(rel, ())):
                corpus.append((text, reader))
    return tuple(corpus)


def load_mapping(path: Path) -> dict:
    """The YAML mapping `path` holds; empty when it is absent or holds none."""
    data = yaml_fast.safe_load(path.read_text()) if path.is_file() else None
    return data if isinstance(data, dict) else {}


def _unit_keys(spec: dict) -> set[str]:
    """The keys one `package.yml` or `component.yml` names: its credentials and output keys."""
    keys = {str(k) for k in spec.get("credentials") or []}
    for output in spec.get("outputs") or []:
        if isinstance(output, dict):
            keys |= {str(k) for k in output.get("keys") or []}
    return keys


def tree_keys(root: Path, host: str) -> frozenset[str]:
    """The secret keys `hosts/<host>/package.yml` and its components name.

    These are the credentials `homelab-secrets` materialises and the keys each declared
    output's placeholders use. A host with no `package.yml`
    names none.
    """
    spec = load_mapping(root / "hosts" / host / "package.yml")
    keys = _unit_keys(spec)
    for name in spec.get("components") or []:
        if isinstance(name, str) and PLAIN_NAME.fullmatch(name):
            keys |= _unit_keys(
                load_mapping(root / "hosts" / "components" / name / "component.yml")
            )
    return frozenset(keys)


def tree_hosts(root: Path) -> list[str]:
    """Every host that has a package spec, sorted."""
    return sorted(
        path.parent.name
        for path in (root / "hosts").glob("*/package.yml")
        if path.parent.name not in _NOT_HOSTS
    )


@lru_cache(maxsize=None)
def _keys_by_host(repo: str) -> tuple[tuple[str, frozenset[str]], ...]:
    """(host, its `tree_keys`) per host, cached for the process as `_census_corpus` is."""
    root = Path(repo)
    return tuple((host, tree_keys(root, host)) for host in tree_hosts(root))


def references(name: str, text: str) -> bool:
    """Whether `text` names the key `name` as a whole identifier.

    A longer key that contains `name`, such as `mqtt_password_hash` for `mqtt_password`, is a
    different secret, so it does not count.
    """
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])"
    return re.search(pattern, text) is not None


def tree_consumers(name: str, repo: str = REPO) -> dict[str, str]:
    """Every k8s role that references this secret and every host that carries it — name -> plane.

    The k8s half is a whole-identifier grep in code rather than routing by name: name-routing
    once sent nine of 41 `monitor_bridge_*` tokens to a role that renders them nowhere.

    Returns a plane per consumer because the repair command differs by plane. A host whose
    `tree_keys` holds the secret is a consumer on `HOST_PLANE`. A component file that only
    mentions the name makes no host a consumer, because no sync would write the key there.
    """
    found = {
        role: K8S_PLANE for text, role in _census_corpus(repo) if references(name, text)
    }
    return found | {
        host: HOST_PLANE for host, keys in _keys_by_host(repo) if name in keys
    }


# Flux substitutes the value from the cluster file, which only the operator's `write`
# regenerates; landing waits on `cluster-vars` and its dependents. Backticked for the reason
# `consumer_commands` gives.
FLUX_PATH = (
    "%s is a k8s entry, so Flux applies it from the cluster file: the operator runs "
    "`uv run python scripts/secrets_mgmt/cluster_vars.py write` (operator-only), commits it "
    "with secrets.yml, and the PR lands with `./scripts/deploy_tools/land.sh`"
)


# A secret with its own file. Backticked for the reason `consumer_commands` gives.
VALUE_FILE_PATH = (
    "`uv run python scripts/secrets_mgmt/secret.py set %s` writes the new value into its own "
    "file, which every reader takes: commit it, and the PR lands with "
    "`./scripts/deploy_tools/land.sh`"
)


def consumer_commands(name: str, repo: str = REPO) -> list[str]:
    """The exact commands that make a rotated `name` take effect everywhere.

    Host packages are listed with the SOPS file they carry, and each k8s consumer with the Flux
    path, `FLUX_PATH`. A secret with its own file has no copy, so one command rewrites the
    file that the bundle and the host packages ship.
    """
    consumers = tree_consumers(name, repo=repo)
    if consumers and name in secret_store.value_names(Path(repo) / "secrets"):
        return [VALUE_FILE_PATH % name]
    k8s_roles = sorted(r for r, plane in consumers.items() if plane == K8S_PLANE)
    host_packages = sorted(r for r, plane in consumers.items() if plane == HOST_PLANE)
    # BACKTICKS ARE LOAD-BEARING: `reference/scripts.py` classifies a script as scheduled when a
    # scheduled script's text invokes it, and a line with a backtick reads as prose citing a
    # command, so a bare literal here would reclassify it as cron-driven.
    commands = []
    for host in host_packages:
        commands.append(
            "`uv run python scripts/secrets_mgmt/host_secrets.py sync %s` (operator-only: "
            "it decrypts) rewrites the SOPS file that the package `hosts/%s/package.yml` "
            "carries" % (host, host)
        )
    commands.extend(FLUX_PATH % role for role in k8s_roles)
    return commands
