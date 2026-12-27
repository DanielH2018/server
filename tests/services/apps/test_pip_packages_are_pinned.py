"""Guard: every pip package an image installs by name is pinned to an exact release.

An unpinned name re-resolves to the newest PyPI release on each rebuild. Read from the RENDERED
Dockerfile, the text the build uses. ical-proxy's pins are
test_ical_proxy_pins_match_uv_lock.py's, and airflow's providers come from its constraints file.

Run: uv run pytest tests/services/apps/test_pip_packages_are_pinned.py
"""

import re

import pytest

from _k8s_render import rendered_build_text

KNOWN_DEPS = {
    "code-server": {"uv", "ruff", "pandas"},
    "homelab-mcp": {"mcp", "httpx", "uvicorn"},
    "vault-mcp": {"mcp", "pyyaml", "uvicorn"},
}


def pip_pins(dockerfile: str) -> dict[str, str | None]:
    """Each package a `pip install` names, mapped to its `==` version, None when it has none."""
    code = re.sub(r"^\s*#.*\n", "", dockerfile, flags=re.MULTILINE).replace("\\\n", " ")
    pins: dict[str, str | None] = {}
    for packages in re.findall(r"pip install\s+([^&\n]*)", code):
        for token in packages.split():
            if not token.startswith("-"):
                name, sep, version = token.strip("'\"").partition("==")
                pins[name] = version if sep else None
    return pins


@pytest.mark.parametrize("role", sorted(KNOWN_DEPS))
def test_every_pip_package_is_pinned_exactly(role: str) -> None:
    pins = pip_pins(rendered_build_text(role))
    missing = KNOWN_DEPS[role] - set(pins)
    assert not missing, f"no pip install names {sorted(missing)}"
    floating = {
        n for n, v in pins.items() if not re.fullmatch(r"\d+\.\d+\.\d+", v or "")
    }
    assert not floating, f"pip package(s) not pinned to an exact release: {floating}"


def test_a_bare_package_reads_as_unpinned() -> None:
    text = (
        "RUN pip install --no-cache-dir 'mcp<2' uvicorn==0.1.0\n"
        "RUN venv/bin/pip install \\\n        uv==1.0.0 \\\n        ruff \\\n    && true\n"
    )
    assert pip_pins(text) == {
        "mcp<2": None,
        "uvicorn": "0.1.0",
        "uv": "1.0.0",
        "ruff": None,
    }
