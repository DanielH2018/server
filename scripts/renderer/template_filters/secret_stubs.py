"""The secret stub form of the shadow render (target slice R1).

The shadow render compares `homelab-render` with the Ansible manifests role for identical
inputs, and the inputs it can share without decrypting anything are stub values: every
secret key `K` renders as `stub-` plus `K` with underscores turned to hyphens. That shape is a
valid DNS label, so a stubbed host name still passes `kubectl apply --dry-run=server`. This
module is the one definition of the form, which the renderer and its render guards are
built to share, so neither restates it. `docs/deploy/homelab-render.md` is the operator's page.
"""

from collections.abc import Iterable, Mapping

STUB_PREFIX = "stub-"


def homelab_secret_stub(key: object) -> str:
    """The stub value of the secret variable `key`: `stub-<key with hyphens>`."""
    return STUB_PREFIX + str(key).replace("_", "-")


def homelab_unstubbed_keys(
    keys: Iterable[object], values: Mapping[str, object]
) -> list[str]:
    """The names in `keys` whose value is not exactly its `homelab_secret_stub`.

    A name `values` lacks counts as unstubbed. The result holds names only, never a value, so
    an assert may print it whatever the run loaded.
    """
    return [
        key for key in map(str, keys) if values.get(key) != homelab_secret_stub(key)
    ]
