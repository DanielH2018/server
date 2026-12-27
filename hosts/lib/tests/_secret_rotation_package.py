"""The checkout-timer components of `secret-rotation` and `loki-route-witness`, and their paths."""

from pathlib import Path

from _checkout_package import render_daniel_box

from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
LIB = "/usr/lib/homelab"


def render_fixture(tmp_path: Path, components: tuple[str, ...]) -> host_mode.Package:
    return render_daniel_box(tmp_path, *components)


def text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()
