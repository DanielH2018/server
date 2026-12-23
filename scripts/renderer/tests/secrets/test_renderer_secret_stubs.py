"""The secret stub form in `scripts/renderer/template_filters/secret_stubs.py`, against the real tree.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_stubs.py
"""

import re

import pytest

from lib import secret_store
from renderer.template_filters.secret_stubs import (
    homelab_secret_stub,
    homelab_unstubbed_keys,
)

GA = "google_assistant_service_account"
DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def _stub_map() -> dict[str, str]:
    return {key: homelab_secret_stub(key) for key in secret_store.names()}


def test_every_stub_is_a_dns_label():
    stubs = _stub_map()
    bad = {
        key: stub
        for key, stub in stubs.items()
        if not (DNS_LABEL.match(stub) and len(stub) <= 63)
    }
    assert not bad
    assert stubs["email"] == "stub-email"
    assert stubs[GA] == "stub-google-assistant-service-account"


def test_unstubbed_keys_of_the_full_stub_map_is_clean():
    stubs = _stub_map()
    assert homelab_unstubbed_keys(list(stubs), stubs) == []
    assert homelab_unstubbed_keys(list(stubs), list(stubs.values())) == []


def test_unstubbed_keys_names_exactly_the_changed_or_missing_key_is_flagged():
    stubs = _stub_map()
    changed = stubs | {"email": "a@example.org"}
    assert homelab_unstubbed_keys(list(stubs), changed) == ["email"]
    assert homelab_unstubbed_keys(list(stubs), list(changed.values())) == ["email"]
    missing = {key: value for key, value in stubs.items() if key != GA}
    assert homelab_unstubbed_keys(list(stubs), missing) == [GA]
    with pytest.raises(ValueError, match="keys but"):
        homelab_unstubbed_keys(["email", GA], ["stub-email"])
