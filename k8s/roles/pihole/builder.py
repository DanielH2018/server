"""pihole's manifests: two Pi-hole instances with an unbound sidecar, their config and their Services."""

import json

from lib.guard_jinja_env import ansible_bool
from renderer.builders import edge, workload
from renderer.builders.payload import (
    opaque_secret,
    public_payload,
    role_file,
    role_scripts,
)
from renderer.builders.role import Context, Manifest
from renderer.renderer_lib.digest_job import (
    NOBODY,
    SERVICE_ACCOUNT_CA,
    named_job,
    roll_digest8,
    script_configmap,
    script_container,
    verify_sa,
)
from renderer.template_filters.service_tier import tier_priority_class

NAME = "pihole"


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": [configmap(ctx)],
        "deployment.yaml": [deployment(ctx, NAME, ctx["pihole_k8s_claim"])],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "secret.yaml": [
            opaque_secret(
                ctx,
                "pihole-env",
                {"FTLCONF_webserver_api_password": f"{ctx['pihole_password']}"},
            )
        ],
        "service.yaml": services(ctx),
    }


def deferred(ctx: Context) -> dict[str, list[Manifest]]:
    """Instance 2's Deployment, which applies after instance 1 is serving again.

    In one apply, an image-pin bump would change both pod templates, and the controller would
    Recreate-cycle both instances in the same second.
    """
    return {
        "deployment-2.yaml": [deployment(ctx, "pihole-2", ctx["pihole_k8s_claim_2"])]
    }


def configmap(ctx: Context) -> Manifest:
    """The dnsmasq and unbound config, and the root hints and anchor unbound-seed copies.

    The LAN wildcard answers the cluster ingress VIP, because k8s services route natively.
    The shared dnsmasq template defaults its wildcard to the rendering host's `server_ip`,
    which would be daniel-box here.
    """
    config = {
        **ctx,
        "pihole_wildcard_ip": ctx["k3s_metallb_ingress_vip"],
        "pihole_unbound_port": ctx["pihole_k8s_unbound_port"],
    }
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "pihole-dns-config", "namespace": ctx["k8s_namespace"]},
        "data": {
            "02-wildcard.conf": public_payload(config, "config/pihole-dnsmasq.conf.j2"),
            "my_settings.conf": public_payload(config, "config/pihole-unbound.conf.j2"),
            # internic's named.root and the DS records of IANA's root-anchors.xml: refresh
            # them when either source changes.
            "unbound-root-hints": role_file(ctx, "files/unbound/named.root") + "\n",
            "unbound-trust-anchor": role_file(ctx, "files/unbound/root-trust-anchor.ds")
            + "\n",
        },
    }


def services(ctx: Context) -> list[Manifest]:
    port = ctx["container_item"]["port"]
    namespace = ctx["k8s_namespace"]
    return [
        # Instance 1 only: admin sessions live in one FTL's memory, so round-robin 401s.
        # DNS stays balanced across both because queries are stateless; do not "fix" this
        # split.
        _web_service(namespace, NAME, "pihole", port),
        # Instance 2's web port, for pihole-exporter only: scraping one instance reports
        # half the queries. No IngressRoute: a second admin route would reintroduce the
        # random 401s.
        _web_service(namespace, "pihole-2-web", "pihole-2", port),
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": "pihole-dns",
                "namespace": namespace,
                # The LAN DNS seam: one pinned VIP the router's DHCP DNS option points at.
                "annotations": {"metallb.io/loadBalancerIPs": ctx["pihole_k8s_lan_ip"]},
            },
            "spec": {
                "type": "LoadBalancer",
                # Pinned because CoreDNS forwards here by address; see coredns_upstreams.
                "clusterIP": ctx["pihole_k8s_dns_cluster_ip"],
                # Preserves real client addresses in Pi-hole's per-client query log. Safe on
                # a single node.
                "externalTrafficPolicy": "Local",
                "selector": {"app": NAME},
                "ports": [
                    {
                        "name": "dns-udp",
                        "port": 53,
                        "targetPort": 53,
                        "protocol": "UDP",
                    },
                    {
                        "name": "dns-tcp",
                        "port": 53,
                        "targetPort": 53,
                        "protocol": "TCP",
                    },
                ],
            },
        },
    ]


def _web_service(namespace: str, name: str, instance: str, port: int) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {
            "selector": {"app": NAME, "instance": instance},
            "ports": [{"name": "web", "port": port, "targetPort": port}],
        },
    }


def unbound_seed(ctx: Context) -> Manifest:
    """The init container that seeds unbound's run directory.

    unbound rewrites its trust anchor beside the root hints there, and its scratch image has
    no cp to seed that emptyDir itself.
    """
    return {
        "name": "unbound-seed",
        "image": ctx["pihole_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["cp", "/seed/root.hints", "/seed/root.key", "/var/unbound/"],
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=1000, run_as_group=1000
        ),
        "volumeMounts": [
            {"name": "unbound-seed", "mountPath": "/seed", "readOnly": True},
            {"name": "unbound-run", "mountPath": "/var/unbound"},
        ],
        "resources": workload.container_resources(
            cpu_limit="100m", mem_limit="32Mi", cpu_request="10m", mem_request="8Mi"
        ),
    }


def pihole(ctx: Context) -> Manifest:
    """The Pi-hole container.

    No `depends_on`: FTL retries its upstream. Readiness means only that FTL answers
    `pi.hole`, its own name, so it does not depend on the internet.
    """
    return {
        "name": NAME,
        "image": ctx["pihole_k8s_image"],
        "imagePullPolicy": "IfNotPresent",
        "ports": [
            {"containerPort": 53, "protocol": "UDP"},
            {"containerPort": 53, "protocol": "TCP"},
            {"containerPort": ctx["container_item"]["port"], "protocol": "TCP"},
        ],
        "env": [
            {"name": "TZ", "value": ctx["tz"]},
            {
                "name": "FTLCONF_dns_upstreams",
                "value": f"127.0.0.1#{ctx['pihole_k8s_unbound_port']}",
            },
            {"name": "FTLCONF_dns_listeningMode", "value": "all"},
            {"name": "FTLCONF_misc_etc_dnsmasq_d", "value": "true"},
        ],
        # envFrom keeps the password out of the pod spec, which the read-only kubeconfig can
        # read.
        "envFrom": [{"secretRef": {"name": "pihole-env"}}],
        # Root by image design: start.sh sets file caps (SETFCAP) and chowns /etc/pihole
        # before dropping. No NET_RAW: that was for DHCP raw sockets and this pod is
        # DNS-only.
        "securityContext": workload.hardened_security_context(
            writable_root=(
                "start.sh exits when setcap cannot write /usr/bin/pihole-FTL, and the operator"
                " ruled on 2026-12-17 that FTL does not run as root to avoid it"
            ),
            add=[
                "CHOWN",
                "DAC_OVERRIDE",
                "NET_ADMIN",
                "NET_BIND_SERVICE",
                "SETFCAP",
                "SETUID",
                "SETGID",
                "SYS_NICE",
            ],
        ),
        "volumeMounts": [
            {"name": "etc-pihole", "mountPath": "/etc/pihole"},
            # Only this one key: the ConfigMap also holds unbound's config, and dnsmasq parses
            # EVERY file in its conf-dir. Mounting my_settings.conf here would kill FTL at
            # startup.
            {
                "name": "dns-config",
                "mountPath": "/etc/dnsmasq.d/02-wildcard.conf",
                "subPath": "02-wildcard.conf",
                "readOnly": True,
            },
        ],
        # pi.hole is answered by FTL itself, so readiness does not depend on internet
        # reachability.
        "readinessProbe": {
            "exec": {
                "command": [
                    "dig",
                    "+short",
                    "+tries=1",
                    "+time=2",
                    "@127.0.0.1",
                    "pi.hole",
                ]
            },
            "periodSeconds": 10,
        },
        "livenessProbe": {"tcpSocket": {"port": 53}, "periodSeconds": 30},
        # First boot builds gravity from scratch (~200k domains), so allow a generous window.
        "startupProbe": {
            "tcpSocket": {"port": 53},
            "periodSeconds": 10,
            "failureThreshold": 60,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["pihole_k8s_cpu_limit"],
            mem_limit=ctx["pihole_k8s_mem_limit"],
            cpu_request=ctx["pihole_k8s_cpu_request"],
            mem_request=ctx["pihole_k8s_mem_request"],
        ),
    }


def unbound(ctx: Context) -> Manifest:
    """The unbound sidecar.

    It starts as root to read its config, then drops to unbound: SETUID and SETGID only, and
    its port is above 1024.

    `drill-hc` passes its arguments to drill, and fails only when no reply comes. The probes
    query `localhost`, which unbound answers from a built-in local zone. A public name would
    need the internet: in a WAN outage a cold unbound sends no reply for one, so both pods
    would leave `pihole-dns` and local names would stop resolving too. The probes do not
    check recursion, and an unbound that answers SERVFAIL to everything is Ready.
    """
    probe = {
        "command": [
            "drill-hc",
            "-p",
            str(ctx["pihole_k8s_unbound_port"]),
            "@127.0.0.1",
            "localhost",
        ]
    }
    return {
        "name": "unbound",
        "image": ctx["pihole_k8s_unbound_image"],
        "imagePullPolicy": "IfNotPresent",
        "securityContext": workload.hardened_security_context(add=["SETUID", "SETGID"]),
        "volumeMounts": [
            {"name": "unbound-run", "mountPath": "/var/unbound"},
            {
                "name": "dns-config",
                "mountPath": "/etc/unbound/custom.conf.d/my_settings.conf",
                "subPath": "my_settings.conf",
                "readOnly": True,
            },
        ],
        "readinessProbe": {"exec": probe, "periodSeconds": 10, "timeoutSeconds": 5},
        "livenessProbe": {
            "exec": probe,
            "periodSeconds": 60,
            "timeoutSeconds": 30,
            "failureThreshold": 3,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["pihole_k8s_unbound_cpu_limit"],
            mem_limit=ctx["pihole_k8s_unbound_mem_limit"],
            cpu_request=ctx["pihole_k8s_unbound_cpu_request"],
            mem_request=ctx["pihole_k8s_unbound_mem_request"],
        ),
    }


def deployment(ctx: Context, name: str, claim: str) -> Manifest:
    """The Deployment of the Pi-hole instance `name`, which keeps its state on `claim`.

    One body renders both instances, so the second cannot drift from the first.
    """
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
        "spec": {
            # ReadWriteOnce PVC on single-replica Longhorn: a rolling update would deadlock
            # on the volume.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": NAME}},
            "template": {
                "metadata": {
                    "labels": {
                        "app": NAME,
                        "netpol-baseline": "enforced",
                        # Pod-only: not in the immutable selector. `kubectl exec
                        # deploy/<name>` picks any pod.
                        "instance": name,
                    }
                },
                "spec": {
                    # Pinned to the VIP-announcing node while the MetalLB L2Advertisement is
                    # pinned to daniel-box: with externalTrafficPolicy Local, a VIP-backed
                    # pod on the other node makes the announcer DROP all forwarded LAN
                    # traffic (the post-boot DNS blackout).
                    # DECIDED: permanent posture (operator 2026-08-14) — with ETP Local
                    # load-bearing for client IPs, announcement and placement stay on one
                    # node as a unit; this pin only ever moves together with the
                    # L2Advertisement nodeSelector.
                    # BOTH instances pin here, deliberately. Every VIP is announced from a
                    # single node (k8s/roles/metallb/builder.py, marked PERMANENT), and
                    # externalTrafficPolicy: Local means a pod on the other node would
                    # receive nothing. Redundancy here is against a rollout, not against
                    # node loss.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    # Edge/auth/DNS eviction ordering; see k8s/roles/cluster-base/builder.py.
                    **workload.pod_shell(tier_priority_class(ctx["services"], NAME)),
                    "initContainers": [unbound_seed(ctx)],
                    "containers": [pihole(ctx), unbound(ctx)],
                    "volumes": [
                        {
                            "name": "etc-pihole",
                            "persistentVolumeClaim": {"claimName": claim},
                        },
                        {
                            "name": "dns-config",
                            "configMap": {"name": "pihole-dns-config"},
                        },
                        {
                            "name": "unbound-seed",
                            "configMap": {
                                "name": "pihole-dns-config",
                                "items": [
                                    {"key": "unbound-root-hints", "path": "root.hints"},
                                    {"key": "unbound-trust-anchor", "path": "root.key"},
                                ],
                            },
                        },
                        {"name": "unbound-run", "emptyDir": {}},
                    ],
                },
            },
        },
    }


def verify(ctx: Context) -> dict[str, list[Manifest]]:
    """`pihole-verify`: the gravity reconcile, a post-apply mutation Job.

    `pihole-verify` depends on `pihole-deferred` with `wait: true`, so the Job starts once both
    instances are Ready. It runs `files/pihole_gravity.py` against each FTL's REST API through
    the `pihole` and `pihole-2-web` Services, each of which selects one instance, so it needs
    neither `pods/exec` nor a Role.

    DECIDED: the spec carries `roll_digest8` of the inputs that roll either instance: both
    Deployments, the `pihole-dns-config` ConfigMap and the `pihole-env` Secret. So the
    reconcile runs on every revision that rolls a Pi-hole, and the declaration itself renames
    the ConfigMap and with it the Job. A run that finds everything declared writes nothing and
    rebuilds nothing. The accepted gap: a lost `pihole-etc` volume with no roll gets no
    reconcile until the next revision, because nothing in the render moves.

    DECIDED: the pod carries `app: pihole-gravity`, which netpol-baseline's `pihole` fence
    admits on port 80. The caller census is two dials, to pihole:80 and pihole-2-web:80, both
    through that one fence.
    """
    namespace = ctx["k8s_namespace"]
    port = ctx["container_item"]["port"]
    docs = ctx["manifests_documents"]
    script = "pihole_gravity.py"
    declared = {
        "adlists": ctx["pihole_k8s_adlists"],
        "regex_deny": ctx["pihole_k8s_regex_deny"],
    }
    configmap = script_configmap(
        namespace,
        "pihole-gravity",
        {
            **role_scripts(ctx, f"files/{script}"),
            "declared.json": json.dumps(declared, sort_keys=True),
        },
    )
    targets = [
        f"pihole=http://pihole.{namespace}.svc.cluster.local:{port}",
        f"pihole-2=http://pihole-2-web.{namespace}.svc.cluster.local:{port}",
    ]
    env = [
        {"name": "PIHOLE_TARGETS", "value": " ".join(targets)},
        # secretKeyRef keeps the value out of the spec and its digest.
        workload.secret_env(
            "PIHOLE_PASSWORD", "pihole-env", "FTLCONF_webserver_api_password"
        ),
        {"name": "DECLARED_PATH", "value": "/job/declared.json"},
        {
            "name": "PIHOLE_ROLL_DIGEST8",
            "value": roll_digest8(
                ctx,
                docs["deployment.yaml"]
                + docs["deployment-2.yaml"]
                + docs["configmap.yaml"],
                docs["secret.yaml"],
            ),
        },
    ]
    spec = {
        # No retry: a retry logs in again, and a mutation that failed partway is safer read by
        # a person.
        "backoffLimit": 0,
        # Two logins, two reads and two 1-2 minute gravity rebuilds; the verify timeout is
        # this plus 60s.
        "activeDeadlineSeconds": 600,
        "template": {
            "metadata": {"labels": {"app": "pihole-gravity"}},
            "spec": {
                "serviceAccountName": "pihole-verify",
                # The Job reads FTL's API, not the Kubernetes API, so its pod holds no token.
                "automountServiceAccountToken": False,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": NOBODY,
                "containers": [script_container(ctx, "gravity", "/job", script, env)],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": configmap["metadata"]["name"]},
                    }
                ],
            },
        },
    }
    annotations = {
        "homelab/job-kind": "mutation",
        "homelab/rerun-safe": "k8s/roles/pihole/tests/test_pihole_gravity.py"
        "::test_a_second_run_writes_nothing_and_rebuilds_nothing",
    }
    return {
        "gravity.yaml": [
            configmap,
            named_job(namespace, "pihole-gravity", spec, annotations),
        ],
        # No Role: the Job reads FTL's API and execs into no pod.
        "rbac.yaml": [verify_sa(ctx, "pihole-verify")],
    }


def precheck(ctx: Context) -> dict[str, list[Manifest]]:
    """`pihole-precheck`: the sibling guard, which `pihole` depends on.

    While the guard fails, Flux holds `pihole`, and instance 1 keeps serving at its old
    revision. `files/pihole_sibling_guard.py` reads the EndpointSlices of `pihole` and
    `pihole-2-web`. It passes at once when `pihole` has none, a first apply, so it cannot
    deadlock on an instance 2 that only `pihole-deferred` creates. Otherwise it waits up to
    300s for one ready, non-terminating pihole-2 endpoint, then fails.

    DECIDED: a failed guard holds `pihole`, and with it `pihole-deferred`, which depends on
    `pihole`. The cost is a down pihole-2 that a later revision rolling instance 1 would fix:
    that revision cannot reach pihole-2 while the guard fails, and deleting the failed Job does
    not help, because Flux recreates it under the same name.

    DECIDED: the break-glass is a role default, `pihole_k8s_sibling_guard`. Set to `false` in
    a PR, it renders no ConfigMap and no Job, and Flux prunes the failed Job. The RBAC still
    renders, so the restore revision changes nothing but the Job. A default rather than an
    `-e`, because Flux takes no `-e`; the two PRs that bracket the bypass record when the guard
    was off.

    DECIDED: the spec carries `roll_digest8` of instance 1's roll inputs alone: its
    Deployment, the shared ConfigMap and the `pihole-env` Secret. So the guard runs on every
    revision that rolls instance 1, and a guard that kept its name would satisfy `dependsOn`
    with the previous revision's pass. A revision that changes only instance 2's Deployment
    keeps the name, so a fix to a down pihole-2 is not held by the pihole-2 it fixes.

    It dials only the API server, which no egress fence guards on this cluster, so it needs no
    fence peer.
    """
    name = "pihole-sibling-guard"
    namespace = ctx["k8s_namespace"]
    docs = ctx["manifests_documents"]
    meta = {"name": name, "namespace": namespace}
    rbac = [
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": dict(meta)},
        # The guard lists EndpointSlices by label, and RBAC cannot narrow a `list` by label,
        # so the Role covers every EndpointSlice in pihole's namespace, read-only.
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": dict(meta),
            "rules": [
                {
                    "apiGroups": ["discovery.k8s.io"],
                    "resources": ["endpointslices"],
                    "verbs": ["get", "list"],
                }
            ],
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
                {"kind": "ServiceAccount", "name": name, "namespace": namespace}
            ],
        },
    ]
    if not ansible_bool(ctx["pihole_k8s_sibling_guard"]):
        return {"rbac.yaml": rbac}
    script = "pihole_sibling_guard.py"
    configmap = script_configmap(
        namespace,
        name,
        role_scripts(ctx, f"files/{script}"),
    )
    env = [
        {"name": "GUARD_NAMESPACE", "value": namespace},
        # Each web Service selects one instance; `pihole-dns` selects both.
        {"name": "GUARD_INSTANCE_SERVICE", "value": "pihole"},
        {"name": "GUARD_SIBLING_SERVICE", "value": "pihole-2-web"},
        {"name": "GUARD_WAIT_SECONDS", "value": "300"},
        {
            "name": "PIHOLE_INSTANCE_1_ROLL_DIGEST8",
            "value": roll_digest8(
                ctx,
                docs["deployment.yaml"] + docs["configmap.yaml"],
                docs["secret.yaml"],
            ),
        },
        {"name": "SSL_CERT_FILE", "value": SERVICE_ACCOUNT_CA},
    ]
    spec = {
        # No retry. A check that fails must not pass on its second try.
        "backoffLimit": 0,
        # The 300s wait, plus two API reads of 10s each and the helper's 60s of connect
        # retries.
        "activeDeadlineSeconds": 420,
        "template": {
            "metadata": {"labels": {"app": name}},
            "spec": {
                "serviceAccountName": name,
                "restartPolicy": "Never",
                "enableServiceLinks": False,
                "securityContext": NOBODY,
                "containers": [script_container(ctx, "guard", "/guard", script, env)],
                "volumes": [
                    {
                        "name": "script",
                        "configMap": {"name": configmap["metadata"]["name"]},
                    }
                ],
            },
        },
    }
    # A read-only check that runs before `pihole` applies, the kind `pihole-precheck` admits.
    job = named_job(namespace, name, spec, {"homelab/job-kind": "precheck"})
    return {"guard.yaml": [configmap, job], "rbac.yaml": rbac}
