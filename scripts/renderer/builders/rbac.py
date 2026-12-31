"""A pod's identity: its ServiceAccount, and each Role or ClusterRole bound to it."""

from collections.abc import Sequence

from renderer.builders.role import Manifest

GROUP = "rbac.authorization.k8s.io"


def account(name: str, namespace: str, automount: bool | None = None) -> Manifest:
    """The ServiceAccount `name`. `automount` None omits the key."""
    token = {} if automount is None else {"automountServiceAccountToken": automount}
    return {
        "apiVersion": "v1",
        "kind": "ServiceAccount",
        "metadata": {"name": name, "namespace": namespace},
        **token,
    }


def grant(
    name: str,
    rules: Sequence[Manifest],
    holder: tuple[str, str],
    namespace: str | None = None,
) -> list[Manifest]:
    """The role `name` holding `rules`, and the binding of the same name to `holder`.

    Args:
        name: The name of both objects.
        rules: The role's `rules`.
        holder: The ServiceAccount's name and namespace.
        namespace: Where a Role grants. None writes a ClusterRole.
    """
    kind = "Role" if namespace else "ClusterRole"
    scope = {"namespace": namespace} if namespace else {}
    account_name, account_namespace = holder
    return [
        {
            "apiVersion": f"{GROUP}/v1",
            "kind": kind,
            "metadata": {"name": name, **scope},
            "rules": list(rules),
        },
        {
            "apiVersion": f"{GROUP}/v1",
            "kind": f"{kind}Binding",
            "metadata": {"name": name, **scope},
            "roleRef": {"apiGroup": GROUP, "kind": kind, "name": name},
            "subjects": [
                {
                    "kind": "ServiceAccount",
                    "name": account_name,
                    "namespace": account_namespace,
                }
            ],
        },
    ]
