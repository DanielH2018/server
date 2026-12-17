"""`resolved_manifest_files` reads every value shape a caller writes a file list in.

`render_tag` asks it which files a role's builder must write: `service.yaml` and
`ingressroute.yaml` when the role's entry earns them. A shape it fails to read returns fewer
names, and a builder that leaves one out renders green.

Most roles pass no list and take the derivation from their entry. A list a role does pass
comes in three shapes, and the third is the one a YAML load cannot reach: a folded `>-`
Jinja expression.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_roles_manifest_files.py
"""

import pytest

from lib.k8s_roles import resolved_manifest_files

# A role whose entry earns the default Service and route, so a derivation that stopped
# resolving fails by name.
TAKES_THE_DEFAULT = "bazarr"


def _role(tmp_path, name, defaults_body):
    role = tmp_path / name
    (role / "defaults").mkdir(parents=True)
    (role / "templates").mkdir()
    (role / "defaults" / "main.yml").write_text(defaults_body)
    return role


def test_an_inline_list_is_read(tmp_path):
    _role(
        tmp_path,
        "widget",
        "---\n"
        "manifests_files: [deployment.yaml, service.yaml]\n"
        "manifests_rollout: widget\n",
    )
    assert resolved_manifest_files("widget", tmp_path) == {
        "deployment.yaml",
        "service.yaml",
    }


def test_a_block_list_is_read(tmp_path):
    _role(
        tmp_path,
        "widget",
        "---\nmanifests_files:\n  - deployment.yaml\n  - service.yaml\n",
    )
    assert resolved_manifest_files("widget", tmp_path) == {
        "deployment.yaml",
        "service.yaml",
    }


def test_a_folded_jinja_expression_is_read(tmp_path):
    """authelia, navidrome and traefik write it this way; no YAML load resolves it to a list."""
    _role(
        tmp_path,
        "widget",
        "---\n"
        "manifests_files: >-\n"
        "  {{ ([] if widget_manage_claim | bool else ['pvc.yaml'])\n"
        "     + ['deployment.yaml', 'service.yaml'] }}\n"
        "manifests_rollout: widget\n",
    )
    assert resolved_manifest_files("widget", tmp_path) == {
        "pvc.yaml",
        "deployment.yaml",
        "service.yaml",
    }


def test_a_sibling_key_is_not_read_as_a_manifest(tmp_path):
    """The value region ends at the next key indented no deeper than `manifests_files:`."""
    _role(
        tmp_path,
        "widget",
        "---\n"
        "manifests_files:\n  - deployment.yaml\n"
        "manifests_deferred_dir_name: widget-later\n"
        "loop_control:\n  label: other.yaml\n",
    )
    assert resolved_manifest_files("widget", tmp_path) == {"deployment.yaml"}


def test_a_name_in_a_comment_is_not_read(tmp_path):
    """A comment beside a list may mention a file; only the items count."""
    _role(
        tmp_path,
        "widget",
        "---\n"
        "manifests_exclude_files:\n"
        "  # macro.yaml is imported by deployment.yaml, not applied.\n"
        "  - macro.yaml  # and so is not service.yaml\n",
    )
    assert resolved_manifest_files("widget", tmp_path) == set()
    assert resolved_manifest_files("widget", tmp_path, {"port": 80}) == {"service.yaml"}


def test_a_name_in_a_list_item_is_read(tmp_path):
    _role(
        tmp_path,
        "widget",
        "---\nmanifests_exclude_files:\n  - service.yaml\n",
    )
    assert resolved_manifest_files("widget", tmp_path, {"port": 80}) == set()


def test_a_role_with_no_defaults_file_raises(tmp_path):
    (tmp_path / "widget").mkdir()
    with pytest.raises(ValueError, match=r"widget has no defaults/main\.yml"):
        resolved_manifest_files("widget", tmp_path)


def test_an_entrys_port_and_hostname_earn_the_default_files(tmp_path):
    _role(tmp_path, "widget", "---\nmanifests_exclude_files: [ingressroute.yaml]\n")
    entry = {"name": "widget", "port": 80, "hostname": "w"}
    assert resolved_manifest_files("widget", tmp_path, entry) == {"service.yaml"}
    assert resolved_manifest_files("widget", tmp_path, {"name": "widget"}) == set()


def test_the_real_tree_answers_both_ways():
    """Non-vacuity against the repo itself, not just synthetic roles."""
    # bazarr's entry earns both: its Service and its route.
    assert {"service.yaml", "ingressroute.yaml"} <= resolved_manifest_files(
        TAKES_THE_DEFAULT
    )
    assert resolved_manifest_files("media-volume") == set()


def test_a_folded_list_in_defaults_is_read(tmp_path):
    _role(
        tmp_path,
        "widget",
        "---\n"
        "manifests_files: >-\n"
        "  {{ ['deployment.yaml'] + (['route.yaml'] if lever | bool else []) }}\n"
        "\n"
        "other: unrelated.yaml\n",
    )
    assert resolved_manifest_files("widget", tmp_path) == {
        "deployment.yaml",
        "route.yaml",
    }
