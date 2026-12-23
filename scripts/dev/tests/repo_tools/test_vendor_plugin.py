"""`vendor_manifest.py` on a Traefik plugin: which files it keeps, and what its pin refuses.

Run: uv run pytest scripts/dev/tests/repo_tools/test_vendor_plugin.py
"""

import io
import subprocess
import tarfile

import pytest

from dev.vendor_manifest import check_tree, main, plugin_files

KEPT = {
    ".traefik.yml": b"import: example.invalid/demo\n",
    "LICENSE": b"licence\n",
    "demo.go": b"package demo\n",
    "pkg/ip/ip.go": b"package ip\n",
    "vendor/example.invalid/dep/dep.go": b"package dep\n",
}
DROPPED = {
    "README.md": b"readme\n",
    "go.mod": b"module example.invalid/demo\n",
    "demo_test.go": b"package demo\n",
    "examples/.traefik.yml": b"import: other\n",
    "tests/mock/go.mod": b"module mock\n",
    "tests/mock/main.go": b"package main\n",
    "tests/mock/sub/sub.go": b"package sub\n",
}
DEFAULTS = """\
demo_version: v1.0.0
demo_vendored_plugins:
  - name: demo
    url: "https://example.invalid/{{ demo_version }}.tar.gz"
    fetched_url: ""
    tree_sha256: ""
"""


def _archive(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, body in files.items():
            info = tarfile.TarInfo(f"demo-1.0.0/{name}")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return out.getvalue()


def _refresh(roles, files):
    body = _archive(files)
    return main(["demo"], roles=roles, fetcher=lambda url: (200, iter([body])))


def _tree(role):
    root = role / "files" / "plugins" / "demo"
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


@pytest.fixture
def role(tmp_path):
    """A role whose plugin the tool itself vendored, from `KEPT | DROPPED`."""
    role = tmp_path / "demo"
    (role / "defaults").mkdir(parents=True)
    (role / "defaults" / "main.yml").write_text(DEFAULTS)
    assert _refresh(tmp_path, KEPT | DROPPED) == 0
    return role


def _bump(role):
    defaults = role / "defaults" / "main.yml"
    defaults.write_text(defaults.read_text().replace("v1.0.0", "v1.1.0", 1))


def test_a_refresh_keeps_what_traefik_interprets_and_its_pin_is_clean(role):
    assert _tree(role) == KEPT
    assert check_tree(role.parent) == []


def test_the_pin_is_the_digest_of_a_sha256sum_listing(role):
    """So an operator can check the copy with no tool from this repo."""
    listing = subprocess.run(
        "find . -type f -printf '%P\\n' | LC_ALL=C sort | xargs sha256sum | sha256sum",
        shell=True,
        cwd=role / "files" / "plugins" / "demo",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert (
        f'tree_sha256: "{listing.split()[0]}"'
        in (role / "defaults" / "main.yml").read_text()
    )


@pytest.mark.parametrize("name", ["demo.go", "pkg/ip/extra.go"])
def test_an_edited_or_added_file_is_flagged(role, name):
    (role / "files" / "plugins" / "demo" / name).write_bytes(b"package edited\n")
    [problem] = check_tree(role.parent)
    assert "demo: demo hashes" in problem


def test_a_version_bump_without_a_refresh_is_flagged(role):
    _bump(role)
    [problem] = check_tree(role.parent)
    assert "url renders https://example.invalid/v1.1.0.tar.gz" in problem


def test_a_bump_replaces_the_whole_tree(role):
    _bump(role)
    bumped = {k: v for k, v in KEPT.items() if k != "pkg/ip/ip.go"} | {
        "pkg/net/net.go": b"package net\n"
    }
    assert _refresh(role.parent, bumped) == 0
    assert _tree(role) == bumped
    assert check_tree(role.parent) == []


def test_changed_bytes_under_the_pinned_url_are_refused(role, capsys):
    assert _refresh(role.parent, KEPT | {"demo.go": b"package moved\n"}) == 1
    assert _tree(role) == KEPT
    assert "Upstream changed the bytes under a pinned URL" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("archive", "reason"),
    [
        (b"<html>not an archive</html>", "not a gzipped tar"),
        (_archive({"demo.go": b"package demo\n"}), "no .traefik.yml"),
        (_archive(KEPT | {"../../evil.go": b"package evil\n"}), "holds the path"),
    ],
    ids=["not_an_archive", "no_plugin_manifest", "path_climbs_out"],
)
def test_an_archive_that_is_no_plugin_is_refused(archive, reason):
    with pytest.raises(ValueError, match=reason):
        plugin_files(archive)
