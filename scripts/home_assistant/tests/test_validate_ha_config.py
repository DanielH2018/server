"""Tests for scripts/home_assistant/validate_ha_config.py — the lightweight HA config validator."""

import shutil

import yaml
import pytest

from home_assistant.validate_ha_config import (
    HAConfigError,
    HAConfigLoader,
    ROLE_DIR,
    assemble_config,
    jinja_errors,
    load_config,
    shipped_dir_list_errors,
    uncoerced_macro_bool_uses,
    validate,
)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _load(path):
    with open(path) as f:
        return yaml.load(f, Loader=HAConfigLoader)


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"a.yaml": "recorder: 1\nrecorder: 2\n"}, id="top-level"),
        pytest.param(
            {"a.yaml": "data: !include b.yaml\n", "b.yaml": "k: 1\nk: 2\n"},
            id="include",
        ),
        pytest.param(
            {
                "a.yaml": "items: !include_dir_merge_list parts/\n",
                "parts/dup.yaml": "- id: x\n  alias: a\n  alias: b\n",
            },
            id="include-dir",
        ),
    ],
)
def test_loader_detects_duplicate_keys(tmp_path, files):
    for name, text in files.items():
        _write(tmp_path / name, text)
    with pytest.raises(HAConfigError, match="duplicate key"):
        _load(tmp_path / "a.yaml")


def test_loader_names_the_line_of_an_unquoted_template_value(tmp_path):
    _write(tmp_path / "a.yaml", "alias: x\nvalue_template: {{ states('a.b') }}\n")
    with pytest.raises(HAConfigError, match=r"unhashable key at .*a\.yaml:2"):
        _load(tmp_path / "a.yaml")


def test_loader_missing_include_raises(tmp_path):
    _write(tmp_path / "a.yaml", "x: !include nope.yaml\n")
    with pytest.raises(HAConfigError, match="not found"):
        _load(tmp_path / "a.yaml")


def test_loader_malformed_yaml_raises(tmp_path):
    _write(tmp_path / "bad.yaml", "foo: [1, 2\n")  # unclosed flow sequence
    with pytest.raises(yaml.YAMLError):
        _load(tmp_path / "bad.yaml")


def _write_root_files(role, configuration="{}\n"):
    """A minimal files/ root: every default root file, configuration.yaml as given."""
    for name in ("customize.yaml", "ui-lovelace.yaml"):
        _write(role / "files" / name, "{}\n")
    for name in ("scenes.yaml", "templates.yaml", "rest.yaml"):
        _write(role / "files" / name, "[]\n")
    _write(role / "files/configuration.yaml", configuration)


def test_assemble_rejects_ansible_markers(tmp_path):
    # fact: k8s/roles/home-assistant/CLAUDE.md#The one convention that breaks edits
    role = tmp_path / "role"
    _write_root_files(role, "homeassistant:\n  name: {{ ha_name }}\n")
    for d in ("automations", "scripts", "custom_templates"):
        (role / "files" / d).mkdir()
    with pytest.raises(HAConfigError, match="template marker"):
        assemble_config(role, tmp_path / "dest")


def test_real_config_structural_clean(tmp_path):
    assemble_config(ROLE_DIR, tmp_path)
    errors, trees = load_config(tmp_path)
    assert errors == [], errors
    assert len(trees) == 2  # configuration.yaml + ui-lovelace.yaml both loaded


def test_loader_rejects_circular_include(tmp_path):
    _write(tmp_path / "a.yaml", "x: !include b.yaml\n")
    _write(tmp_path / "b.yaml", "y: !include a.yaml\n")
    with pytest.raises(HAConfigError, match="circular"):
        _load(tmp_path / "a.yaml")


@pytest.mark.parametrize(
    ("merge", "wrong", "expected"),
    [("list", "id: mapping\n", "list"), ("named", "- one\n", "dict")],
)
def test_loader_include_dir_merge_rejects_a_file_of_the_wrong_shape(
    tmp_path, merge, wrong, expected
):
    # HA would silently ship nothing from such a file.
    _write(tmp_path / "a.yaml", f"items: !include_dir_merge_{merge} parts/\n")
    _write(tmp_path / "parts/bad.yaml", wrong)
    with pytest.raises(HAConfigError, match=f"must hold a YAML {expected}"):
        _load(tmp_path / "a.yaml")


def test_loader_include_dir_merge_list_rejects_missing_dir(tmp_path):
    _write(tmp_path / "a.yaml", "items: !include_dir_merge_list nope/\n")
    with pytest.raises(HAConfigError, match="not a directory"):
        _load(tmp_path / "a.yaml")


def test_loader_include_dir_merge_named_rejects_key_in_two_files(tmp_path):
    # HA would let b.yaml's copy silently shadow a.yaml's; the validator refuses it.
    _write(tmp_path / "a.yaml", "items: !include_dir_merge_named parts/\n")
    _write(tmp_path / "parts/a.yaml", "dup:\n  x: 1\n")
    _write(tmp_path / "parts/b.yaml", "dup:\n  x: 2\n")
    with pytest.raises(HAConfigError, match="'dup' is defined in both"):
        _load(tmp_path / "a.yaml")


def test_jinja_errors_flags_unclosed_inline_block(tmp_path):
    cdir = tmp_path / "ct"
    cdir.mkdir()
    trees = [{"automation": [{"value_template": "{% if x %}no end"}]}]
    errors = jinja_errors(trees, cdir)
    assert errors and "Jinja syntax error" in errors[0]


def test_jinja_errors_flags_bad_macro_file(tmp_path):
    cdir = tmp_path / "ct"
    cdir.mkdir()
    (cdir / "broken.jinja").write_text("{% macro f(x) %}{{ x }}\n")  # missing endmacro
    errors = jinja_errors([], cdir)
    assert any("broken.jinja" in e for e in errors)


def test_validate_real_config_is_clean():
    assert validate() == []


_BAD_AUTOMATION = """
- id: unlisted
  alias: Unlisted
  condition: "{{ on_or_held(states('sensor.x'), 1) or false }}"
  action:
    - service: notify.misspelled_phone
    - service: light.turn_on
      target:
        entity_id: [light.bedroom_lights, fan.tower_fan]
"""


def test_validate_reports_what_each_check_finds_in_a_copy_of_the_role(tmp_path):
    """The clean test above stays green when validate() stops running a check."""
    role = tmp_path / "role"
    for part in ("defaults", "files"):
        shutil.copytree(ROLE_DIR / part, role / part)
    _write(role / "files/automations/unlisted.yaml", _BAD_AUTOMATION)
    errors = "\n".join(validate(role))
    expected = (
        "unlisted.yaml is not in home_assistant_automation_files",
        "macro on_or_held() used as a boolean",
        "unresolved service call: notify.misspelled_phone",
        "light.bedroom_lights: unsanctioned writer automation.unlisted",
        "fan.tower_fan: unsanctioned writer automation.unlisted",
    )
    assert [error for error in expected if error not in errors] == []


def test_validate_reports_structural_error(tmp_path):
    role = tmp_path / "role"
    _write_root_files(role, "recorder:\n  x: 1\nrecorder:\n  y: 2\n")
    (role / "files/custom_templates").mkdir(parents=True)
    (role / "files/automations").mkdir(parents=True)
    (role / "files/scripts").mkdir(parents=True)
    errors = validate(role)
    assert any("duplicate key" in e for e in errors)


def _role_with_shipped_list(
    tmp_path,
    listed,
    on_disk,
    subdir="automations",
    var="home_assistant_automation_files",
):
    role = tmp_path / "role"
    _write(
        role / "defaults/main.yml",
        yaml.safe_dump({var: listed}),
    )
    for name in on_disk:
        _write(role / "files" / subdir / name, "[]\n")
    return shipped_dir_list_errors(role)


def test_automation_file_list_is_clean_when_it_matches_the_directory(tmp_path):
    assert (
        _role_with_shipped_list(tmp_path, ["a.yaml", "b.yaml"], ["b.yaml", "a.yaml"])
        == []
    )


@pytest.mark.parametrize(
    ("subdir", "var", "listed", "new"),
    [
        ("automations", "home_assistant_automation_files", "a.yaml", "new.yaml"),
        ("scripts", "home_assistant_script_files", "a.yaml", "new.yaml"),
        ("custom_templates", "home_assistant_template_files", "a.jinja", "new.jinja"),
        ("", "home_assistant_root_files", "configuration.yaml", "thresholds.yaml"),
        # A shell_command's script ships from the root list too.
        ("", "home_assistant_root_files", "configuration.yaml", "new.py"),
    ],
    ids=["automation", "script", "macro", "root-yaml", "root-script"],
)
def test_automation_file_list_flags_unlisted_file(tmp_path, subdir, var, listed, new):
    # HA would merge the file, but the ConfigMap would never carry it.
    # fact: k8s/roles/home-assistant/CLAUDE.md#The one convention that breaks edits
    # fact: .claude/skills/ha-edit-automation/SKILL.md#2. If it's math, put it in a tested macro — don't inline
    # fact: .claude/skills/ha-edit-automation/SKILL.md#5. Deploy + confirm it loaded
    # fact: .claude/agents/home-assistant-engineer.md#Method
    [error] = _role_with_shipped_list(tmp_path, [listed], [listed, new], subdir, var)
    assert f"{subdir}/{new} is not in {var}" in error


def test_automation_file_list_flags_missing_file(tmp_path):
    errors = _role_with_shipped_list(tmp_path, ["a.yaml", "gone.yaml"], ["a.yaml"])
    assert errors and "names gone.yaml" in errors[0]


def test_uncoerced_macro_bool_uses_truth_table():
    u = uncoerced_macro_bool_uses
    names = {"m", "n"}
    assert u("{{ m() and x }}", names) == ["m"]
    assert u("{{ x or m() }}", names) == ["m"]
    assert u("{{ not m() }}", names) == ["m"]
    assert u("{{ (m() | bool) and x }}", names) == []
    assert (
        u("{{ m() | bool and x }}", names) == []
    )  # filter binds tighter than `and` -> Filter operand
    assert u("{{ m() == 'wake' }}", names) == []
    assert u("{{ m() }}", names) == []
    assert (
        u("{{ states('x') and y }}", names) == []
    )  # unknown name, not a tracked macro
    assert u("{{ m() and n() }}", names) == ["m", "n"]  # both operands, sorted
