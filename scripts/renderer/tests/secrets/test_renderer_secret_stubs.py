"""The secret stub form in `scripts/renderer/template_filters/secret_stubs.py`, against the real tree.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_stubs.py
"""

import re

import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import SECRETS as SECRETS_DIR
from renderer.template_filters.secret_stubs import (
    homelab_secret_stub,
    homelab_stub_keys,
    homelab_unstubbed_keys,
)

SECRETS = SECRETS_DIR / "secrets.yml"
GA = "google_assistant_service_account"
DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def _file_keys() -> set[str]:
    """Every top-level key of `secrets.yml`, read by line rather than by a YAML parse."""
    return set(re.findall(r"^([A-Za-z0-9_]+):", SECRETS.read_text(), re.M))


def _stub_map() -> dict[str, str]:
    keys = homelab_stub_keys(
        as_object(yaml_fast.safe_load(SECRETS.read_text()), "secrets.yml")
    )
    return {key: homelab_secret_stub(key) for key in keys}


def test_stub_keys_are_every_secret_key_but_sops():
    file_keys = _file_keys()
    assert {"sops", GA, "email"} <= file_keys
    keys = homelab_stub_keys(
        as_object(yaml_fast.safe_load(SECRETS.read_text()), "secrets.yml")
    )
    assert keys == sorted(file_keys - {"sops"})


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
