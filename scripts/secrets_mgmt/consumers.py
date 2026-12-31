"""Who holds a copy of a secret, measured from the tree.

`tree_consumers()` answers "who reads this secret?" for every secret, the question a rotation
poses and `audit` does not answer. A k8s role counts when one of its files names the secret. A
host counts when its package or components declare the key (`tree_keys`), because the package
then ships the secret's file. `unapplied_keys()` names the secrets a pull request rotated that
its own deploy cannot finish, because something outside the tree holds a copy.

Every function is a pure read: nothing here decrypts or writes.
"""

import os
import re
import tempfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

import jinja2

from lib import secret_store, yaml_fast
from lib.git import extract, git
from lib.k8s_lookups import k8s_lookup_map
from lib.role_paths import VALUES_PATH
from secrets_mgmt.rotation_tools import REPO

# Flux applies a k8s role, and a host's updater applies its package.
K8S_PLANE = "k8s"
HOST_PLANE = "host"

# A host or component name is one plain path piece, which keeps a joined path under its directory.
PLAIN_NAME = re.compile(r"[a-z][a-z0-9-]*")
# The directories under hosts/ that are not a host's own.
_NOT_HOSTS = frozenset({"components", "packages", "lib", "keys"})
# `collections/` is vendored third-party. `__pycache__` is bytecode, never a render, and CI
# restores it from older runs, so it can still hold the strings of a deleted role's tests.
_CENSUS_SKIP = ("collections", "__pycache__")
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
            if filename.endswith(_CENSUS_SKIP_SUFFIXES):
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


def _ships(output: Mapping[str, object], variables: Mapping[str, object]) -> bool:
    """Whether an output's `when:` holds; a condition that cannot be evaluated counts as true."""
    when = output.get("when")
    if not isinstance(when, str):
        return True
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    try:
        return bool(env.compile_expression(when, undefined_to_none=False)(variables))
    except jinja2.TemplateError:
        return True


def _unit_keys(spec: dict, variables: Mapping[str, object]) -> set[str]:
    """The keys one `package.yml` or `component.yml` names: its credentials and output keys."""
    keys = {str(k) for k in spec.get("credentials") or []}
    for output in spec.get("outputs") or []:
        if isinstance(output, dict) and _ships(output, variables):
            keys |= {str(k) for k in output.get("keys") or []}
    return keys


def tree_keys(root: Path, host: str) -> frozenset[str]:
    """The secret keys `hosts/<host>/package.yml` and its components name.

    These are the credentials `homelab-secrets` materialises and the keys each declared
    output's placeholders use. An output whose `when:` is false for the host ships nothing, so
    its keys do not count. A host with no `package.yml` names none.
    """
    hosts = root / "hosts"
    spec = load_mapping(hosts / host / "package.yml")
    inventory = load_mapping(hosts / "vars.yml") | load_mapping(
        hosts / host / "vars.yml"
    )
    keys = _unit_keys(spec, _literals(inventory))
    for name in spec.get("components") or []:
        if isinstance(name, str) and PLAIN_NAME.fullmatch(name):
            component = load_mapping(hosts / "components" / name / "component.yml")
            defaults: dict = {}
            for owner in (component.get("component"), name):
                if isinstance(owner, str) and PLAIN_NAME.fullmatch(owner):
                    path = hosts / "components" / owner / "defaults" / "main.yml"
                    defaults |= load_mapping(path)
            defaults |= component.get("defaults") or {}
            keys |= _unit_keys(component, _literals(defaults | inventory))
    return frozenset(keys)


def _literals(variables: Mapping[str, object]) -> dict[str, object]:
    """`variables` without its templated values, which nothing here expands."""
    return {k: v for k, v in variables.items() if "{{" not in str(v)}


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

    A host whose `tree_keys` holds the secret is a consumer on `HOST_PLANE`. A component file
    that only mentions the name makes no host a consumer, because the package then ships no file
    for it.
    """
    found = {
        role: K8S_PLANE for text, role in _census_corpus(repo) if references(name, text)
    }
    return found | {
        host: HOST_PLANE for host, keys in _keys_by_host(repo) if name in keys
    }


# A rotation of one of these keys always owes a hand step: a copy sits where no deploy reaches.
OUTSIDE_THE_TREE: Mapping[str, str] = MappingProxyType(
    {
        "crowdsec_k8s_agent_password": "the CrowdSec LAPI's machine registrations",
        "crowdsec_k8s_bouncer_api_key": "the CrowdSec LAPI's bouncer registration",
        "homelab_mcp_token": "each MCP client registered with homelab-mcp",
        "livesync_db_password": "each Obsidian LiveSync client's plugin settings",
        "livesync_sync_token": "each Obsidian LiveSync client's plugin settings",
        "mqtt_password": "Home Assistant's MQTT integration",
        "nut_ha_password": "Home Assistant's NUT integration",
        "prowlarr_api_key": "the Prowlarr indexers in Sonarr, Radarr and Lidarr",
        "qbittorrent_password": "the qBittorrent download client in Sonarr, Radarr and Lidarr, and qui's qBittorrent instance",
        "radarr_api_key": "Maintainerr's Radarr connection",
        "sonarr_api_key": "Maintainerr's Sonarr connection",
    }
)


def unapplied_keys(
    old: str, new: str, deployed: str, repo: str | Path = REPO
) -> dict[str, str]:
    """Each secret `old..new` rotated that the deploy of `deployed` does not finish, with why.

    A secret is rotated when its ciphertext differs between the two revisions, so nothing is
    decrypted. Every reader in the tree takes the secret's one file, so the deploy finishes all
    of them. What is left is a key in `OUTSIDE_THE_TREE`, and a key no file reads, such as a UI
    login. A key the range added and no file reads has no copy, so it owes nothing. A login password
    beside a stored `<name>_argon2` is judged by that digest alone, which is what Authelia reads.

    Args:
        old: The base of the pull request's own range.
        new: Its head.
        deployed: The commit the landing applies. The readers are read from its `k8s/` and
            `hosts/`, because a pull request that merged in between can add or remove one.
        repo: Where git reads.

    Raises:
        subprocess.CalledProcessError: A revision does not name a commit.
        ValueError: A file does not hold the key it is named for.
    """

    def read(*args: str) -> str:
        return git(*args, cwd=repo).stdout

    def sealed(rev: str, path: str, name: str) -> str:
        return secret_store.ciphertext(secret_store.sealed_at(read, rev, path), name)

    listed = read(
        "diff", "--no-renames", "--name-status", "--diff-filter=AM",
        old, new, "--", VALUES_PATH,
    )  # fmt: skip
    changed: dict[str, bool] = {}
    for line in listed.splitlines():
        status, _, path = line.partition("\t")
        if (name := secret_store.name_of(path)) is None:
            continue
        added = status == "A"
        if added or sealed(old, path, name) != sealed(new, path, name):
            changed[name] = added
    if not changed:
        return {}
    with tempfile.TemporaryDirectory(prefix="secret-readers-") as tree:
        extract(deployed, Path(tree), ("k8s", "hosts"), repo=repo)
        read_by = {name: tree_consumers(name, tree) for name in changed}
    stored = {
        secret_store.name_of(path)
        for path in read("ls-tree", "-r", "--name-only", new, "--", VALUES_PATH).split()
    }
    out = {}
    for name, added in sorted(changed.items()):
        digest = f"{name}_argon2"
        if name in OUTSIDE_THE_TREE:
            out[name] = f"no deploy reaches its copy in {OUTSIDE_THE_TREE[name]}"
        elif digest in stored:
            if digest not in changed:
                out[name] = (
                    f"{digest} did not change, so Authelia keeps the old password"
                )
        elif not (read_by[name] or added):
            out[name] = (
                "no file in the tree reads it, so whatever holds it is outside it"
            )
    return out
