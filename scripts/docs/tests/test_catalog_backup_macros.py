"""Claims a shared macro mounts on a role's behalf, read through the role's call site.

Split out of test_catalog_backup.py when the optional-claim case took it past the module-length
cap. Run: uv run pytest scripts/docs/tests/test_catalog_backup_macros.py
"""

from _catalog_fixtures import write
from docs.catalog_lib import catalog_backup
from docs.catalog_lib.catalog_backup import claim_names
from docs.catalog_lib.catalog_model import K8S_ROLES


def _macro_repo(tmp_path):
    """A role template that mounts both its claims through a shared macro call."""
    shared = tmp_path / "shared"
    shared.mkdir()
    write(
        shared / "arr-deployment.yml.j2",
        """\
        {% macro arr_deployment(app, config_claim, media_claim) -%}
              volumes:
                - name: config
                  persistentVolumeClaim:
                    claimName: {{ config_claim }}
                - name: media
                  persistentVolumeClaim:
                    claimName: {{ media_claim }}
        {%- endmacro %}
        """,
    )
    caller = tmp_path / "caller.yaml.j2"
    write(
        caller,
        """\
        {% from 'arr-deployment.yml.j2' import arr_deployment with context %}
        {{ arr_deployment('radarr',
                          port=container_item.port,
                          config_claim=radarr_k8s_claim,
                          media_claim=radarr_k8s_media_claim) }}
        """,
    )
    return shared, caller


def test_a_claim_a_shared_macro_mounts_is_read_through_the_call_site(tmp_path):
    """Shape 5: the macro body names a parameter, the caller binds it to a role variable."""
    shared, caller = _macro_repo(tmp_path)
    assert catalog_backup._shared_macro_claim_exprs(caller.read_text(), shared) == [
        "{{ radarr_k8s_claim }}",
        "{{ radarr_k8s_media_claim }}",
    ]


def test_an_optional_claim_counts_only_for_the_caller_that_binds_it(tmp_path):
    """A `claimName` parameter defaulting to `none` mounts only when the call site passes it."""
    shared, caller = _macro_repo(tmp_path)
    macro = shared / "arr-deployment.yml.j2"
    macro.write_text(
        macro.read_text()
        .replace("media_claim)", "media_claim, backups_claim=none)")
        .replace(
            "{%- endmacro %}",
            "        claimName: {{ backups_claim }}\n{%- endmacro %}",
        )
    )
    unbound = catalog_backup._shared_macro_claim_exprs(caller.read_text(), shared)
    assert unbound == ["{{ radarr_k8s_claim }}", "{{ radarr_k8s_media_claim }}"]
    binding = caller.read_text().replace(
        "media_claim=radarr_k8s_media_claim)",
        "media_claim=radarr_k8s_media_claim, backups_claim=radarr_k8s_backups_claim)",
    )
    bound = catalog_backup._shared_macro_claim_exprs(binding, shared)
    assert bound == unbound + ["{{ radarr_k8s_backups_claim }}"]


def test_a_template_that_calls_no_shared_macro_contributes_no_claim(tmp_path):
    """The rejecting half: an import with no call, and a call to a macro that mounts nothing."""
    shared, caller = _macro_repo(tmp_path)
    import_only = caller.read_text().split("{{ arr_deployment(")[0]
    assert catalog_backup._shared_macro_claim_exprs(import_only, shared) == []
    write(
        shared / "service.yml.j2",
        "{% macro service(name) -%}\nkind: Service\n{%- endmacro %}",
    )
    other = "{% from 'service.yml.j2' import service with context %}\n{{ service('radarr') }}\n"
    assert catalog_backup._shared_macro_claim_exprs(other, shared) == []


def test_the_arr_roles_still_report_the_media_claim_they_mount_through_the_macro():
    """Named members, against the real tree: radarr mounts `media-data` only through
    `k8s/templates/arr-deployment.yml.j2`, and sonarr only through its builder's shared
    shape. A scanner that stopped following either would drop the claim from that role's
    At-a-glance block and from the catalogue."""
    for role in ("radarr", "sonarr"):
        names = claim_names(K8S_ROLES / role)
        assert names == [f"{role}-config", "media-data"], names
