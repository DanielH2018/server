"""Render netpol-baseline's verify Job for the tests that read it.

Shared by test_netpol_baseline_verify.py and test_netpol_baseline_flux_gates.py.
"""

from _role_copy import manifest_docs, render_role
from lib.tag_kinds import VERIFY

TAG = "netpol-baseline"


def verify_docs(overrides=None) -> list[dict]:
    """The `netpol-baseline-verify` documents the tag renders under `overrides`."""
    return manifest_docs(render_role(TAG, overrides).kinds[VERIFY])


def env_of(container) -> dict[str, str]:
    return {e["name"]: e.get("value") for e in container["env"]}
