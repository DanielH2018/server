"""Guard: a credential-shaped `Config` field must be `field(repr=False)`.

A field without it reaches `repr(cfg)`, which a `print(cfg)`, an f-string in a log line or a
traceback rendering locals puts in the pod log, and Alloy ships that log to Loki. The census
reads `fields(Config)`, from which the repr is generated, so a new field needs no entry here.
"""

import re
from dataclasses import dataclass, fields

from bridge.config import Config

# Substring, not anchored: `B2_PROBE_KEY_ID` is a credential and `_KEY$` would not match it.
# A loose pattern over-matches by design — `_NOT_A_CREDENTIAL` below is where a false positive
# goes, so that the fix for one is never to weaken this.
_CREDENTIAL_SHAPE = re.compile(r"TOKEN|KEY|PASSWORD|PASSWD|SECRET|WEBHOOK|CREDENTIAL")

# Fields whose name matches the shape above but which carry nothing secret — a `LABEL_KEY`, a
# `SORT_KEY`. Empty today. Add a name here WITH A REASON rather than loosening the pattern, and
# note that the test below requires every name here to still be a field of `Config`, so a
# renamed field cannot leave a stale entry silently widening the exemption.
_NOT_A_CREDENTIAL: frozenset[str] = frozenset()

# The non-vacuity anchor: a broken pattern, or a `Config` that lost a base, finds fewer than these.
_KNOWN_CREDENTIAL_FIELDS = frozenset(
    {
        "B2_PROBE_KEY_ID",
        "B2_PROBE_APPLICATION_KEY",
        "CF_ANALYTICS_TOKEN",
        "R2_S3_KEY_ID",
        "R2_S3_SECRET_KEY",
        "DISCORD_WEBHOOK_URL",
        "DISCORD_GITOPS_WEBHOOK_URL",
        "SMTP_PASSWORD",
        "N8N_API_KEY",
        "SONARR_API_KEY",
        "RADARR_API_KEY",
        "PROWLARR_API_KEY",
        "HA_TOKEN",
        "SPEEDTEST_TOKEN",
    }
)


def _credential_shaped(cls) -> set[str]:
    """Every field of `cls` whose name looks like a credential, exemptions removed."""
    return {
        f.name
        for f in fields(cls)
        if _CREDENTIAL_SHAPE.search(f.name) and f.name not in _NOT_A_CREDENTIAL
    }


def _unmarked_credential_fields(cls) -> set[str]:
    """The finding: credential-shaped fields of `cls` that the auto-`__repr__` would render."""
    shaped = _credential_shaped(cls)
    return {f.name for f in fields(cls) if f.name in shaped and f.repr}


def test_real_config_credential_fields_are_clean():
    """The accepting half, over the object that actually holds the secrets."""
    found = _credential_shaped(Config)
    assert found >= _KNOWN_CREDENTIAL_FIELDS, (
        "the credential census lost "
        f"{sorted(_KNOWN_CREDENTIAL_FIELDS - found)} — the pattern, the exemption list or the "
        "composition of Config changed, and this guard is now checking less than it was"
    )

    every_name = {f.name for f in fields(Config)}
    stale = sorted(_NOT_A_CREDENTIAL - every_name)
    assert not stale, (
        f"_NOT_A_CREDENTIAL names {stale}, which are no longer fields of Config — a renamed "
        "field left a stale exemption that would silently cover a future field of that name"
    )

    unmarked = sorted(_unmarked_credential_fields(Config))
    assert not unmarked, (
        f"{unmarked} look like credentials but are missing `field(repr=False)`. A print(cfg), "
        "an f-string in a log line or a traceback would ship their values to Loki. Mark each "
        "`field(repr=False)` at its declaration in the domain module, or — if the name only "
        "LOOKS like a credential — add it to _NOT_A_CREDENTIAL with a reason."
    )


def test_unmarked_credential_field_is_flagged():
    @dataclass(frozen=True)
    class Unmarked:
        KUMA_URL: str = "http://uptime-kuma:3001"
        NEW_SERVICE_TOKEN: str = ""
        NEW_DISCORD_WEBHOOK_URL: str = ""

    assert _unmarked_credential_fields(Unmarked) == {
        "NEW_SERVICE_TOKEN",
        "NEW_DISCORD_WEBHOOK_URL",
    }
