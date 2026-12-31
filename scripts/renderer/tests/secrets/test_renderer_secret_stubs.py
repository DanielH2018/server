"""The secret stub form in `scripts/renderer/template_filters/secret_stubs.py`, against the real tree.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_stubs.py
"""

import re

from renderer.template_filters.secret_stubs import stub_vars

ACCOUNT = "mullvad_account"
DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def test_every_stub_is_a_dns_label():
    stubs = {key: str(stub) for key, stub in stub_vars().items()}
    bad = {
        key: stub
        for key, stub in stubs.items()
        if not (DNS_LABEL.match(stub) and len(stub) <= 63)
    }
    assert not bad
    assert stubs["email"] == "stub-email"
    assert stubs[ACCOUNT] == "stub-mullvad-account"
