"""Registry: the `--list` renderer and the completeness guard, each as a red-proof pair."""

import sys
from types import ModuleType

import pytest

from lib.cli_registry import Registry, package_entry_points


def test_add_registers_a_lookable_entry():
    reg = Registry("t")
    reg.add("disk", lambda: 1, description="disk usage")
    assert "disk" in reg
    assert reg.get("disk").description == "disk usage"
    assert reg.names() == ["disk"]


def test_add_rejects_a_duplicate_name():
    reg = Registry("t")
    reg.add("disk", lambda: 1)
    with pytest.raises(ValueError, match="duplicate entry"):
        reg.add("disk", lambda: 2)


def test_render_list_is_sorted_with_descriptions():
    reg = Registry("t")
    reg.add("mem", lambda: 1, description="memory usage")
    reg.add("disk", lambda: 1, description="disk usage")
    lines = reg.render_list()
    assert lines == ["disk  disk usage", "mem   memory usage"]


def test_assert_complete_accepts_a_matching_module_set():
    reg = Registry("t")
    reg.add("disk", lambda: 1, module="host")
    reg.add("mem", lambda: 1, module="host")
    reg.add("alerts", lambda: 1, module="alerts")
    reg.assert_complete({"host", "alerts"})  # must not raise


def test_assert_complete_rejects_an_unregistered_module():
    reg = Registry("t")
    reg.add("disk", lambda: 1, module="host")
    with pytest.raises(AssertionError):
        reg.assert_complete({"host", "unregistered_stub"})


def test_package_entry_points_finds_run_and_main_modules(monkeypatch, tmp_path):
    sources = {
        "alerts": "def run_alerts(): ...",
        "usage": "def main(): ...",
        "core": "def runner(): ...",
        "importer": "from fake_probe_lib.alerts import run_alerts",
        "_private": "def main(): ...",
    }
    for name, source in sources.items():
        (tmp_path / f"{name}.py").write_text(source)
    package = ModuleType("fake_probe_lib")
    package.__path__ = [str(tmp_path)]
    monkeypatch.setitem(sys.modules, "fake_probe_lib", package)
    assert package_entry_points(package) == ["alerts", "usage"]
