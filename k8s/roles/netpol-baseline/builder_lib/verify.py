"""What `netpol-baseline-verify` reads: its exempt-set rows, its probe rows and its RBAC."""

from renderer.builders.role import Context, Manifest
from renderer.template_filters.scrape_jobs import entry_port


def exempt_sets(ctx: Context) -> list[Manifest]:
    """One row per namespace whose baseline is namespace-scoped, for the exempt-set check."""
    levers = [
        (
            "netpol_baseline_scope",
            ctx["k8s_namespace"],
            "netpol_baseline_exempt_workloads",
        ),
        (
            "netpol_baseline_obs_scope",
            ctx["k8s_observability_namespace"],
            "netpol_baseline_obs_exempt_workloads",
        ),
    ]
    return [
        {"namespace": namespace, "variable": variable, "apps": sorted(ctx[variable])}
        for scope, namespace, variable in levers
        if ctx[scope] == "namespace"
    ]


def probe_rows(ctx: Context) -> tuple[list[Manifest], list[Manifest]]:
    """The gate's EndpointSlice targets and the legs' dials, from `netpol_baseline_probe_active`.

    A row with `service_port` dials the Service port, which maps to a different pod `port`.
    """
    gate_rows, leg_rows = [], []
    for target in ctx["netpol_baseline_probe_active"]:
        plane = target["plane"]
        target_ns = ctx["netpol_baseline_probe_namespaces"][plane]
        gate_rows.append(
            {"service": target["service"], "namespace": target_ns, "plane": plane}
        )
        if "expect" not in target:
            continue
        if "service_port" in target:
            port = target["service_port"]
        elif "port" in target:
            port = target["port"]
        else:
            port = entry_port(ctx["services"], target["service"])
        if plane == "flux-system":
            hint = (
                f"Either {target['policy']} no longer fences pod port {target['port']}, "
                "or another policy in flux-system admits this namespace. This role has no "
                "lever for either."
            )
        else:
            lever = (
                "netpol_baseline_enforced"
                if plane == "homelab"
                else "netpol_baseline_obs_enforced"
            )
            hint = (
                f"Either {lever} is false, the netpol-baseline label is missing from the "
                "target's POD TEMPLATE (spec.template.metadata.labels), or "
                f"{target['policy']} admits too much."
            )
        leg_rows.append(
            {
                "url": f"http://{target['service']}.{target_ns}.svc.cluster.local:{port}/",
                "expect": target["expect"],
                "policy": target["policy"],
                "hint": hint,
            }
        )
    return gate_rows, leg_rows


def verify_rbac(ctx: Context) -> list[Manifest]:
    """The verify Job's identity, and its read grant in each namespace the gate reads.

    The gate lists EndpointSlices in every namespace the target table dials, by label
    selector and never by name, so `list` alone. A namespace whose baseline is
    namespace-scoped also grants `list` on `pods`, for the exempt-set check. A `pods` list can
    return whole pod specs, env values included, and RBAC cannot narrow it to metadata. The
    script asks the API server for metadata only
    (`k8s/roles/netpol-baseline/files/netpol_baseline_verify.py:METADATA_ONLY`); the grant
    stays wider than that, which is a stated trade.
    """
    name = "netpol-baseline-verify"
    home = ctx["k8s_namespace"]
    pod_readers = [row["namespace"] for row in exempt_sets(ctx)]
    namespaces = sorted(
        {*ctx["netpol_baseline_probe_namespaces"].values(), *pod_readers}
    )
    docs: list[Manifest] = [
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": home},
        }
    ]
    for namespace in namespaces:
        rules = [
            {
                "apiGroups": ["discovery.k8s.io"],
                "resources": ["endpointslices"],
                "verbs": ["list"],
            }
        ]
        if namespace in pod_readers:
            rules.append({"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]})
        meta = {"name": name, "namespace": namespace}
        docs += [
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": meta,
                "rules": rules,
            },
            {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": dict(meta),
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": name,
                },
                "subjects": [
                    {"kind": "ServiceAccount", "name": name, "namespace": home}
                ],
            },
        ]
    return docs
