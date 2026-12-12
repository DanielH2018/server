#!/usr/bin/env python3
"""The renderer renders a shared manifest for a role that ships none of its own.

WHY THIS EXISTS. The renderer renders `k8s/templates/service-default.yaml.j2` and
`k8s/templates/ingressroute-default.yaml.j2` for a role that ships no
`templates/service.yaml.j2` or `templates/ingressroute.yaml.j2`. Three things have to stay true
for that to keep working, and each fails silently on its own:

* The deploy's map (`manifests_shared_defaults`, a role default) and the offline harnesses' map
  (`lib.k8s_roles.SHARED_MANIFEST_DEFAULTS`) name the same files. Drift here does not break a
  deploy — it breaks the render coverage, so the validator stops schema-checking 25 Services
  and reads green with fewer templates than yesterday.
* `service_port_name` and `service_extra_ports` on a containers_list entry still reach the
  rendered Service. They are the two variants those 25 roles carried in their own templates;
  an entry key nothing reads renders a Service missing a port name Kubernetes needs.
* The render task actually resolves the shared source. A `src` that lost the fallback fails the
  deploy loudly for those 25 roles, but only on a deploy — nothing else runs that task.

The verify-by: no two roles carry a byte-identical `templates/service.yaml.j2` or
`templates/ingressroute.yaml.j2`, and no role's own template renders the text the shared
default renders for it.

Run: uv run pytest tests/k8s/workloads/test_shared_manifest_defaults.py
"""

import hashlib
from collections import defaultdict
from pathlib import Path

import pytest

from lib.k8s_roles import (
    SHARED_MANIFEST_DEFAULTS,
    shared_default_templates,
)
from _helpers import K8S_ROLES, SHARED_TPL
from _k8s_render import host_context, render_role_template
from _role_census import role_dirs


# Members, not just a count, so a fallback that stopped resolving fails by name. A role with
# a builder ships no Service template, so it is here whatever its builder writes:
# monitor-bridge's writes a Service with two named ports.
ROLES_WITH_A_DEFAULT_SERVICE = frozenset(
    {
        "airflow",
        "artifacts",
        "authelia",
        "bazarr",
        "bento-pdf",
        "blackbox-exporter",
        "code-server",
        "crowdsec",
        "deploy-ui",
        "docs",
        "freshrss",
        "headlamp",
        "home-assistant",
        "homelab-mcp",
        "homepage",
        "ical-proxy",
        "jellyfin",
        "karakeep",
        "karma",
        "lidarr",
        "littlelink",
        "livesync",
        "loki-homelab",
        "maintainerr",
        "monitor-bridge",
        "n8n",
        "navidrome",
        "peanut",
        "pihole",
        "pihole-exporter",
        "prowlarr",
        "qbittorrent",
        "qui",
        "radarr",
        "slskd",
        "sonarr",
        "speedtest",
        "texbrain",
        "tft-assistant",
        "tft-dev",
        "traefik",
        "vault-mcp",
        "vaultwarden",
        "wg-easy",
        "zigbee2mqtt",
    }
)


# Every one is routed (its entry carries a `hostname`). A role with a builder ships no route
# template, so it is here whatever its builder writes: loki-homelab's writes two confined
# doors, longhorn-ui's a route to the upstream Service in Longhorn's namespace,
# observability's the route to its `grafana` Service, and peanut's a monitoring door
# beside the default routes.
ROLES_WITH_A_DEFAULT_INGRESSROUTE = frozenset(
    {
        "airflow",
        "artifacts",
        "authelia",
        "bazarr",
        "bento-pdf",
        "code-server",
        "deploy-ui",
        "docs",
        "freshrss",
        "headlamp",
        "home-assistant",
        "homepage",
        "jellyfin",
        "karakeep",
        "karma",
        "lidarr",
        "littlelink",
        "loki-homelab",
        "longhorn-ui",
        "maintainerr",
        "n8n",
        "navidrome",
        "observability",
        "peanut",
        "pihole",
        "prowlarr",
        "qbittorrent",
        "qui",
        "radarr",
        "scrutiny",
        "slskd",
        "sonarr",
        "speedtest",
        "texbrain",
        "tft-assistant",
        "tft-dev",
        "vault-mcp",
        "vaultwarden",
        "wg-easy",
        "zigbee2mqtt",
    }
)

SHARED_DEFAULT_CENSUS = {
    "service.yaml": ("service-default.yaml.j2", ROLES_WITH_A_DEFAULT_SERVICE),
    "ingressroute.yaml": (
        "ingressroute-default.yaml.j2",
        ROLES_WITH_A_DEFAULT_INGRESSROUTE,
    ),
}


def test_every_shared_default_template_exists():
    for shared in SHARED_MANIFEST_DEFAULTS.values():
        assert (SHARED_TPL / shared).is_file(), (
            f"manifests_shared_defaults names k8s/templates/{shared}, which is missing — "
            "every role relying on that fallback fails its next deploy at the render."
        )


@pytest.mark.parametrize("basename", sorted(SHARED_DEFAULT_CENSUS))
def test_the_census_of_roles_taking_a_shared_default_holds(basename):
    """Non-vacuity: the fallback resolves for exactly the roles that ship no template of their own."""
    template, census = SHARED_DEFAULT_CENSUS[basename]
    resolved = {
        d.name
        for d in role_dirs()
        if any(p.name == template for p in shared_default_templates(d.name))
    }
    assert resolved == census, (
        f"the set of roles getting a shared default {basename} moved. Added: "
        f"{sorted(resolved - census)}; lost: "
        f"{sorted(census - resolved)}. A role dropping out of this set "
        f"silently loses its {basename} from the validator's corpus; update the census here "
        "when the move is deliberate."
    )


def test_a_plain_role_renders_the_unnamed_port_form():
    """bazarr's Service is what it was before the template left the tree."""
    rendered = render_role_template("bazarr", "service-default.yaml.j2")
    assert "  name: bazarr\n" in rendered
    assert "    - port: 6767\n" in rendered
    assert "name: http" not in rendered, (
        "the default named a port bazarr's own template left unnamed — a rendered-byte change "
        "for 19 roles that needed none."
    )


def test_service_port_name_on_the_entry_names_the_port():
    """home-assistant, homelab-mcp and zigbee2mqtt need a NAMED port; the entry is how they ask."""
    rendered = render_role_template("home-assistant", "service-default.yaml.j2")
    assert "    - name: http\n" in rendered, (
        "service_port_name on the containers_list entry no longer reaches the rendered "
        f"Service — rendered:\n{rendered}"
    )


def test_service_extra_ports_on_the_entry_adds_the_sidecar_port():
    """sonarr's exportarr port, and the primary port named beside it as Kubernetes requires."""
    rendered = render_role_template("sonarr", "service-default.yaml.j2")
    assert "    - name: metrics\n      port: 9707\n" in rendered, (
        f"service_extra_ports no longer reaches the rendered Service — rendered:\n{rendered}"
    )
    assert "    - name: http\n      port: 8989\n" in rendered, (
        "the primary port is unnamed beside a named sidecar port. Kubernetes rejects a Service "
        "mixing named and unnamed ports, and it rejects it at APPLY time — rendered:\n"
        f"{rendered}"
    )


def _own_template_digests(basename: str) -> dict[str, list[str]]:
    """Every role's own `templates/<basename>.j2`, grouped by content digest."""
    by_digest = defaultdict(list)
    for role_dir in role_dirs():
        tpl = role_dir / "templates" / f"{basename}.j2"
        if tpl.is_file():
            by_digest[hashlib.sha256(tpl.read_bytes()).hexdigest()].append(
                role_dir.name
            )
    return by_digest


def duplicate_roles(by_digest: dict[str, list[str]]) -> list[list[str]]:
    """Each group of two or more roles sharing one digest, sorted."""
    return sorted(sorted(roles) for roles in by_digest.values() if len(roles) > 1)


@pytest.mark.parametrize("basename", sorted(SHARED_DEFAULT_CENSUS))
def test_no_two_roles_ship_a_byte_identical_template(basename):
    """The verify-by. A duplicate pair is a pair the shared default should render."""
    template, _census = SHARED_DEFAULT_CENSUS[basename]
    by_digest = _own_template_digests(basename)
    assert by_digest or not MUST_COMPARE[basename], (
        f"no role ships a {basename}.j2 at all — has the tree moved?"
    )
    duplicates = duplicate_roles(by_digest)
    assert not duplicates, (
        f"these roles ship byte-identical {basename}.j2 files: "
        f"{duplicates}. Delete them and let "
        f"k8s/templates/{template} render it, moving whatever they differed on onto the "
        "containers_list entry."
    )


# Roles whose own template the render comparison must reach, so an empty candidate set fails.
MUST_COMPARE = {
    "service.yaml": frozenset(),
    "ingressroute.yaml": frozenset(),
}


def roles_with_their_own_template(basename: str) -> set[str]:
    """Each role with a port on its entry and its own `<basename>.j2`: what the default could replace."""
    with_a_port = {e["name"] for e in host_context()["services"] if e.get("port")}
    return {
        d.name
        for d in role_dirs()
        if d.name in with_a_port and (d / "templates" / f"{basename}.j2").is_file()
    }


def renders_the_default(
    role: str, basename: str, templates: Path | None = None
) -> bool:
    """Whether `<basename>.j2` in `templates` renders, for `role`, the shared default's text."""
    template, _census = SHARED_DEFAULT_CENSUS[basename]
    own = render_role_template(role, f"{basename}.j2", templates=templates)
    return own == render_role_template(role, template)


@pytest.mark.parametrize("basename", sorted(SHARED_DEFAULT_CENSUS))
def test_no_role_template_renders_what_the_shared_default_renders(basename):
    """A comment or a `| default(...)` hides a copy from the byte check; the render does not."""
    template, _census = SHARED_DEFAULT_CENSUS[basename]
    compared = roles_with_their_own_template(basename)
    assert MUST_COMPARE[basename] <= compared, (
        f"the comparison no longer reaches {sorted(MUST_COMPARE[basename] - compared)}"
    )
    same = sorted(r for r in compared if renders_the_default(r, basename))
    assert not same, (
        f"these roles' own {basename}.j2 renders what k8s/templates/{template} renders: "
        f"{same}. Delete each, add the role to the census in this file, and move any "
        "comment that still holds to the role's CLAUDE.md."
    )


_COMMENTED_ROUTE = """{% from 'ingressroute.yml.j2' import ingressroute with context %}
---
{# A note for the maintainer. #}
{{ ingressroute(
    container_item.name,
    container_item.hostname | default(container_item.name),
    container_item.port,
  )
}}
"""

_COMMENTED_SERVICE = """{% from 'service.yml.j2' import service with context %}
---
{# A note for the maintainer. #}
{{ service(container_item.name, container_item.port) -}}
"""


@pytest.mark.parametrize(
    ("basename", "role", "source", "same"),
    [
        ("ingressroute.yaml", "karma", _COMMENTED_ROUTE, True),
        (
            "ingressroute.yaml",
            "karma",
            _COMMENTED_ROUTE.replace(
                "container_item.port,", "container_item.port, public=false,"
            ),
            False,
        ),
        ("service.yaml", "bazarr", _COMMENTED_SERVICE, True),
        (
            "service.yaml",
            "bazarr",
            _COMMENTED_SERVICE.replace("{# A note", "# A rendered note.\n{# A note"),
            False,
        ),
    ],
    ids=["route-copy", "route-lan-only", "service-copy", "service-rendered-comment"],
)
def test_a_copy_of_the_default_is_flagged_and_a_variant_is_not(
    tmp_path, basename, role, source, same
):
    (tmp_path / f"{basename}.j2").write_text(source)
    assert renders_the_default(role, basename, templates=tmp_path) is same


def test_two_roles_sharing_a_digest_are_flagged():
    by_digest = {"aa": ["sonarr", "radarr"], "bb": ["bazarr"], "cc": ["lidarr"]}
    assert duplicate_roles(by_digest) == [["radarr", "sonarr"]]


@pytest.mark.parametrize(
    ("basename", "role"),
    sorted(
        (basename, role)
        for basename, (_tpl, census) in SHARED_DEFAULT_CENSUS.items()
        for role in census
    ),
    ids=lambda s: s,
)
def test_a_role_taking_the_default_ships_no_template_of_its_own(basename, role):
    """The role's own template wins, so one left behind would make the fallback dead code."""
    assert not (problem := own_template_problem(K8S_ROLES, role, basename)), problem


def own_template_problem(roles: Path, role: str, basename: str) -> str | None:
    """Why `role` cannot be counted as taking the shared `basename` default, or None."""
    if not (roles / role).is_dir():
        return (
            f"{role} has no k8s/roles/{role}/ directory, so this case checks nothing."
        )
    if (roles / role / "templates" / f"{basename}.j2").is_file():
        return (
            f"{role} ships its own {basename}.j2 again while still listed as taking the "
            "shared default. Drop it from the census in this file, or delete the template."
        )
    return None


def test_a_census_role_with_no_role_directory_is_flagged(tmp_path):
    (tmp_path / "kept" / "templates").mkdir(parents=True)
    (tmp_path / "own" / "templates").mkdir(parents=True)
    (tmp_path / "own" / "templates" / "service.yaml.j2").touch()
    assert own_template_problem(tmp_path, "kept", "service.yaml") is None
    gone = own_template_problem(tmp_path, "gone", "service.yaml")
    own = own_template_problem(tmp_path, "own", "service.yaml")
    assert gone is not None and "no k8s/roles/gone/" in gone
    assert own is not None and "ships its own" in own


def test_a_default_route_carries_the_authelia_middleware_for_a_gated_entry():
    """bazarr's route is what it was before the template left the tree."""
    rendered = render_role_template("bazarr", "ingressroute-default.yaml.j2")
    assert "  name: bazarr\n" in rendered
    assert "Host(`bazarr.local." in rendered, (
        f"the entry's hostname no longer reaches the Host rule — rendered:\n{rendered}"
    )
    assert "- name: authelia\n" in rendered, (
        "a gated containers_list entry no longer reaches the rendered route — "
        f"rendered:\n{rendered}"
    )


def test_a_default_route_omits_the_authelia_middleware_for_an_open_entry():
    """jellyfin carries `auth_exempt`: the reject half of the pair above."""
    rendered = render_role_template("jellyfin", "ingressroute-default.yaml.j2")
    assert "  name: jellyfin\n" in rendered
    assert "- name: authelia\n" not in rendered, (
        "the shared default gated an entry that opted out of Authelia — rendered:\n"
        f"{rendered}"
    )
