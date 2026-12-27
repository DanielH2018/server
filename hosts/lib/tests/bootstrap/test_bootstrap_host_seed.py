"""`hosts/bootstrap-host.sh --tools-seed` on a fake host, online with a stub curl.

Run: uv run pytest hosts/lib/tests/bootstrap/test_bootstrap_host_seed.py
"""

from pathlib import Path

from _bootstrap_host import FakeHost


def _online_box_with_a_seed(tmp_path) -> tuple[FakeHost, Path]:
    """A stocked online daniel-box and its empty seed directory."""
    host = FakeHost(tmp_path, hostname="daniel-box")
    host.stock_kit()
    seed = tmp_path / "seed"
    seed.mkdir()
    host._stub(
        "curl",
        'for arg; do [ "$prev" = -o ] && dest=$arg; prev=$arg; url=$arg; done\n'
        f'cp "{host.kit}/${{url##*/}}" "$dest"',
    )
    return host, seed


def test_a_tools_seed_k3s_that_differs_from_its_checksum_list_is_refused(tmp_path):
    host, seed = _online_box_with_a_seed(tmp_path)
    (seed / "k3s").write_text("not the listed k3s")
    (seed / "sha256sum-amd64.txt").write_bytes(
        (host.kit / "sha256sum-amd64.txt").read_bytes()
    )

    result = host.run(
        "daniel-box",
        "--local-build",
        str(host.clone(tmp_path)),
        "--tools-seed",
        str(seed),
    )

    assert result.returncode == 1
    assert "k3s does not match sha256sum-amd64.txt" in result.stderr
    assert not (host.root / "installer.runs").exists()
