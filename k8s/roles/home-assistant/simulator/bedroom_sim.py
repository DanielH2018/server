#!/usr/bin/env python3
"""Play random days through the bedroom's real automations and report what goes wrong.

Usage: uv run python k8s/roles/home-assistant/simulator/bedroom_sim.py {list,play,shrink,hunt,known}

`<command> --help` has each command's options, and docs/bedroom-simulator.md explains them.

Home Assistant pins its own Python and packages, so this file only prepares that environment and
hands over to `bedroom/cli.py`. The version is the one the role's Dockerfile ships. Nothing here
reaches the live house.
"""

import hashlib
import io
import os
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCKERFILE = HERE.parent / "templates" / "Dockerfile.j2"
CACHE = Path.home() / ".cache" / "bedroom-sim"
PYTHON = "3.14"
TIME_MACHINE = "3.6.0"
# The version Marketplace installed on the live house. It is not in git, so check
# `update.adaptive_lighting_update` before you trust a finding about Adaptive Lighting.
LIGHTING = "1.35.1"
LIGHTING_SHA256 = "dec8db6b168427348685d74e9aed190a7be050ddd6f539ad13ebb1d4c249aadf"
LIGHTING_URL = (
    "https://codeload.github.com/basnijholt/adaptive-lighting/tar.gz/refs/tags/v"
    + LIGHTING
)


def home_assistant_version(dockerfile: str) -> str:
    """The Home Assistant release a Dockerfile's base image carries."""
    found = re.search(
        r"^FROM \S+/homeassistant:(\d+\.\d+\.\d+)", dockerfile, re.MULTILINE
    )
    if not found:
        raise SystemExit(f"{DOCKERFILE} names no homeassistant base image")
    return found[1]


def adaptive_lighting() -> Path:
    """The Adaptive Lighting component, fetched once and checked against its hash."""
    target = CACHE / f"adaptive-lighting-{LIGHTING}"
    component = (
        target / f"adaptive-lighting-{LIGHTING}/custom_components/adaptive_lighting"
    )
    if not component.is_dir():
        with urllib.request.urlopen(LIGHTING_URL, timeout=60) as response:
            archive = response.read()
        if hashlib.sha256(archive).hexdigest() != LIGHTING_SHA256:
            raise SystemExit(f"{LIGHTING_URL} does not match its recorded hash")
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(target, filter="data")
    return component


def main() -> None:
    if sys.argv[1:] in ([], ["-h"], ["--help"]):
        print(__doc__)
        return
    version = home_assistant_version(DOCKERFILE.read_text())
    command = ["uv", "run", "--no-project", "--quiet", "--python", PYTHON]
    # DECIDED: the simulator skips pyproject.toml's seven-day hold for `homeassistant` alone (operator,
    # 2026-12-23), because the house already runs that release. Everything it pulls in still waits.
    command += ["--exclude-newer-package", "homeassistant=false"]
    command += [
        "--with",
        f"homeassistant=={version}",
        "--with",
        f"time-machine=={TIME_MACHINE}",
    ]
    command += ["python", "-m", "bedroom", "--lighting", str(adaptive_lighting())]
    os.environ["PYTHONPATH"] = str(HERE)
    os.execvp("uv", [*command, *sys.argv[1:]])


if __name__ == "__main__":
    main()
