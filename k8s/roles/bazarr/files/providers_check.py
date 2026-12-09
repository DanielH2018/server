#!/usr/bin/env python3
"""The bazarr-providers-check CronJob's entry point: a log-only drift check.

Reads `general.enabled_providers` from Bazarr's `GET /api/system/settings` and compares it with
the list the role keeps in `bazarr_k8s_subtitle_providers`. It prints one verdict line,
`bazarr-providers-check: <message>`, to stdout. The pod log is the evidence;
`probe.py loki-query '{container="bazarr-providers-check"}'` reads it.

Bazarr keeps its providers in its own database on the PVC, so only the live API can say which
are enabled. The check never writes to Bazarr and pages nobody. Changing the list in the role's
defaults, or the provider in the UI, is a human decision.

Drift is a result, not a failure, so it exits 0 as a match does. An unreachable API, a rejected
key, an unexpected payload or a missing setting exits non-zero and leaves the Job Failed.

Environment:
    BAZARR_URL                  the Bazarr base URL.
    BAZARR_API_KEY_HEADER       `X-API-KEY: <key>`, from the bazarr-providers-check Secret.
    BAZARR_EXPECTED_PROVIDERS   the expected provider names, comma-separated.

Run: python3 providers_check.py (no arguments).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Callable, Mapping

TAG = "bazarr-providers-check"
REQUEST_TIMEOUT_S = 15
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_CONFIG = 2


def compare(enabled: set[str], expected: set[str]) -> str | None:
    """Returns the drift sentence for the two provider sets, or None when they match."""
    parts = []
    if missing := sorted(expected - enabled):
        parts.append(f"expected but not enabled: {', '.join(missing)}")
    if extra := sorted(enabled - expected):
        parts.append(f"enabled but not expected: {', '.join(extra)}")
    return "; ".join(parts) or None


def parse_enabled_providers(body: object) -> set[str]:
    """Returns the enabled provider names from a settings response body.

    Raises:
        ValueError: The body is not the settings shape.
    """
    general = body.get("general") if isinstance(body, dict) else None
    enabled = general.get("enabled_providers") if isinstance(general, dict) else None
    if not isinstance(enabled, list) or not all(isinstance(p, str) for p in enabled):
        raise ValueError("general.enabled_providers is missing or not a list of names")
    return set(enabled)


def fetch_enabled_providers(base_url: str, header: str) -> set[str]:
    """Returns the provider names Bazarr reports as enabled.

    Raises:
        OSError: The API is unreachable or answered an error status.
        ValueError: The body is not the settings shape.
    """
    name, _, value = header.partition(": ")
    request = urllib.request.Request(
        f"{base_url}/api/system/settings", headers={name: value}
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
        return parse_enabled_providers(json.load(response))


def run(
    env: Mapping[str, str],
    *,
    fetch: Callable[[str, str], set[str]] = fetch_enabled_providers,
    emit: Callable[[str], None] = print,
) -> int:
    """Runs the check once and emits its verdict line.

    Args:
        env: The process environment, holding the three variables the module docstring names.
        fetch: fetch_enabled_providers, or a stand-in.
        emit: Writes one output line.

    Returns:
        0 for a match or drift, otherwise the non-zero code the verdict names.
    """
    base_url = env.get("BAZARR_URL", "")
    header = env.get("BAZARR_API_KEY_HEADER", "")
    expected = {p for p in env.get("BAZARR_EXPECTED_PROVIDERS", "").split(",") if p}
    if not (base_url and ": " in header and expected):
        emit(
            f"{TAG}: BAZARR_URL, BAZARR_API_KEY_HEADER or BAZARR_EXPECTED_PROVIDERS missing"
        )
        return EXIT_BAD_CONFIG
    try:
        enabled = fetch(base_url, header)
    except (OSError, ValueError) as exc:
        emit(f"{TAG}: cannot read providers: {type(exc).__name__}: {exc}")
        return EXIT_FAILED
    drift = compare(enabled, expected)
    if drift:
        emit(f"{TAG}: DRIFT: {drift}")
    else:
        emit(f"{TAG}: ok: {len(enabled)} providers match: {', '.join(sorted(enabled))}")
    return EXIT_OK


if __name__ == "__main__":
    # No options: --help prints this docstring and exits before the check runs.
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()
    sys.exit(run(os.environ))
