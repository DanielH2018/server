"""No ConfigMap of a role whose host cron moved into a CronJob carries a secret's value.

A host script templated its push token into its own body, which was safe in a 0700 file. A
script staged into a ConfigMap is readable by anything that can read ConfigMaps, so each moved
job reads its secrets from its role's Secret through `secretKeyRef` instead
(ADR-0029).

The test binds every key name in `secrets/secrets.yml` to a unique sentinel value, renders
each moved role's files with those values, and fails when a ConfigMap's data
holds a sentinel. Key names are plaintext in the encrypted file, so it decrypts nothing. It
reads only ConfigMaps: a role's Secrets carry secret values by design.

Each H2 family PR that moves a role's cron adds that role to `MOVED_ROLES`: crowdsec at H2.4b
and H2.4c, and qbittorrent at H2.5d.

Run: uv run pytest tests/k8s/flux/test_no_secret_in_a_moved_jobs_configmap.py
"""

from functools import cache

from lib import yaml_fast
from renderer.renderer_lib.cluster import render_tag
from renderer.shadow_diff import stub_vars
from secrets_mgmt.rotation_tools import sops_names

# Only qbittorrent keeps a push Secret.
MOVED_ROLES = ("crowdsec", "qbittorrent")

# The second half is the positive control: that key's sentinel must reach that render.
SECRET_ROLES = {
    "qbittorrent": ("prefs-check-secret.yaml", "qbittorrent_password"),
}

_LEAKING_CONFIGMAP = """\
apiVersion: v1
kind: ConfigMap
metadata:
  name: leaky-health
data:
  health.sh: |
    PUSH_URL="https://kuma/api/push/{token}"
"""


@cache
def sentinels() -> dict[str, str]:
    """Each secrets.yml key name -> a value no template could produce by itself."""
    return {name: f"Zq{i:04d}sentinelZq" for i, name in enumerate(sops_names())}


def leaked(rendered: str, values: dict[str, str]) -> list[tuple[str, str]]:
    """`(ConfigMap name, secret key)` for each sentinel a rendered ConfigMap's data holds."""
    found = []
    docs: list[dict] = [
        d for d in yaml_fast.safe_load_all(rendered) if isinstance(d, dict)
    ]
    for doc in docs:
        if doc.get("kind") != "ConfigMap":
            continue
        data = "\n".join(str(v) for v in (doc.get("data") or {}).values())
        found += [
            (doc["metadata"]["name"], name)
            for name, value in values.items()
            if value in data
        ]
    return found


@cache
def sentinel_renders(role: str) -> dict[str, str]:
    """Each file `render_tag` writes for `role`, with every secret bound to its sentinel."""
    return render_tag(role, {**stub_vars(), **sentinels()}).files


@cache
def moved_configmap_renders() -> dict[tuple[str, str], str]:
    """`(role, file)` -> its render at the sentinel values, for each file with a ConfigMap."""
    return {
        (role, name): text
        for role in MOVED_ROLES
        for name, text in sentinel_renders(role).items()
        if "kind: ConfigMap" in text
    }


def test_the_render_reaches_the_known_configmaps() -> None:
    """The named members: crowdsec's sidecar jobs, staged at H2.4b, and qbittorrent's prefs
    check, staged at H2.5d."""
    assert ("crowdsec", "jobs-configmap.yaml") in moved_configmap_renders()
    assert ("qbittorrent", "prefs-check-configmap.yaml") in moved_configmap_renders()
    assert len(sentinels()) >= 100


def test_the_sentinels_reach_the_render() -> None:
    """The positive control: the Secret beside the ConfigMap does carry the secret's sentinel.

    Without it, a binding that never reached the templates would leave every ConfigMap clean.
    """
    for role, (name, key) in SECRET_ROLES.items():
        assert sentinels()[key] in sentinel_renders(role)[name]


def test_a_moved_roles_configmaps_carry_no_secret_value_is_clean() -> None:
    found = {
        key: leaked(text, sentinels())
        for key, text in moved_configmap_renders().items()
    }
    assert {key: hits for key, hits in found.items() if hits} == {}


def test_a_configmap_carrying_a_secret_value_is_flagged() -> None:
    values = sentinels()
    token = "healthchecks_ping_key"
    rendered = _LEAKING_CONFIGMAP.format(token=values[token])
    assert leaked(rendered, values) == [("leaky-health", token)]


def test_the_same_value_in_a_secret_is_not_flagged() -> None:
    values = sentinels()
    rendered = _LEAKING_CONFIGMAP.format(token=values["healthchecks_ping_key"]).replace(
        "kind: ConfigMap", "kind: Secret"
    )
    assert leaked(rendered, values) == []
