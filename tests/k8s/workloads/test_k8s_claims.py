"""`k8s_claims`: the PersistentVolumeClaims the renderer renders from a role's defaults.

A role declares `k8s_claims: [{name, size, storage_class, access_modes?, namespace?}]`, and each
entry renders to `claim-<name>.yaml` (`scripts/renderer/builders/role.py:claim`). These tests
name the claims they must find and refuse a claim with two creators.

Run: uv run pytest tests/k8s/workloads/test_k8s_claims.py
"""

import re
from collections import Counter

import pytest
from _k8s_render import pod_spec, rendered_docs, rendered_role_docs


def _from_k8s_claims(name: str, doc: dict) -> bool:
    """Whether the file `name` holding `doc` is the one a `k8s_claims` entry renders."""
    return name == f"claim-{doc['metadata']['name']}.yaml"


# A claim's storage class is immutable and its size can only grow.
_KNOWN_CLAIMS = {
    ("homelab", "freshrss-config"): ("longhorn", "2Gi"),
    ("homelab", "zigbee2mqtt-data"): ("longhorn", "2Gi"),
    ("homelab", "navidrome-data"): ("longhorn", "2Gi"),
    ("homelab", "prowlarr-config"): ("longhorn", "2Gi"),
    ("homelab", "karakeep-data"): ("longhorn", "4Gi"),
    ("homelab", "karakeep-meili"): ("longhorn-nobackup", "2Gi"),
    ("homelab", "qbittorrent-config"): ("longhorn", "1Gi"),
    ("homelab", "code-server-config"): ("longhorn", "10Gi"),
    ("homelab", "code-server-workspace"): ("longhorn", "1Gi"),
    ("homelab", "n8n-data"): ("longhorn", "4Gi"),
    ("homelab", "n8n-files"): ("longhorn", "1Gi"),
    ("homelab", "valheim-config"): ("longhorn", "5Gi"),
    ("homelab", "valheim-server"): ("longhorn-nobackup", "20Gi"),
    ("homelab", "home-assistant-config"): ("longhorn", "4Gi"),
    ("homelab", "valheim-stats-data"): ("longhorn", "1Gi"),
    ("homelab", "mosquitto-data"): ("longhorn-nobackup", "1Gi"),
    ("homelab", "zot-data"): ("longhorn-nobackup", "80Gi"),
    ("homelab", "loki-homelab-data"): ("longhorn-nobackup", "10Gi"),
    ("homelab", "jellyfin-config"): ("longhorn", "8Gi"),
    ("homelab", "authelia-config"): ("longhorn", "1Gi"),
    ("homelab", "authelia-redis-data"): ("longhorn-nobackup", "1Gi"),
    ("homelab", "crowdsec-db"): ("longhorn", "1Gi"),
    ("homelab", "pihole-etc"): ("longhorn-nobackup", "2Gi"),
    ("homelab", "livesync-data"): ("longhorn", "2Gi"),
    ("homelab", "pihole-etc-2"): ("longhorn-nobackup", "2Gi"),
    ("homelab", "traefik-acme"): ("longhorn", "128Mi"),
    ("homelab", "wg-easy-config"): ("longhorn", "1Gi"),
    ("homelab", "media-data"): ("media-local", "400Gi"),
    ("homelab", "airflow-postgres-data-19"): ("longhorn", "5Gi"),
    ("homelab", "jupyterlab-work"): ("longhorn", "1Gi"),
    ("homelab", "lidarr-backups"): ("longhorn", "1Gi"),
    ("homelab", "lidarr-config"): ("longhorn", "2Gi"),
    ("homelab", "maintainerr-data"): ("longhorn", "1Gi"),
    ("homelab", "n8n-export"): ("longhorn", "256Mi"),
    ("homelab", "qbittorrent-modcache"): ("longhorn-nobackup", "128Mi"),
    ("homelab", "qui-config"): ("longhorn", "2Gi"),
    ("homelab", "radarr-config"): ("longhorn", "2Gi"),
    ("homelab", "slskd-config"): ("longhorn-nobackup", "2Gi"),
    ("homelab", "slskd-modcache"): ("longhorn-nobackup", "128Mi"),
    ("homelab", "sonarr-config"): ("longhorn", "2Gi"),
    ("homelab", "speedtest-config"): ("longhorn-nobackup", "1Gi"),
    ("homelab", "sports-db-data-19"): ("longhorn", "20Gi"),
    ("homelab", "tft-assistant-data"): ("longhorn-nobackup", "10Gi"),
    ("homelab", "tft-assistant-keep"): ("longhorn", "1Gi"),
    ("homelab", "vault-mcp-db"): ("longhorn-nobackup", "2Gi"),
    ("homelab", "vault-mcp-vault"): ("longhorn-nobackup", "2Gi"),
    ("homelab", "vaultwarden-data"): ("longhorn", "1Gi"),
    # A render that dropped `namespace` would create empty claims in homelab beside the live ones.
    ("observability", "loki-data"): ("longhorn-nobackup", "10Gi"),
    ("observability", "prometheus-data"): ("longhorn-nobackup", "19Gi"),
    ("observability", "grafana-data"): ("longhorn-nobackup", "1Gi"),
    ("observability", "tempo-data"): ("longhorn-nobackup", "5Gi"),
    ("observability", "alertmanager-data"): ("longhorn-nobackup", "1Gi"),
}
# Access modes are immutable too; every other claim is ReadWriteOnce.
_RWX_CLAIMS = {("homelab", "media-data")}


def _pvcs(docs):
    return [
        (role, name, doc)
        for role, name, doc in docs
        if doc.get("kind") == "PersistentVolumeClaim"
    ]


def _key(doc) -> tuple[str | None, str | None]:
    meta = doc.get("metadata") or {}
    return meta.get("namespace"), meta.get("name")


def duplicate_claims(pvcs) -> dict[tuple[str | None, str | None], int]:
    """`(namespace, name)` -> count, for every claim rendered more than once."""
    counts = Counter(_key(doc) for _role, _name, doc in pvcs)
    return {key: n for key, n in counts.items() if n > 1}


def test_known_claims_render_from_k8s_claims_with_their_live_spec():
    found = {
        _key(doc): (
            doc["spec"]["storageClassName"],
            doc["spec"]["resources"]["requests"]["storage"],
            doc["spec"]["accessModes"],
        )
        for _role, name, doc in _pvcs(rendered_docs())
        if _from_k8s_claims(name, doc)
    }
    expected = {
        key: (*spec, ["ReadWriteMany" if key in _RWX_CLAIMS else "ReadWriteOnce"])
        for key, spec in _KNOWN_CLAIMS.items()
    }
    assert found == expected


# Each image declares its data directory, so a claim mounted elsewhere starts an empty service
# that reads healthy and writes to a directory the pod loses.
@pytest.mark.parametrize(
    ("role", "claim", "path"),
    [
        ("livesync", "livesync-data", "/opt/couchdb/data"),
        ("navidrome", "navidrome-data", "/data"),
        ("airflow", "airflow-postgres-data-19", "/var/lib/postgresql/data"),
    ],
)
def test_a_claim_is_mounted_where_its_image_keeps_the_data(role, claim, path):
    mounted = {
        mount["mountPath"]
        for _role, _name, doc in rendered_role_docs(role)
        if doc["kind"] in {"Deployment", "StatefulSet"}
        for spec in [pod_spec(doc)]
        for volume in spec.get("volumes", [])
        if volume.get("persistentVolumeClaim", {}).get("claimName") == claim
        for container in spec["containers"]
        for mount in container.get("volumeMounts", [])
        if mount["name"] == volume["name"]
    }
    assert mounted == {path}


def test_a_claim_rendered_twice_is_flagged():
    doc = {
        "kind": "PersistentVolumeClaim",
        "metadata": {"namespace": "homelab", "name": "x"},
    }
    assert duplicate_claims([("a", "pvc.yaml", doc), ("a", "claim-x.yaml", doc)]) == {
        ("homelab", "x"): 2
    }
    assert duplicate_claims([("a", "pvc.yaml", doc)]) == {}


def test_no_claim_has_two_creators():
    """A role's builder and a `k8s_claims` entry naming one claim both apply it.

    `kubectl apply` reports the second over the first as success, so the two sources drift
    apart silently.
    """
    found = duplicate_claims(_pvcs(rendered_docs()))
    assert not found, f"claims rendered by more than one template: {found}"


def claims_from_other_templates(pvcs) -> list[tuple[str, str]]:
    """(role, file) for every claim a file other than its `k8s_claims` entry's renders."""
    return sorted(
        (role, name) for role, name, doc in pvcs if not _from_k8s_claims(name, doc)
    )


def test_a_claim_from_a_roles_own_template_is_flagged():
    doc = {"kind": "PersistentVolumeClaim", "metadata": {"name": "x"}}
    assert claims_from_other_templates([("a", "pvc.yaml", doc)]) == [("a", "pvc.yaml")]
    assert claims_from_other_templates([("a", "claim-x.yaml", doc)]) == []


def test_every_claim_renders_from_k8s_claims():
    """`k8s_claims` is the one path that creates a claim; a role's builder is not.

    A claim outside it misses the snapshot-ordering apply and the Longhorn tier census
    that read `k8s_claims`.
    """
    pvcs = _pvcs(rendered_docs())
    assert {("observability", "grafana-data"), ("media-volume", "media-data")} <= {
        (role, doc["metadata"]["name"]) for role, _name, doc in pvcs
    }
    assert not claims_from_other_templates(pvcs), (
        "these files render a PersistentVolumeClaim; declare it in the role's "
        f"k8s_claims instead: {claims_from_other_templates(pvcs)}"
    )


# Prometheus reads `GB` as GiB, so both spellings are one unit.
_GIB = re.compile(r"(\d+)(?:GB|Gi)")


def retention_share(size_cap: str, claim: str) -> float:
    """The share of `claim`, such as `19Gi`, that Prometheus' `size_cap`, such as `11GB`, takes."""
    parsed = [_GIB.fullmatch(text) for text in (size_cap, claim)]
    cap, volume = [int(match.group(1)) for match in parsed if match]
    return cap / volume


def share_is_safe(share: float) -> bool:
    """Compaction needs the rest of the volume; a smaller cap wastes it."""
    return 0.5 <= share <= 0.6


def test_prometheus_size_cap_stays_well_under_its_claim():
    docs = [doc for _role, _name, doc in rendered_role_docs("observability")]
    [claim] = [
        doc["spec"]["resources"]["requests"]["storage"]
        for doc in docs
        if doc.get("kind") == "PersistentVolumeClaim"
        and doc["metadata"]["name"] == "prometheus-data"
    ]
    flag = "--storage.tsdb.retention.size="
    [size_cap] = [
        arg.removeprefix(flag)
        for doc in docs
        if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "prometheus"
        for container in doc["spec"]["template"]["spec"]["containers"]
        for arg in container.get("args", [])
        if arg.startswith(flag)
    ]
    share = retention_share(size_cap, claim)
    assert share_is_safe(share), f"{size_cap} is {share:.0%} of {claim}"


def test_a_size_cap_or_a_claim_raised_alone_is_flagged():
    assert not share_is_safe(retention_share("11GB", "12Gi"))
    assert not share_is_safe(retention_share("7GB", "19Gi"))
