"""A host package spec's enable links, shipped as symlinks.

systemd adds a `Wants=` for each unit *symlinked* from a `<target>.wants/` directory, so a spec
declares an enable link under `enable:` and the renderer ships it as an nfpm `type: symlink`
entry.

Run: uv run pytest scripts/renderer/tests/host/test_renderer_host_package_rules.py
"""

import os

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused

UNITS = "/usr/lib/systemd/system"


def _host(hosts, package: dict):
    """A tree whose daniel-pi0 spec is `package`, with its `u` source written beside it."""
    root = hosts(package)
    (root / "daniel-pi0" / "u").write_text("[Unit]\n")
    return root


def _contents(package) -> dict[str, dict]:
    spec: dict = as_object(yaml_fast.safe_load(package.nfpm_spec()), "nfpm.yaml")
    return {entry["dst"]: entry for entry in spec["contents"]}


@pytest.mark.parametrize(
    ("unit", "target"),
    [("homelab-u.timer", "timers.target"), ("homelab-x.service", "multi-user.target")],
)
def test_a_declared_enable_link_renders_an_nfpm_symlink_entry(hosts, unit, target):
    root = _host(
        hosts,
        {"files": [{"src": "u", "dst": f"{UNITS}/{unit}"}], "enable": {unit: target}},
    )

    entry = _contents(host_mode.render_host("daniel-pi0", root)).get(
        f"{UNITS}/{target}.wants/{unit}"
    )

    assert entry is not None
    assert (entry.get("type"), entry.get("src")) == ("symlink", f"../{unit}")


def test_a_declared_enable_link_is_written_as_a_relative_symlink(hosts, tmp_path):
    root = _host(
        hosts,
        {
            "files": [{"src": "u", "dst": f"{UNITS}/homelab-u.timer"}],
            "enable": {"homelab-u.timer": "timers.target"},
        },
    )
    out = tmp_path / "out"

    host_mode.write_packages([host_mode.render_host("daniel-pi0", root)], out)

    link = (
        out
        / "hosts/daniel-pi0/root/usr/lib/systemd/system/timers.target.wants/homelab-u.timer"
    )
    assert link.is_symlink()
    assert os.readlink(link) == "../homelab-u.timer"


def test_a_plain_file_entry_under_a_wants_directory_is_flagged(hosts):
    # The package installs the unit, so the manifest's own check finds nothing to refuse.
    root = _host(
        hosts,
        {
            "files": [
                {"src": "u", "dst": f"{UNITS}/homelab-u.timer"},
                {"src": "u", "dst": f"{UNITS}/timers.target.wants/homelab-u.timer"},
            ]
        },
    )
    with pytest.raises(RenderRefused, match="wants"):
        host_mode.render_host("daniel-pi0", root)
