"""Registry: the `--list` renderer and the completeness guard, each as a red-proof pair."""

import pytest

from lib.cli_registry import Registry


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


def test_assert_complete_rejects_an_unregistered_module():
    reg = Registry("t")
    reg.add("disk", lambda: 1, module="host")
    with pytest.raises(AssertionError):
        reg.assert_complete({"host", "unregistered_stub"})
