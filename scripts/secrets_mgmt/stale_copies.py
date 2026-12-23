"""Which keys a rotation leaves stale after its own landing, read from ciphertext alone.

`land.sh` asks `unapplied_keys` whether a PR that changed a secret refreshed every copy of
each key it rotated, so a rotation that did ends `settled` rather than `needs-manual-apply`.
Nothing here decrypts: a rotated key is one whose ciphertext differs between two revisions. A
key with its own file (`lib.secret_store`) has no copy to refresh, and moving a key into its
file is no rotation, though the move writes a new ciphertext.

Its own module rather than part of `consumers.py`, because it reads the host files through
`host_secrets`, and the registry audit's prek hook lists `consumers.py`'s import closure.
"""

import tempfile
from collections.abc import Callable, Mapping
from types import MappingProxyType

from pathlib import Path as _Path


from lib import secret_store
from lib.git import extract, git

from secrets_mgmt.cluster_vars_check import parse_source
from secrets_mgmt.consumers import HOST_PLANE, K8S_PLANE, tree_consumers
from secrets_mgmt.host_secrets import tree_hosts, tree_keys
from secrets_mgmt.rotation_tools import REPO

# A rotation of one of these keys always owes a hand step.
OUTSIDE_THE_TREE: Mapping[str, str] = MappingProxyType(
    {
        "crowdsec_k8s_agent_password": "the CrowdSec LAPI's machine registrations",
        "crowdsec_k8s_bouncer_api_key": "the CrowdSec LAPI's bouncer registration",
        "homelab_mcp_token": "each MCP client registered with homelab-mcp",
        "lidarr_api_key": "Prowlarr's Lidarr application",
        "livesync_db_password": "each Obsidian LiveSync client's plugin settings",
        "livesync_sync_token": "each Obsidian LiveSync client's plugin settings",
        "mqtt_password": "Home Assistant's MQTT integration",
        "nut_ha_password": "Home Assistant's NUT integration",
        "prowlarr_api_key": "the Prowlarr indexers in Sonarr, Radarr and Lidarr",
        "qbittorrent_password": "the qBittorrent download client in Sonarr, Radarr and Lidarr",
        "radarr_api_key": "Bazarr's config on the bazarr-config PVC and Prowlarr's Radarr "
        "application",
        "scrutiny_influxdb_admin_password": "InfluxDB's database, set at its first-run setup",
        "scrutiny_influxdb_token": "InfluxDB's database, set at its first-run setup",
        "sonarr_api_key": "Bazarr's config on the bazarr-config PVC and Prowlarr's Sonarr "
        "application",
    }
)

_CLUSTER_SOURCE = "secrets/cluster-vars.source"
_READER_TREES = ("k8s", "hosts")  # what `tree_consumers` and `_host_readers` walk


def _text_at(repo: str, ref: str, path: str) -> str | None:
    """`path`'s blob at `ref`, raw, or None when `ref` holds no such file."""
    if git("cat-file", "-e", f"{ref}:{path}", cwd=repo, check=False).returncode:
        return None
    return git("show", f"{ref}:{path}", cwd=repo).stdout


def _ciphertexts_at(repo: str, ref: str, path: str) -> dict[str, str]:
    """Each key's `ENC[...]` string in the SOPS file `path` at `ref`; empty when absent."""
    return secret_store.parse(_text_at(repo, ref, path) or "", f"{ref}:{path}")


def _as_moved(
    read: Callable[..., str], old: str, new: str, before: dict[str, str]
) -> dict[str, str]:
    """`before`, with each key `old..new` moved into its own file at what the move wrote.

    A key that then differs at `new` was rotated after its move. A move rotates nothing,
    because `secret.py move` reads the new file back and compares the two values.
    """
    moved = secret_store.value_names_at(read, new) - secret_store.value_names_at(
        read, old
    )
    out = dict(before)
    for name in moved & before.keys():
        path = f"{secret_store.VALUES_PATH}{name}{secret_store.SUFFIX}"
        added = read(
            "log", "--no-renames", "--diff-filter=A", "--format=%H",
            f"{old}..{new}", "--", path,
        ).split()  # fmt: skip
        if added:
            out[name] = secret_store.value_at(read, added[-1], name)
    return out


def _host_readers(name: str, repo: str) -> set[str]:
    """The hosts whose package carries `name`: its tree names it, or a component file does."""
    root = _Path(repo)
    named = {host for host in tree_hosts(root) if name in tree_keys(root, host)}
    census = {
        r for r, plane in tree_consumers(name, repo).items() if plane == HOST_PLANE
    }
    return named | census


def unapplied_keys(
    old: str, new: str, repo: str = REPO, *, deployed: str | None = None
) -> dict[str, str]:
    """Each secret `old..new` changed that deploying `deployed` leaves stale, with why.

    `old..new` is the PR's own range, so it names the keys this PR rotated and no other PR's.
    `deployed` is the commit the landing applies, the merge commit, and defaults to `new`.
    Every copy and every reader is read there, because a PR that merged in between can add
    or remove a reader, or overwrite a copy, that the PR's head does not hold.

    A changed key is applied when every copy the tree holds is fresh at `deployed`. A k8s
    reader's copy is fresh when `cluster-vars.source` records the digest of the key's
    ciphertext, because `promote` then applies the cluster file. A host's copy is fresh when
    the PR's range changed the key's ciphertext in `secrets/hosts/<host>.sops.yaml` and
    `deployed` still holds the PR's ciphertext, because the landing waits on that host's
    package. Another PR's sync changes the ciphertext too, but it can carry the old value. A
    key with its own file at `deployed` has neither copy, because the bundle and the host
    package ship that file. A key in `OUTSIDE_THE_TREE`, or one no file in the tree reads, is
    never applied: whatever holds it is out of every deploy's reach.

    The readers are counted from `deployed`'s `k8s/` and `hosts/`, unpacked into a scratch
    directory, so `repo`'s working tree may sit at any commit.

    Raises:
        subprocess.CalledProcessError: `old`, `new` or `deployed` does not name a commit.
    """
    deployed = deployed or new
    for ref in (old, new, deployed):
        git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=repo)

    def read(*args: str) -> str:
        return git(*args, cwd=repo).stdout

    before, after, landed = (
        secret_store.ciphertexts_at(read, ref) for ref in (old, new, deployed)
    )
    own = secret_store.value_names_at(read, deployed)
    before = _as_moved(read, old, new, before)
    recorded = parse_source(_text_at(repo, deployed, _CLUSTER_SOURCE) or "")
    changed = sorted(k for k, value in after.items() if before.get(k) != value)
    with tempfile.TemporaryDirectory(prefix="stale-copies-") as tree:
        extract(deployed, _Path(tree), _READER_TREES, repo=repo)
        readers = {
            name: (
                K8S_PLANE in tree_consumers(name, tree).values(),
                _host_readers(name, tree),
            )
            for name in changed
        }
    out = {}
    for name in changed:
        why = []
        if name in OUTSIDE_THE_TREE:
            why.append(f"no deploy reaches its copy in {OUTSIDE_THE_TREE[name]}")
        k8s, hosts = readers[name]
        if not (k8s or hosts or why):
            why.append(
                "no file in the tree reads it, so whatever holds it is outside it"
            )
        line = recorded.get(name)
        value = landed.get(name, after[name])
        copied = name not in own
        if (
            k8s
            and copied
            and (line is None or line.digest != secret_store.digest(value))
        ):
            why.append("the cluster file's copy is stale (`cluster_vars.py write`)")
        for host in sorted(hosts if copied else ()):
            path = f"secrets/hosts/{host}.sops.yaml"
            ours = _ciphertexts_at(repo, new, path).get(name)
            if (
                ours is None
                or ours == _ciphertexts_at(repo, old, path).get(name)
                or ours != _ciphertexts_at(repo, deployed, path).get(name)
            ):
                why.append(
                    f"{host}'s host file is not synced (`host_secrets.py sync {host}`)"
                )
        if why:
            out[name] = "; ".join(why)
    return out
