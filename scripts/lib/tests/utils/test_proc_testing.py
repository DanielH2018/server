"""`lib.proc_testing` — the shared test runner and fake-binary writer.

Run: uv run pytest scripts/lib/tests/utils/test_proc_testing.py
"""

from lib.proc_testing import fake_bin, run


def test_stub_bin_shadows_the_real_binary(tmp_path):
    """The property the whole module exists for: the stub is found before `/usr/bin`."""
    stubs = fake_bin(tmp_path / "bin", env="echo shadowed\n")
    assert run(["env"], stub_bin=stubs).stdout.strip() == "shadowed"
