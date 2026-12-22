"""deploy-ui's manifests: the route onto deploy-ui.service, and the Games panel's identity."""

from renderer.builders import edge
from renderer.builders.role import Context, Manifest


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "games-rbac.yaml": games_rbac(ctx),
        "ingressroute.yaml": edge.default_ingressroutes(
            ctx, extra_middlewares=["deploy-ui-key@file"]
        ),
        "service.yaml": edge.host_service(ctx),
    }


def games_rbac(ctx: Context) -> list[Manifest]:
    """The identity the Games panel scales the game servers with, and the Role that bounds it."""
    name, namespace = ctx["deploy_ui_games_sa_name"], ctx["k8s_namespace"]
    metadata = {"name": name, "namespace": namespace}
    return [
        # The operator copies the token into daniel-box's host secrets; deploy-ui loads it
        # with LoadCredential=, never through ~/.kube/config.
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": metadata},
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": f"{name}-token",
                "namespace": namespace,
                "annotations": {"kubernetes.io/service-account.name": name},
            },
            # Non-expiring: the daemon cannot mint a replacement. Revoke by deleting this
            # Secret and the ServiceAccount.
            "type": "kubernetes.io/service-account-token",
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": metadata,
            "rules": [
                # DECIDED: deployments/scale only, on the game Deployments by name. Patch on
                # `deployments` could rewrite the pod spec, and PSA only warns here, so a
                # leaked token would be root on a node. (ADR-0033)
                {
                    "apiGroups": ["apps"],
                    "resources": ["deployments/scale"],
                    "resourceNames": [
                        deployment
                        for game in ctx["game_servers"]
                        for deployment in game["deployments"]
                    ],
                    "verbs": ["get", "patch", "update"],
                }
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": metadata,
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": name,
            },
            "subjects": [
                {"kind": "ServiceAccount", "name": name, "namespace": namespace}
            ],
        },
    ]
