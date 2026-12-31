"""The census row that holds each builder's read of another role's file to a stated reason."""

from _row_table import Census, Subject, tracked
from lib.k8s_lookups import cross_role_files

BUILDERS_READ_ANOTHER_ROLES_FILE_ON_PURPOSE = Census(
    name="builders-read-another-roles-file-on-purpose",
    reason=(
        "`lib.k8s_role_callers` reads a builder's `role_file(..., role=...)` as a dependency "
        "on that role, so an edit to the file re-renders and redeploys every reader. A "
        "builder that reads another role's file says why in `allow`."
    ),
    files=lambda: tracked("k8s/roles/*/builder.py", "k8s/roles/*/builder_lib/*.py"),
    offence=lambda s: [f"reads {path}" for path in cross_role_files(s.text)],
    red=(Subject("builder.py", 'role_file(ctx, "files/x.py", role="flux")\n'),),
    green=(Subject("builder.py", 'role_file(ctx, "files/x.py")\n'),),
    min_matches=60,
    must_find=frozenset(
        {
            "k8s/roles/headlamp/builder.py",
            "k8s/roles/media-volume/builder.py",
            "k8s/roles/netpol-baseline/builder.py",
            "k8s/roles/observability/builder.py",
            "k8s/roles/system-upgrade/builder.py",
        }
    ),
    allow={
        "k8s/roles/crowdsec/builder.py": (
            "its verify Job proves Traefik enforces a ban, so it digests Traefik's image, "
            "bouncer version and bouncer settings, and a change to one runs the check again"
        ),
        "k8s/roles/traefik/builder_lib/configs.py": (
            "the CrowdSec agent sidecar loads the whitelist crowdsec's role owns, so a "
            "whitelist edit rolls this pod"
        ),
        "k8s/roles/k3s-pi/builder.py": (
            "its Plan upgrades daniel-pi5 to the k3s pin system-upgrade holds, so one pin "
            "change moves every node's Plan"
        ),
        "k8s/roles/netpol-baseline/builder.py": (
            "its verify Job runs again at each k3s version, which system-upgrade pins"
        ),
        "k8s/roles/slskd/builder.py": (
            "its WireGuard sidecar runs qbittorrent's netns reset, the one script both "
            "tunnelled pods share"
        ),
    },
)
