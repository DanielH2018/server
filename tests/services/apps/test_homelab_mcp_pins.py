"""Guard: the MCP images' pip deps are pinned exactly.

homelab-mcp and vault-mcp both build MCPServer servers, so each is held to the same rule.

The Dockerfile pins each pip dependency exactly behind a digest-pinned base, so a rebuild
resolves nothing. The pins are read off the RENDERED Dockerfile, the text k8s/image-builder
stages for the build.

Run: uv run pytest tests/services/apps/test_homelab_mcp_pins.py
"""

import re

import pytest

from _k8s_render import rendered_build_text

KNOWN_DEPS = {
    "homelab-mcp": frozenset({"mcp", "httpx", "uvicorn"}),
    "vault-mcp": frozenset({"mcp", "pyyaml", "uvicorn"}),
}


def pip_pins(dockerfile: str) -> dict[str, str | None]:
    """Each package on the `pip install` line mapped to its `==` version, None when bare."""
    m = re.search(r"pip install\s+(.*)", dockerfile)
    assert m, "no pip install line"
    pins: dict[str, str | None] = {}
    for token in m.group(1).split():
        if token.startswith("-"):
            continue
        name, sep, version = token.strip("'\"").partition("==")
        pins[name] = version if sep else None
    return pins


@pytest.mark.parametrize("role", sorted(KNOWN_DEPS))
def test_every_pip_package_is_pinned_exactly(role: str) -> None:
    pins = pip_pins(rendered_build_text(role))
    missing = KNOWN_DEPS[role] - set(pins)
    assert not missing, f"pip line lost {sorted(missing)}"
    bare = sorted(name for name, version in pins.items() if version is None)
    assert not bare, f"unpinned pip package(s): {bare}"
    ranged = sorted(
        name
        for name, version in pins.items()
        if not re.match(r"^\d+\.\d+\.\d+$", version or "")
    )
    assert not ranged, f"pip package(s) not pinned to an exact release: {ranged}"


def test_a_bare_package_reads_as_unpinned() -> None:
    assert pip_pins("RUN pip install --no-cache-dir 'mcp<2' httpx uvicorn==0.1.0") == {
        "mcp<2": None,
        "httpx": None,
        "uvicorn": "0.1.0",
    }
