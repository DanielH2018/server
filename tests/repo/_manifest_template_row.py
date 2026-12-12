"""The census row that refuses a Jinja manifest template under a k8s role (ADR-0046)."""

from _row_table import Census, Subject, tracked

_PAYLOADS = "/templates/config/"
_YAML_TEMPLATE = (".yaml.j2", ".yml.j2")


def _manifest_template(subject: Subject) -> list[str]:
    if subject.rel.endswith(_YAML_TEMPLATE) and _PAYLOADS not in subject.rel:
        return [
            "a YAML template outside templates/config/ reads as a manifest template; write "
            "the manifest in the role's builder, or move a payload under templates/config/"
        ]
    return []


# DECIDED: a role's manifests come only from its builder (ADR-0046); Jinja keeps payloads.
NO_ROLE_SHIPS_A_MANIFEST_TEMPLATE = Census(
    name="no-role-ships-a-manifest-template",
    reason=(
        "A role's builder writes its manifests, its verify and precheck Jobs included, and "
        "`render_tag` reads no template for them (ADR-0046). A YAML template under a role's "
        "`templates/` outside `templates/config/` is one nothing renders, or the start of a "
        "second manifest path. A payload a builder embeds lives under `templates/config/`, "
        "where `renderer.builders.payload` reads it; a Dockerfile and a `.sh.j2` are no YAML."
    ),
    files=lambda: tracked("k8s/roles/*/templates/*"),
    offence=_manifest_template,
    red=(
        Subject("k8s/roles/a/templates/deployment.yaml.j2"),
        Subject("k8s/roles/a/templates/verify/job.yaml.j2"),
        Subject("k8s/roles/a/templates/precheck/rbac.yml.j2"),
    ),
    green=(
        Subject("k8s/roles/a/templates/config/settings.yaml.j2"),
        Subject("k8s/roles/a/templates/Dockerfile.j2"),
        Subject("k8s/roles/a/templates/drill.sh.j2"),
    ),
    min_matches=60,
    must_find=frozenset({"k8s/roles/karma/templates/config/karma.yaml.j2"}),
)
