"""`refresh_pending`: which pending restarts a host still owes after a manifest change.

A stub `systemctl` on PATH answers `show -p InvocationID` with the unit's current invocation.

Run: uv run pytest hosts/lib/tests/reconcile/test_reconcile_pending_restarts.py
"""

import pytest
from lib.proc_testing import fake_bin, path_with
from reconcile_lib import activate

ACTIVATIONS = {"/etc/a.conf": "restart:a.service", "/etc/b.conf": "restart:b.service"}


@pytest.fixture
def current_invocation(tmp_path, monkeypatch):
    """Make every unit's InvocationID read as the value the returned setter was last given."""
    bin_dir = fake_bin(tmp_path / "bin", systemctl='echo "$STUB_INVOCATION"\n')
    monkeypatch.setenv("PATH", path_with(bin_dir))
    return lambda value: monkeypatch.setenv("STUB_INVOCATION", value)


def test_a_named_unit_not_restarted_since_is_kept(current_invocation):
    current_invocation("inv-1")
    pending = {"a.service": "inv-1"}
    assert activate.refresh_pending(pending, ACTIVATIONS) == pending


def test_a_unit_restarted_since_is_dropped(current_invocation):
    current_invocation("inv-2")
    assert activate.refresh_pending({"a.service": "inv-1"}, ACTIVATIONS) == {}


def test_a_unit_the_manifest_no_longer_names_is_dropped(current_invocation):
    current_invocation("inv-1")
    assert activate.refresh_pending({"gone.service": "inv-1"}, ACTIVATIONS) == {}
