"""The host Python pin is exact.

An unpinned `uv python install 3.14` resolves to whatever uv offers per host, so two hosts can run
the same scripts on different patch versions with nothing requesting either.
"""

import re

from lib.estate import shared_vars


def _pin() -> str:
    return shared_vars()["host_python_version"]


def test_host_python_version_is_pinned_to_an_exact_patch():
    pin = _pin()
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin), (
        f"host_python_version is {pin!r}; it must be an exact patch version. An unpinned or "
        "minor-only pin lets uv resolve differently per host, which is how daniel-box ended up "
        "on 3.14.6 and daniel-server on 3.14.5."
    )
