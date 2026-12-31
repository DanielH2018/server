"""Rendered-manifest property row: what a read-only container must find writable.

`test_rendered_properties.py` runs this row beside its own; the rules for what makes a row are
in its docstring.
"""

from types import MappingProxyType

from _property_table import Property
from _workload_property_rows import POD_KINDS, unwritable_paths_offence

# Adding a path is a tightening; removing one needs evidence from the pod.
# The entrypoint rsyncs the config into /etc/crowdsec and `yq -i` writes its temp file to /tmp.
CROWDSEC_WRITABLE_PATHS = frozenset({"/etc/crowdsec", "/tmp"})

# Each workload to its read-only container and the paths that container writes.
WRITABLE_PATHS = MappingProxyType(
    {
        "crowdsec": ("crowdsec", CROWDSEC_WRITABLE_PATHS),
        "traefik": ("crowdsec-agent", CROWDSEC_WRITABLE_PATHS),
        "authelia": ("crowdsec-agent", CROWDSEC_WRITABLE_PATHS),
        # /run: the image's own is node-owned, and s6's preinit exits 111 when it cannot chown
        # it. A root-owned emptyDir leaves nothing to chown.
        "karakeep": (
            "karakeep",
            frozenset({"/tmp", "/app/apps/web/.next/cache", "/run"}),
        ),
        "karakeep-meilisearch": ("meilisearch", frozenset({"/tmp"})),
        # /tmp holds the liveness stamp, so the probe kills a pod without it.
        "karakeep-time-tagger": ("time-tagger", frozenset({"/tmp"})),
        # A missing fontconfig cache only logs, and rescans the font tree on every start.
        "karakeep-chrome": ("chrome", frozenset({"/tmp", "/var/cache/fontconfig"})),
        # The entrypoint appends the admin to local.d/docker.ini under `set -e`.
        "livesync": ("couchdb", frozenset({"/opt/couchdb/etc/local.d"})),
        "homepage": ("homepage", frozenset({"/app/config", "/tmp"})),
        # The single-file .NET bundle unpacks its native libraries into /.net at start-up.
        "slskd": ("slskd", frozenset({"/.net", "/tmp"})),
        # npm caches under /home/node/.npm; SQLite's VACUUM copies the database to /tmp.
        "n8n": ("n8n", frozenset({"/home/node", "/tmp"})),
        "n8n-runners": ("n8n-runners", frozenset({"/home/runner", "/tmp"})),
        # The script starts with `mktemp /tmp/...`, and `land.sh` never runs it.
        "longhorn-restore-drill": ("longhorn-restore-drill", frozenset({"/tmp"})),
    }
)


def _read_only_workloads(role: str, tpl: str, doc: dict):
    if doc.get("kind") in POD_KINDS and doc["metadata"]["name"] in WRITABLE_PATHS:
        yield doc["metadata"]["name"], doc


def _writable_offence(role: str, doc: dict) -> str | None:
    return unwritable_paths_offence(doc, *WRITABLE_PATHS[doc["metadata"]["name"]])


def _slskd(bundle_volume: dict) -> dict:
    container = {
        "name": "slskd",
        "securityContext": {"readOnlyRootFilesystem": True},
        "volumeMounts": [
            {"name": "bundle", "mountPath": "/.net"},
            {"name": "tmp", "mountPath": "/tmp"},
        ],
    }
    volumes = [bundle_volume, {"name": "tmp", "emptyDir": {}}]
    pod = {"containers": [container], "volumes": volumes}
    return {"metadata": {"name": "slskd"}, "spec": {"template": {"spec": pod}}}


READ_ONLY_PATH_PROPERTIES = (
    Property(
        name="read-only-write-paths-are-emptydirs",
        reason=(
            "Each of these containers runs on a read-only root and writes the listed paths at "
            "run time. Without an emptyDir there the write fails with EROFS: some exit at "
            "start-up, and others start, read Ready and fail later. A PVC does not count, "
            "because it pins a stateless pod to a node."
        ),
        select=_read_only_workloads,
        offence=_writable_offence,
        red=("slskd", _slskd({"name": "bundle", "configMap": {"name": "x"}})),
        green=("slskd", _slskd({"name": "bundle", "emptyDir": {}})),
        must_find=frozenset(WRITABLE_PATHS),
    ),
)
