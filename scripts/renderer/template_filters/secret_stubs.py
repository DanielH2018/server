"""The stub form of a secret: what a check renders where the cluster gets the value.

A guard, a docs generator or a test that reads a role's manifests needs a value for each
secret, and may decrypt none. Each secret `K` is then `stub-` plus `K` with underscores turned
to hyphens. That shape is a valid DNS label, so a stubbed host name still passes
`kubectl apply --dry-run=server`. `docs/deploy/homelab-render.md` is the operator's page.
"""

from lib import secret_store


def homelab_secret_stub(key: object) -> str:
    """The stub value of the secret variable `key`: `stub-<key with hyphens>`."""
    return "stub-" + str(key).replace("_", "-")


# DECIDED: secret values render as stubs, so a rendered-manifest guard must key on field names
# and assert a non-empty denominator, never on credential-shaped values.
def stub_vars() -> dict[str, object]:
    """Every secret's stub, as the overrides `render_tag` takes."""
    return {key: homelab_secret_stub(key) for key in secret_store.names()}
