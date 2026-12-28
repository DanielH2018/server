"""The claim `vaultwarden-data`, which `k8s_claims` renders; the app is retired."""

from renderer.builders.role import Context, Manifest


def manifests(_ctx: Context) -> dict[str, list[Manifest]]:
    return {}
