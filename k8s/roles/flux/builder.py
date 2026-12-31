"""flux's manifests: the controllers, their Secrets and fence, and the objects Flux follows.

`sync.yaml` is deferred. Every kind in it is a Flux CRD that `components.yaml`
installs, so the Kustomization `flux-deferred` applies it once `flux` reads Ready, and the
root `homelab` applies `flux-deferred` in turn. The admission policy goes with it, because its
parameter is one of those objects and `flux-deferred` prunes what a render drops.

No object renders `spec.suspend`: an explicit `suspend: false` would take the field back from
an operator's hand suspend. To stop everything, suspend the OCIRepository `homelab` by hand.
"""

from lib.guard_jinja_env import ansible_bool
from renderer.builders import rbac
from renderer.builders.payload import role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.flux_components import flux_components
from renderer.template_filters.service_tier import tier_priority_class

NOTIFIER = "notification-controller"
SOURCE = "source.toolkit.fluxcd.io/v1"
NOTIFICATION = "notification.toolkit.fluxcd.io/v1"
ADMISSION = "admissionregistration.k8s.io/v1"
SOURCE_GUARD = "flux-source-guard"
# The manifest annotation in which promote.yml's `publish` writes how many commits master held at
# the bundle's commit. source-controller copies it into the OCIRepository's status.
POSITION_ANNOTATION = "io.homelab.position"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "components.yaml": components(ctx),
        "github-status-secret.yaml": [github_status_secret(ctx)],
        "networkpolicy.yaml": [prometheus_fence(ctx)],
        "notification-rbac.yaml": notification_rbac(ctx),
        "secret.yaml": [break_glass_key(ctx)],
    }


def deferred(ctx: Context) -> dict[str, list[Manifest]]:
    """The objects whose CRDs `components.yaml` installs.

    One directory apply would refuse them on a cluster that lacks the CRDs.
    """
    return {"sync.yaml": sync(ctx), "admission-policy.yaml": source_guard(ctx)}


def components(ctx: Context) -> list[Manifest]:
    """The vendored install, fitted to the fleet guards by `flux_components`.

    The pods' class comes from the `flux` entry's tier, never a literal here.
    """
    return flux_components(
        role_file(ctx, "files/gotk-components.yaml"),
        ctx["flux_pod_patch"],
        tier_priority_class(ctx["services"], "flux"),
        ctx["flux_volume_suffixes"],
        ctx["flux_controller_args"],
        ctx["flux_controller_resources"],
        own_role=frozenset({NOTIFIER}),
    )


def notification_rbac(ctx: Context) -> list[Manifest]:
    """notification-controller's rights, all inside Flux's own namespace.

    Every object Flux follows lives there, so `flux_controller_args` sets
    `--watch-all-namespaces=false` on it, and a cluster-wide list would fail without the flag. An
    Alert that selects its sources by `matchLabels` needs read on their kind added here.
    """
    namespace = ctx["flux_namespace"]
    write = ["get", "list", "watch", "create", "update", "patch", "delete"]
    kinds = ["alerts", "providers", "receivers"]

    def rule(group: str, resources: list[str], verbs: list[str]) -> Manifest:
        return {"apiGroups": [group], "resources": resources, "verbs": verbs}

    return rbac.grant(
        NOTIFIER,
        [
            rule("", ["secrets", "configmaps"], ["get", "list", "watch"]),
            rule("", ["events"], ["create", "patch"]),
            rule("coordination.k8s.io", ["leases"], write),
            rule(
                "notification.toolkit.fluxcd.io",
                [f"{k}{sub}" for k in kinds for sub in ("", "/status", "/finalizers")],
                write,
            ),
        ],
        (NOTIFIER, namespace),
        namespace=namespace,
    )


def _secret(ctx: Context, name: str, string_data: Manifest) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": ctx["flux_namespace"]},
        "type": "Opaque",
        "stringData": string_data,
    }


def github_status_secret(ctx: Context) -> Manifest:
    """The GitHub App credentials the `github-status` Provider posts with.

    The App has its own rate limit, so a drained operator quota cannot stop a status post.
    The PEM is multi-line, and Flux types a standalone all-digit value as a number, so no
    placeholder carries these: the Secret ships whole (`render_sops_manifests`). A rotation
    restarts nothing.
    """
    return _secret(
        ctx,
        "flux-github-status",
        {
            # Each ID is a string: the API server refuses bare digits as stringData.
            "githubAppID": f"{ctx['flux_github_app_id']}",
            "githubAppInstallationID": f"{ctx['flux_github_app_installation_id']}",
            "githubAppPrivateKey": ctx["flux_github_app_private_key"],
        },
    )


def break_glass_key(ctx: Context) -> Manifest:
    """The break-glass public key, which is no secret.

    Normal operation reads it nowhere: the OCIRepository verifies keyless unless
    `flux_break_glass` is on. source-controller reads every `*.pub` key of the Secret that
    `verify.secretRef` names.
    """
    return _secret(
        ctx,
        ctx["flux_break_glass_secret"],
        {"cosign.pub": ctx["flux_break_glass_public_key"].strip() + "\n"},
    )


def prometheus_fence(ctx: Context) -> Manifest:
    """Prometheus's scrape path to the controllers' metrics port, and nothing else.

    It replaces upstream's `allow-scraping`, which the vendored file leaves out because it
    admits every namespace to TCP 8080. Upstream's `allow-egress` stays: it selects every pod
    in flux-system and admits ingress only from pods there, so it is the namespace's
    default-deny. Upstream's `allow-webhooks` is left out too, because no Receiver exists. A
    change that adds one adds its fence with it.
    """
    return {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": "flux-allow-prometheus",
            "namespace": ctx["flux_namespace"],
        },
        "spec": {
            "podSelector": {},
            "policyTypes": ["Ingress"],
            "ingress": [
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {
                                    "kubernetes.io/metadata.name": ctx[
                                        "k8s_observability_namespace"
                                    ]
                                }
                            },
                            "podSelector": {"matchLabels": {"app": "prometheus"}},
                        }
                    ],
                    "ports": [{"port": 8080, "protocol": "TCP"}],
                }
            ],
        },
    }


def _keyless(ctx: Context) -> Manifest:
    """The `verify` block that holds an artifact to the promote workflow's signature."""
    return {
        "provider": "cosign",
        "matchOIDCIdentity": [
            {
                "issuer": ctx["flux_signer_issuer"],
                "subject": ctx["flux_signer_subject"],
            }
        ],
    }


def _oci_repository(ctx: Context, name: str, spec: Manifest) -> Manifest:
    return {
        "apiVersion": SOURCE,
        "kind": "OCIRepository",
        "metadata": {"name": name, "namespace": ctx["flux_namespace"]},
        "spec": {"interval": "15s", **spec},
    }


def _followed(ctx: Context, name: str, tag: str) -> Manifest:
    """The OCIRepository `name`, following `tag` of the signed artifact."""
    return _oci_repository(
        ctx,
        name,
        {
            "url": ctx["flux_artifact_url"],
            "ref": {"tag": tag},
            "verify": _keyless(ctx),
        },
    )


def source_guard(ctx: Context) -> list[Manifest]:
    """The policy that keeps Flux on the bundle it runs when a tag answers with an older one.

    A registry can serve a tag's old digest, whose signature is valid. source-controller stores a
    bundle by updating its OCIRepository's status, so a refused update leaves the stored bundle in
    use, and the next poll asks the registry again.

    A status passes when its bundle is at or past both the stored one and the one the
    OCIRepository `last-good` stores, by `POSITION_ANNOTATION`. A bundle without the annotation
    counts as 0. `last-good`'s own commit always passes, which is how a reset moves `prod` back.
    The break-glass source has another URL, so the policy does not match it.
    """
    namespace = ctx["flux_namespace"]

    def metadata(obj: str) -> str:
        return (
            f"(has({obj}.status) && has({obj}.status.artifact)"
            f" && has({obj}.status.artifact.metadata)"
            f" ? {obj}.status.artifact.metadata : {{}})"
        )

    def position(variable: str) -> str:
        found = f"variables.{variable}"
        key = f"'{POSITION_ANNOTATION}'"
        return f"({key} in {found} ? int({found}[{key}]) : 0)"

    commit = "'org.opencontainers.image.revision'"
    policy = {
        "apiVersion": ADMISSION,
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": SOURCE_GUARD},
        "spec": {
            # DECIDED: an expression that errors admits the update, so a fault in this policy
            # turns the guard off and stops no deploy.
            "failurePolicy": "Ignore",
            "paramKind": {"apiVersion": SOURCE, "kind": "OCIRepository"},
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["source.toolkit.fluxcd.io"],
                        "apiVersions": ["v1"],
                        "resources": ["ocirepositories/status"],
                        "operations": ["UPDATE"],
                    }
                ]
            },
            "matchConditions": [
                {
                    "name": "a-followed-source",
                    "expression": f"object.metadata.namespace == '{namespace}'"
                    " && object.metadata.name in ['homelab', 'last-good']"
                    f" && object.spec.url == '{ctx['flux_artifact_url']}'",
                },
                {
                    "name": "holds-a-bundle",
                    "expression": "has(object.status) && has(object.status.artifact)",
                },
            ],
            "variables": [
                {"name": "next", "expression": metadata("object")},
                {"name": "stored", "expression": metadata("oldObject")},
                {"name": "good", "expression": metadata("params")},
            ],
            "validations": [
                {
                    "expression": f"({commit} in variables.next && {commit} in variables.good"
                    f" && variables.next[{commit}] == variables.good[{commit}])"
                    f" || ({position('next')} >= {position('stored')}"
                    f" && {position('next')} >= {position('good')})",
                    "message": "the registry answered with an older bundle than the one Flux "
                    "holds, so Flux keeps its own",
                }
            ],
        },
    }
    binding = {
        "apiVersion": ADMISSION,
        "kind": "ValidatingAdmissionPolicyBinding",
        "metadata": {"name": SOURCE_GUARD},
        "spec": {
            "policyName": SOURCE_GUARD,
            "validationActions": ["Deny"],
            "paramRef": {
                "name": "last-good",
                "namespace": namespace,
                "parameterNotFoundAction": "Allow",
            },
        },
    }
    return [policy, binding]


def _notification(ctx: Context, kind: str, name: str, spec: Manifest) -> Manifest:
    return {
        "apiVersion": NOTIFICATION,
        "kind": kind,
        "metadata": {"name": name, "namespace": ctx["flux_namespace"]},
        "spec": spec,
    }


def sync(ctx: Context) -> list[Manifest]:
    """What Flux follows, and where it reports."""
    if ansible_bool(ctx["flux_break_glass"]):
        # zot over plain HTTP, read anonymously, and the operator's key in place of the
        # keyless identity.
        homelab = _oci_repository(
            ctx,
            "homelab",
            {
                "url": ctx["flux_break_glass_url"],
                "insecure": True,
                "ref": {"tag": ctx["flux_break_glass_tag"]},
                "verify": {
                    "provider": "cosign",
                    "secretRef": {"name": ctx["flux_break_glass_secret"]},
                },
            },
        )
    else:
        homelab = _followed(ctx, "homelab", ctx["flux_artifact_tag"])
    return [
        homelab,
        # `settle` moves the `last-good` tag to each verified commit. No Kustomization
        # reads it.
        _followed(ctx, "last-good", "last-good"),
        {
            "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
            "kind": "Kustomization",
            "metadata": {"name": "homelab", "namespace": ctx["flux_namespace"]},
            "spec": {
                "interval": "10m",
                "retryInterval": "1m",
                "timeout": "5m",
                "sourceRef": {"kind": "OCIRepository", "name": "homelab"},
                "path": "./flux",
                "prune": True,
                # The root applies only Kustomization objects, and each reports its own
                # health.
                "wait": False,
                # Deleting the root never cascades.
                "deletionPolicy": "Orphan",
            },
        },
        _notification(
            ctx,
            "Provider",
            "github-status",
            {
                "type": "github",
                "address": ctx["flux_github_repository_url"],
                "secretRef": {"name": "flux-github-status"},
                # Posts on the commit the artifact's origin revision names, never on a
                # trigger that commit superseded.
                "commitStatusExpr": "'flux/' + event.involvedObject.name",
            },
        ),
        _notification(
            ctx,
            "Alert",
            "commit-status",
            {
                "providerRef": {"name": "github-status"},
                # info includes error events, so a failure reaches GitHub as a `failure`
                # status too.
                "eventSeverity": "info",
                "eventSources": [{"kind": "Kustomization", "name": "*"}],
            },
        ),
        # DECIDED: no Alert posts to Discord (operator ruling, 2026-12-26). It posted every
        # error at once, most of which the next retry cleared; `FluxNotReady` pages the rest.
    ]
