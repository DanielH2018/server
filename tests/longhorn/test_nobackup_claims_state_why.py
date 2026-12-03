"""A claim on the `longhorn-nobackup` StorageClass says why it is kept out of every backup.

The class is the structural opt-out of the backup plane, so a claim reaches it by one
`storage_class` value. Its `k8s_claims` entry carries `no_backup_reason`, the way a `longhorn`
claim forced out of the backup set carries its reason in `no_backup_claims`.
"""

from _role_census import role_dirs
from lib.repo_paths import K8S_ROLES
from renderer.renderer_lib.cluster import tag_context

NOBACKUP_CLASS = "longhorn-nobackup"
# Claims the census must find, so a renamed key or a moved role cannot pass on an empty set.
KNOWN_NOBACKUP_CLAIMS = frozenset({"karakeep-meili", "registry-data", "grafana-data"})


def unreasoned(claims: list[dict]) -> list[str]:
    """The names of the `longhorn-nobackup` claims in `claims` that carry no reason."""
    return [
        str(claim["name"])
        for claim in claims
        if claim.get("storage_class") == NOBACKUP_CLASS
        and not str(claim.get("no_backup_reason") or "").strip()
    ]


def _fleet_claims() -> list[dict]:
    claims = []
    for role in role_dirs(K8S_ROLES):
        if not (role / "defaults" / "main.yml").is_file():
            continue
        try:
            context = tag_context(role, role.name, {})
        except StopIteration:
            # A helper role with no containers_list entry renders no claim of its own.
            continue
        claims += context.get("k8s_claims") or []
    return claims


def test_every_nobackup_claim_states_why():
    claims = _fleet_claims()
    found = {c["name"] for c in claims if c.get("storage_class") == NOBACKUP_CLASS}
    assert KNOWN_NOBACKUP_CLAIMS <= found
    assert unreasoned(claims) == []


def test_a_nobackup_claim_with_a_reason_is_clean():
    claim = {
        "name": "index",
        "storage_class": NOBACKUP_CLASS,
        "no_backup_reason": "derived from the backed-up database",
    }
    assert unreasoned([claim, {"name": "data", "storage_class": "longhorn"}]) == []


def test_a_nobackup_claim_without_a_reason_is_flagged():
    assert unreasoned([{"name": "index", "storage_class": NOBACKUP_CLASS}]) == ["index"]
