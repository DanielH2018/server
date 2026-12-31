"""Tests for the role "At a glance" generator: the facts, the in-place writer, and the gate.

The gate is `test_every_deployed_role_block_matches_what_the_generator_writes_now`: it fails
when a role's sources move without the block being regenerated.
"""

import shutil

import pytest
import yaml

from docs import gen_role_glance as g
from lib.estate import Inventory

KNOWN_SERVICES = frozenset(
    {"sonarr", "traefik", "authelia", "home-assistant", "pihole"}
)


@pytest.mark.parametrize(
    ("ref", "repository"),
    [
        ("lscr.io/linuxserver/sonarr:4.0.19.2979-ls322", "lscr.io/linuxserver/sonarr"),
        (
            "ghcr.io/gethomepage/homepage:latest@sha256:a0b71c8e",
            "ghcr.io/gethomepage/homepage",
        ),
        ("alpine", "alpine"),
        ("localhost:5000/valheim:latest", "localhost:5000/valheim"),
    ],
)
def test_image_repository_drops_the_tag_and_digest(ref, repository):
    assert g.image_repository(ref) == repository


def test_image_vars_reads_the_role_defaults_then_a_shared_pin_its_builder_names(
    tmp_path,
):
    (tmp_path / "builder.py").write_text('image = ctx["k8s_python_image"]\n')
    defaults = {"crowdsec_k8s_lapi_port": 8080, "crowdsec_k8s_bouncer_image": "b:1"}
    group_vars = {"k8s_python_image": "python:3", "k8s_alpine_image": "a:1"}
    assert g.image_vars(tmp_path, defaults, group_vars) == [
        ("crowdsec_k8s_bouncer_image", "b:1"),
        ("k8s_python_image", "python:3"),
    ]


def test_image_vars_follows_a_shared_builder_function_to_the_pin_it_reads(tmp_path):
    """`servarr.deployment` reads exportarr's pin through `exportarr`."""
    pins = {"k8s_exportarr_image": "e:1", "k8s_wireguard_image": "w:1"}
    builder = tmp_path / "builder.py"
    builder.write_text("servarr.deployment(ctx)\n")
    assert g.image_vars(tmp_path, {}, pins) == [("k8s_exportarr_image", "e:1")]
    builder.write_text("servarr.login_env(ctx)\n")
    assert g.image_vars(tmp_path, {}, pins) == []


def test_image_vars_follows_a_shared_builder_into_the_module_it_imports(tmp_path):
    """`cron.script_pod` reads the Python pin through `digest_job.script_container`."""
    pins = {"k8s_python_image": "python:3", "k8s_alpine_image": "a:1"}
    builder = tmp_path / "builder.py"
    builder.write_text("cron.script_pod(ctx)\n")
    assert g.image_vars(tmp_path, {}, pins) == [("k8s_python_image", "python:3")]
    builder.write_text("cron.cron_job()\n")
    assert g.image_vars(tmp_path, {}, pins) == []


def test_the_ghcr_prefix_matches_the_renderers():
    from renderer.renderer_lib import images

    assert g.GHCR == images.GHCR


BLOCK = g.render_block(["- **Applied by:** x"])
DOC = (
    "# x\n\nIntro.\n\n## At a glance\n- **Why:** hand-written reasoning.\n\n## Traps\n"
)


def test_render_doc_inserts_the_block_under_the_heading_and_keeps_the_prose():
    out = g.render_doc(DOC, BLOCK)
    assert out == (
        "# x\n\nIntro.\n\n## At a glance\n" + BLOCK + "\n"
        "- **Why:** hand-written reasoning.\n\n## Traps\n"
    )


def test_render_doc_replaces_a_stale_block_and_is_idempotent():
    first = g.render_doc(DOC, g.render_block(["- **Applied by:** old"]))
    second = g.render_doc(first, BLOCK)
    assert second == g.render_doc(DOC, BLOCK)
    assert g.render_doc(second, BLOCK) == second


def test_render_doc_refuses_an_unterminated_block():
    broken = "## At a glance\n" + g.BEGIN + "\n- x\n\n## Traps\n"
    with pytest.raises(ValueError, match="no `<!-- /generated_from -->`"):
        g.render_doc(broken, BLOCK)


def test_every_deployed_role_block_matches_what_the_generator_writes_now():
    """A committed block that differs from a fresh render is a hand edit or a moved source."""
    stale = g.stale_docs(write=False)
    assert stale == [], (
        f"stale At a glance block in {stale}; run `uv run python {g.SELF}` and commit"
    )


def test_the_gate_covers_the_known_services():
    # An empty service list would make the gate above pass on nothing.
    names = {e["name"] for e in g.Estate().k8s_entries().values()}
    assert KNOWN_SERVICES <= names, sorted(KNOWN_SERVICES - names)


def _estate_of(tmp_path, entry):
    """An estate whose service list holds `entry` alone."""
    services = tmp_path / "services.yml"
    services.write_text(yaml.safe_dump({"containers_list": [entry]}))
    return g.Estate(Inventory(services=services))


def test_a_hand_edited_block_is_flagged(tmp_path):
    """The gate's rejecting half: a copy of sonarr is clean, and one changed value makes it stale."""
    estate = _estate_of(tmp_path, g.Estate().k8s_entries()["sonarr"])
    roles = tmp_path / "roles"
    for name in ("sonarr", "media-volume"):
        shutil.copytree(g.K8S_ROLES / name, roles / name)
    assert g.stale_k8s_docs(write=False, estate=estate, k8s_roles=roles) == []

    page = roles / "sonarr" / "CLAUDE.md"
    doc = page.read_text()
    assert "`land.sh --tags=sonarr`" in doc
    page.write_text(doc.replace("`land.sh --tags=sonarr`", "`land.sh --tags=sonar`", 1))
    assert g.stale_k8s_docs(write=False, estate=estate, k8s_roles=roles) == [
        "k8s/sonarr"
    ]


def test_a_flux_owned_role_swaps_only_its_built_image_for_ghcr(tmp_path):
    """valheim pins an upstream server image beside the mods image it builds.

    The entry carries no `owner`, so a service-list entry alone must select the GHCR repository.
    """
    entry = dict(g.Estate().k8s_entries()["valheim"])
    entry.pop("owner", None)
    roles = tmp_path / "roles"
    shutil.copytree(g.K8S_ROLES / "valheim", roles / "valheim")
    g.stale_k8s_docs(write=True, estate=_estate_of(tmp_path, entry), k8s_roles=roles)
    doc = (roles / "valheim" / "CLAUDE.md").read_text()
    block = " ".join(doc.split(g.END)[0].split(g.BEGIN)[-1].split())
    images = block.split("**Images:**")[1].split("- **")[0]
    assert "`ghcr.io/community-valheim-tools/valheim-server`" in images
    assert f"`{g.GHCR}/valheim`" in images


def test_the_committed_blocks_name_a_tier_from_each_list():
    """Non-vacuity: a resolver that stopped matching would print `unknown` everywhere and pass."""
    # `render_block` wraps a long Claims line, so read each doc with its whitespace folded.
    sonarr = " ".join((g.K8S_ROLES / "sonarr" / "CLAUDE.md").read_text().split())
    crowdsec = " ".join((g.K8S_ROLES / "crowdsec" / "CLAUDE.md").read_text().split())
    assert "`sonarr-config` (weekly -> B2 (default target))" in sonarr
    assert "`media-data` (not Longhorn (media-local))" in sonarr
    assert (
        "`crowdsec-db` (no backup (listed in k3s_longhorn_nobackup_volumes))"
        in crowdsec
    )


@pytest.mark.parametrize(
    "role, route",
    [
        (
            "livesync",
            "`livesync.<domain>` · `livesync.local.<domain>` (no browser page)",
        ),
        ("homelab-mcp", "`mcp.local.<domain>` (no browser page, LAN only)"),
    ],
)
def test_a_route_without_a_page_names_the_public_host_only_when_there_is_one(
    role, route
):
    estate = g.Estate()
    lines = g.glance_lines(
        estate.k8s_entries()[role], g.K8S_ROLES / role, group_vars=estate.group_vars
    )

    [found] = [line for line in lines if line.startswith("- **Route:**")]
    assert found.startswith(f"- **Route:** {route}, ")
