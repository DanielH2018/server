"""The census row that holds each builder's read of another role's file to a stated reason."""

from _row_table import Census, Subject, tracked
from lib.k8s_lookups import cross_role_files

_SIDECAR_WHITELISTS = (
    "the CrowdSec agent sidecar loads the whitelists crowdsec's role owns, so a whitelist "
    "edit rolls this pod with crowdsec's"
)
_ARR_SEED = (
    "arr-notification's seed Job runs in this app's verify, from arr-notification's script "
    "and defaults"
)

BUILDERS_READ_ANOTHER_ROLES_FILE_ON_PURPOSE = Census(
    name="builders-read-another-roles-file-on-purpose",
    reason=(
        "`lib.k8s_role_callers` reads a builder's `role_file(..., role=...)` as a dependency "
        "on that role, so an edit to the file re-renders and redeploys every reader. A verify "
        "Job takes `flux_job_image` and the helpers' text from `render_tag` for that reason, "
        "and a builder that reads another role's file says why in `allow`."
    ),
    files=lambda: tracked("k8s/roles/*/builder.py", "k8s/roles/*/builder_lib/*.py"),
    offence=lambda s: [f"reads {path}" for path in cross_role_files(s.text)],
    red=(Subject("builder.py", 'role_file(ctx, "files/x.py", role="flux")\n'),),
    green=(Subject("builder.py", 'role_file(ctx, "files/x.py", rstrip=False)\n'),),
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
        "k8s/roles/authelia/builder.py": _SIDECAR_WHITELISTS,
        "k8s/roles/traefik/builder_lib/configs.py": _SIDECAR_WHITELISTS,
        "k8s/roles/lidarr/builder.py": _ARR_SEED,
        "k8s/roles/prowlarr/builder.py": _ARR_SEED,
        "k8s/roles/radarr/builder.py": _ARR_SEED,
        "k8s/roles/sonarr/builder.py": _ARR_SEED,
        "k8s/roles/slskd/builder.py": (
            "its WireGuard sidecar runs qbittorrent's netns reset, the one script both "
            "tunnelled pods share"
        ),
    },
)
