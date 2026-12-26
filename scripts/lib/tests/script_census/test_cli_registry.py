"""Registry: the `--list` renderer and the completeness guard, each as a red-proof pair."""

import pytest

from lib.cli_registry import Registry


def test_assert_complete_rejects_an_unregistered_module():
    reg = Registry("t")
    reg.add("disk", lambda: 1, module="host")
    with pytest.raises(AssertionError):
        reg.assert_complete({"host", "unregistered_stub"})
