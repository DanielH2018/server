"""`resolved_manifest_files` and `carries_prune_label` read a role's entry and its builder's literals.

`render_tag` asks the first which files a role's builder must write: `service.yaml` and
`ingressroute.yaml` when the role's entry earns them. Neither runs the builder, so a value
that is no literal is refused rather than guessed.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_roles_manifest_files.py
"""

import pytest

from lib.k8s_roles import carries_prune_label, resolved_manifest_files
from lib.repo_paths import K8S_ROLES, builder_constant

# A role whose entry earns the default Service and route, so a derivation that stopped
# resolving fails by name.
TAKES_THE_DEFAULT = "freshrss"
ENTRY = {"name": "widget", "port": 80, "hostname": "w"}


def _role(tmp_path, builder):
    role = tmp_path / "widget"
    role.mkdir()
    (role / "builder.py").write_text(builder)
    return role


def test_an_entrys_port_and_hostname_earn_the_default_files(tmp_path):
    _role(tmp_path, "")
    assert resolved_manifest_files("widget", tmp_path, ENTRY) == {
        "service.yaml",
        "ingressroute.yaml",
    }
    assert resolved_manifest_files("widget", tmp_path, {"name": "widget"}) == set()


@pytest.mark.parametrize(
    "line",
    [
        'OMITTED_DEFAULTS = ["ingressroute.yaml"]',
        'OMITTED_DEFAULTS: list[str] = ["ingressroute.yaml"]',
    ],
)
def test_a_default_the_builder_omits_is_not_earned(tmp_path, line):
    _role(tmp_path, f"{line}\n")
    assert resolved_manifest_files("widget", tmp_path, ENTRY) == {"service.yaml"}


@pytest.mark.parametrize("value", ["omitted()", '"service.yaml"', "[NAME]"])
def test_an_omission_that_is_no_literal_list_is_flagged(tmp_path, value):
    _role(tmp_path, f"OMITTED_DEFAULTS = {value}\n")
    with pytest.raises(ValueError, match="OMITTED_DEFAULTS must be a literal list"):
        resolved_manifest_files("widget", tmp_path, ENTRY)


def test_a_role_keeps_the_prune_label_unless_its_builder_turns_it_off(tmp_path):
    role = _role(tmp_path, "")
    assert carries_prune_label(role) is True
    (role / "builder.py").write_text("PRUNE_LABEL = False\n")
    assert carries_prune_label(role) is False


def test_a_constant_no_reader_declares_is_flagged(tmp_path):
    with pytest.raises(ValueError, match="PRUNE is not one of"):
        builder_constant(_role(tmp_path, "PRUNE = False\n"), "PRUNE", True)


def test_the_real_tree_answers_both_ways():
    """Non-vacuity against the repo itself, not just synthetic roles."""
    # freshrss's entry earns both: its Service and its route.
    assert resolved_manifest_files(TAKES_THE_DEFAULT) == {
        "service.yaml",
        "ingressroute.yaml",
    }
    assert resolved_manifest_files("livesync") == {"service.yaml"}
    assert resolved_manifest_files("media-volume") == set()
    assert carries_prune_label(K8S_ROLES / "freshrss")
