"""The census rows that keep k8s roles off the retired manifest template path (ADR-0046).

One refuses a Jinja manifest template under a role. The other refuses a file under a role
that names a `.yaml.j2` or `.yml.j2` template no tracked path ends with, such as a comment
that still points at a template a builder replaced.
"""

import functools
import re

from _row_table import Census, Subject, tracked

_PAYLOADS = "/templates/config/"
_SHARED = "k8s/templates/"
# The one file under `k8s/templates/` that is no Dockerfile fragment: a macro the host cron
# scripts import.
_HOST_MACRO = "k8s/templates/cron-worktree.j2"


def _is_image_or_script(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return (name.startswith("Dockerfile") and name.endswith(".j2")) or name.endswith(
        ".sh.j2"
    )


def _manifest_template(subject: Subject) -> list[str]:
    rel = subject.rel
    if rel == _HOST_MACRO or _PAYLOADS in rel or _is_image_or_script(rel):
        return []
    return [
        "a file under templates/ that is no payload, Dockerfile or shell script reads as a "
        "manifest template; write the manifest in the role's builder, or move a payload "
        "under templates/config/"
    ]


# DECIDED: a role's manifests come only from its builder (ADR-0046); Jinja keeps payloads.
NO_ROLE_SHIPS_A_MANIFEST_TEMPLATE = Census(
    name="no-role-ships-a-manifest-template",
    reason=(
        "A role's builder writes its manifests, its verify and precheck Jobs included, and "
        "`render_tag` reads no template for them (ADR-0046). A file under a role's "
        "`templates/` outside `templates/config/` that is no Dockerfile and no `.sh.j2` is "
        "one nothing renders, or the start of a second manifest path, whatever its "
        "extension. A payload a builder embeds lives under `templates/config/`, where "
        "`renderer.builders.payload` reads it. `k8s/templates/` holds the host cron macro "
        "and the Dockerfile fragments that more than one role's image includes."
    ),
    files=lambda: tracked("k8s/roles/*/templates/*", "k8s/templates/*"),
    offence=_manifest_template,
    red=(
        Subject("k8s/roles/a/templates/deployment.yaml.j2"),
        Subject("k8s/roles/a/templates/verify/job.yaml.j2"),
        Subject("k8s/roles/a/templates/precheck/rbac.yml.j2"),
        Subject("k8s/roles/a/templates/deployment.yaml"),
        Subject("k8s/roles/a/templates/deployment.j2"),
        Subject("k8s/roles/a/templates/job.json.j2"),
        Subject("k8s/templates/widget.yml.j2"),
    ),
    green=(
        Subject("k8s/roles/a/templates/config/settings.yaml.j2"),
        Subject("k8s/roles/a/templates/Dockerfile.j2"),
        Subject("k8s/roles/a/templates/Dockerfile-runners.j2"),
        Subject("k8s/roles/a/templates/drill.sh.j2"),
        Subject("k8s/templates/cron-worktree.j2"),
        Subject("k8s/templates/Dockerfile-sports-python.j2"),
    ),
    min_matches=61,
    must_find=frozenset({"k8s/roles/karma/templates/config/karma.yaml.j2"}),
)


_TEMPLATE_NAME = re.compile(r"[\w./*-]+\.ya?ml\.j2")


@functools.cache
def _tracked_suffixes() -> frozenset[str]:
    """Every tracked path, and each tail of it that starts after a `/`."""
    suffixes = set()
    for path in tracked():
        parts = path.split("/")
        suffixes.update("/".join(parts[i:]) for i in range(len(parts)))
    return frozenset(suffixes)


def _template_names(subject: Subject) -> list[str]:
    return [name.lstrip("./") for name in _TEMPLATE_NAME.findall(subject.text)]


def _stale_template_names(subject: Subject) -> list[str]:
    return [
        f"names {name}, which no tracked file is; name the builder function or payload "
        "template that writes the object"
        for name in _template_names(subject)
        if name not in _tracked_suffixes()
    ]


NO_ROLE_FILE_NAMES_A_MISSING_TEMPLATE = Census(
    name="no-role-file-names-a-missing-template",
    reason=(
        "A role's builder writes its manifests, so a comment or docstring that names a "
        "`.yaml.j2` template sends its reader to a file that does not exist. The files a role "
        "ships carry such comments into ConfigMaps, where nothing else reads them. A name "
        "counts as present when some tracked path ends with it, so `traefik.yml.j2` and "
        "`templates/config/traefik.yml.j2` both resolve. A role's tests are left out: their "
        "fixtures name templates on purpose."
    ),
    files=lambda: [rel for rel in tracked("k8s/roles/*") if "/tests/" not in rel],
    offence=_stale_template_names,
    red=(
        Subject(
            "k8s/roles/a/files/job.py", "# The RBAC is templates/jobs-rbac.yaml.j2.\n"
        ),
        Subject("k8s/roles/a/defaults/main.yml", "# see networkpolicy-gone.yml.j2\n"),
        Subject("k8s/roles/a/files/job.py", "# see templates/configmap-*.yaml.j2\n"),
    ),
    green=(
        Subject(
            "k8s/roles/a/files/job.py",
            "# templates/config/traefik.yml.j2 loads it, and builder.py:verify runs it.\n",
        ),
        Subject("k8s/roles/a/files/plain.py", "# No template named here.\n"),
    ),
    min_matches=50,
    must_find=frozenset(
        {"k8s/roles/traefik/files/cloudflare-realip/traefik-plugin.yml"}
    ),
    count=lambda subject: len(_template_names(subject)),
)
