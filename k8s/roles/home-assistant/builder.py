"""home-assistant's manifests: its config trees, its two Secrets, its Deployment and its routes."""

from renderer.builders import edge, workload
from renderer.builders.payload import payload, role_file
from renderer.builders.role import Context, Manifest
from renderer.template_filters.service_tier import tier_priority_class

RUN = "home-assistant-run"
TMP = "home-assistant-tmp"

# Each config tree: its ConfigMap, its directory under `files/` and /config, the defaults
# list that bounds it, and the pattern the install sweeps. The root is not swept. Keep the
# ConfigMap names: an apply leaves a renamed one live.
TREES = [
    ("home-assistant-config", "", "home_assistant_root_files", None),
    (
        "home-assistant-automations",
        "automations",
        "home_assistant_automation_files",
        "*.yaml",
    ),
    ("home-assistant-scripts", "scripts", "home_assistant_script_files", "*.yaml"),
    (
        "home-assistant-custom-templates",
        "custom_templates",
        "home_assistant_template_files",
        "*.jinja",
    ),
]


def manifests(ctx: Context) -> dict[str, list[Manifest]]:
    return {
        "configmap.yaml": configmaps(ctx),
        "deployment.yaml": [deployment(ctx)],
        "google-sa-secret.yaml": [google_sa_secret(ctx)],
        "ingressroute.yaml": edge.default_ingressroutes(ctx),
        "secret.yaml": [secret(ctx)],
        "service.yaml": [edge.default_service(ctx)],
    }


def configmaps(ctx: Context) -> list[Manifest]:
    # Each file is read as it is and never rendered, so HA's own `{{ }}` templates ship
    # verbatim.
    return [
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": ctx["k8s_namespace"]},
            "data": {
                file: role_file(ctx, "/".join(filter(None, ["files", subdir, file])))
                + "\n"
                for file in ctx[files_key]
            },
        }
        for name, subdir, files_key, _ in TREES
    ]


def secret(ctx: Context) -> Manifest:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "home-assistant-secrets",
            "namespace": ctx["k8s_namespace"],
        },
        "type": "Opaque",
        "stringData": {"secrets.yaml": payload(ctx, "config/secrets.yaml.j2")},
    }


def google_sa_secret(ctx: Context) -> Manifest:
    # Flux strips newlines from a substituted value, so no `${...}` placeholder can carry
    # this JSON, and the Secret ships whole (`render_sops_manifests`). The field's name ends in
    # no `.json`, because Flux would then decrypt the value as a JSON document.
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "home-assistant-google-sa",
            "namespace": ctx["k8s_namespace"],
        },
        "type": "Opaque",
        "stringData": {
            "google_service_account": ctx["google_assistant_service_account"]
        },
    }


def _install_script() -> str:
    """The config-install command: copy each tree from /cm and both Secrets from /sec.

    `install` only overwrites, so each swept directory is cleared of its pattern first. A
    removed root file needs a manual delete on the claim.
    """
    lines = [
        "install -m 644 /cm/root/* /config/",
        "install -m 600 /sec/secrets.yaml /config/secrets.yaml",
        "install -m 600 /sec/google_service_account /config/google_service_account.json",
        "rm -f /config/automations.yaml /config/scripts.yaml",
    ]
    for _, subdir, _, pattern in TREES:
        if pattern:
            lines += [
                f"mkdir -p /config/{subdir}",
                f"find /config/{subdir} -maxdepth 1 -name '{pattern}' -delete",
                f"install -m 644 /cm/{subdir}/{pattern} /config/{subdir}/",
            ]
    return "\n".join(lines) + "\n"


def deployment(ctx: Context) -> Manifest:
    port = ctx["container_item"]["port"]
    config_install = {
        "name": "config-install",
        "image": ctx["k8s_alpine_image"],
        "imagePullPolicy": "IfNotPresent",
        "command": ["sh", "-ec", _install_script()],
        # Run as PUID, not root: every capability is dropped, so root without
        # DAC_OVERRIDE cannot overwrite uid-1000 files. PUID is also the uid the image
        # bakes into abc, which owns /config once the init re-owns it.
        "securityContext": workload.hardened_security_context(
            non_root=True, run_as_user=ctx["puid"], run_as_group=ctx["pgid"]
        ),
        "volumeMounts": [
            *(
                {
                    "name": f"{name}-files",
                    "mountPath": f"/cm/{subdir or 'root'}",
                    "readOnly": True,
                }
                for name, subdir, _, _ in TREES
            ),
            {
                "name": "home-assistant-config-secrets",
                "mountPath": "/sec",
                "readOnly": True,
            },
            {"name": "home-assistant-config", "mountPath": "/config"},
        ],
        "resources": workload.container_resources(
            cpu_limit="250m", mem_limit="128Mi", cpu_request="10m", mem_request="16Mi"
        ),
    }
    # DECIDED: exec-curl to 127.0.0.1, not httpGet — HA's ip_ban middleware runs on EVERY
    # request, and it keys on the peer address. A kubelet httpGet arrives from the node's
    # pod-network gateway (10.42.0.1), so once anything gets that IP banned HA answers 403
    # and kubelet kills the container it just banned — a self-inflicted crash loop. From
    # inside the container the peer is 127.0.0.1, which no ban can reach. Readiness moves
    # too: fixing liveness alone just relocates the outage to a yanked Service endpoint.
    # curl over tcpSocket: tcpSocket also escapes the ban but stops proving HTTP works, so a
    # wedged HA still holding the listener would pass. curl is present in this image.
    # timeoutSeconds: exec probes default to 1s; curl -m 4 keeps curl's deadline inside it.
    probe = {
        "command": ["sh", "-c", f"curl -fsm 4 http://127.0.0.1:{port}/ >/dev/null"]
    }
    container = {
        "name": "home-assistant",
        "image": workload.built_image(ctx, "home-assistant"),
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"containerPort": port}],
        # The s6 privilege-drop set, and no NET_BIND_SERVICE because HA binds 8123. s6 goes
        # root -> PUID and never up, so no escalation is needed. KILL lets root's s6 signal HA,
        # which runs as PUID.
        #
        # Read-only root: the image does the init's Python-tree rename and abc's ids at build
        # time, and the init skips every other write outside /config, /run and /tmp.
        "securityContext": workload.hardened_security_context(
            add=["CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "KILL"],
        ),
        "env": [
            # Still read: init-config-homeassistant re-owns /config to abc on every start.
            *workload.lsio_env(ctx),
            {"name": "S6_READ_ONLY_ROOT", "value": "1"},
        ],
        "volumeMounts": [
            {"name": "home-assistant-config", "mountPath": "/config"},
            # HA re-derives .cache, and on block-level backups its churn is what costs.
            {"name": "home-assistant-cache", "mountPath": "/config/.cache"},
            {"name": RUN, "mountPath": "/run"},
            {"name": TMP, "mountPath": "/tmp"},
        ],
        # HA is a slow first-booter: the LSIO permissions pass, then core start, before
        # :8123 binds.
        "readinessProbe": {
            "exec": probe,
            "initialDelaySeconds": 30,
            "periodSeconds": 10,
            "timeoutSeconds": 5,
            "failureThreshold": 12,
        },
        "livenessProbe": {
            "exec": probe,
            "initialDelaySeconds": 180,
            "periodSeconds": 30,
            "timeoutSeconds": 5,
        },
        "resources": workload.container_resources(
            cpu_limit=ctx["home_assistant_k8s_cpu_limit"],
            mem_limit=ctx["home_assistant_k8s_mem_limit"],
            cpu_request=ctx["home_assistant_k8s_cpu_request"],
            mem_request=ctx["home_assistant_k8s_mem_request"],
        ),
    }
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "home-assistant", "namespace": ctx["k8s_namespace"]},
        "spec": {
            # Recreate is load-bearing: the claim is RWO, and two HAs on one MQTT broker
            # and recorder must never coexist.
            **workload.spec_shell("Recreate"),
            "replicas": 1,
            "selector": {"matchLabels": {"app": "home-assistant"}},
            "template": {
                "metadata": {
                    "labels": {"app": "home-assistant", "netpol-baseline": "enforced"}
                },
                "spec": {
                    # DECIDED: every Deployment of a home-critical entry is pinned to k8s_primary_node (#3452).
                    # Traefik, pihole and mosquitto must run on the node that announces their MetalLB VIPs, so
                    # the house already stops working when that node goes down. HA, authelia and its redis,
                    # the crowdsec engine and zigbee2mqtt, left free to land on daniel-server, would make it
                    # a second node whose loss breaks SSO and home automation. Pinning them costs no
                    # availability the VIP pins had not already spent, and the pin moves with
                    # k8s_primary_node. The `home-critical-workloads-pinned-to-the-vip-node`
                    # row in tests/k8s/rendered_properties/_edge_property_rows.py derives the set from `tier`.
                    "nodeSelector": {"kubernetes.io/hostname": ctx["k8s_primary_node"]},
                    **workload.pod_shell(
                        tier_priority_class(ctx["services"], "home-assistant")
                    ),
                    "initContainers": [config_install],
                    "containers": [container],
                    "volumes": [
                        *(
                            {"name": f"{name}-files", "configMap": {"name": name}}
                            for name, _, _, _ in TREES
                        ),
                        # Both Secrets at /sec. The Google service account has a Secret
                        # of its own because no Flux placeholder can carry it.
                        {
                            "name": "home-assistant-config-secrets",
                            "projected": {
                                "sources": [
                                    {"secret": {"name": "home-assistant-secrets"}},
                                    {"secret": {"name": "home-assistant-google-sa"}},
                                ]
                            },
                        },
                        {
                            "name": "home-assistant-config",
                            "persistentVolumeClaim": {
                                "claimName": ctx["home_assistant_k8s_claim"]
                            },
                        },
                        {"name": "home-assistant-cache", "emptyDir": {}},
                        # Memory because s6 expects a tmpfs at /run; it counts against the
                        # memory limit. kubelet makes it root-owned, which keeps the LSIO init
                        # out of its non-root mode.
                        {
                            "name": RUN,
                            "emptyDir": {"medium": "Memory", "sizeLimit": "64Mi"},
                        },
                        {"name": TMP, "emptyDir": {}},
                    ],
                },
            },
        },
    }
