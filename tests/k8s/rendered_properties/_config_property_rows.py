"""Rendered-manifest property rows whose subject is config a ConfigMap, an arg or a hostPath carries.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

import re

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import pod_spec
from _property_table import Property
from _volume_property_rows import _slskd_deployment


def _dnet_offence(role: str, doc: dict) -> str | None:
    [slskd] = [c for c in pod_spec(doc)["containers"] if c["name"] == "slskd"]
    env = {e["name"]: e.get("value") for e in slskd["env"]}
    disabled = env.get("SLSKD_SLSK_NO_DNET") == "true"
    shares = "SLSKD_SHARED_DIR" in env
    if disabled != shares:
        return None
    if shares:
        return "shares a directory, but no search reaches it with the network disabled"
    return "shares nothing, so it relays searches it can never answer"


def _slskd_env_pod(**env: str) -> dict:
    """An slskd Deployment whose slskd container carries `env`."""
    entries = [{"name": name, "value": value} for name, value in env.items()]
    container = {"name": "slskd", "env": entries}
    return {"spec": {"template": {"spec": {"containers": [container]}}}}


def _wg_easy_env(role: str, tpl: str, doc: dict):
    if doc.get("kind") == "Deployment" and doc["metadata"]["name"] == "wg-easy":
        env = pod_spec(doc)["containers"][0]["env"]
        yield "wg-easy", {e["name"]: e.get("value") for e in env}


def _version_check_offence(role: str, env: dict) -> str | None:
    if env.get("DISABLE_VERSION_CHECK") == "true":
        return None
    return (
        "DISABLE_VERSION_CHECK is not 'true', so the admin UI asks GitHub for a release"
    )


def _alloy_config(role: str, tpl: str, doc: dict):
    if role == "loki-homelab" and doc.get("kind") == "ConfigMap":
        data = doc.get("data", {})
        if "config.alloy" in data:
            yield "config.alloy", data


ALLOY_REQUIRED_FRAGMENTS = (
    # The containerd envelope strip. Without it a start-anchored parser captures the envelope.
    "stage.cri {}",
    # Node scoping: Alloy has no __host__ filter, so this is what stops every node tailing every
    # pod's path.
    'field = "spec.nodeName=" + sys.env("HOSTNAME")',
    # The pod-stream label set.
    'target_label  = "container"',
    'target_label  = "pod"',
    'target_label  = "namespace"',
    'target_label = "machine"',
    'replacement   = "/var/log/pods/*$1/*.log"',
    'url = "http://loki-homelab:3100/loki/api/v1/push"',
)

ALLOY_REQUIRED_JOBS = ("k8s", "syslog", "authlog", "k8s-audit")


def _alloy_labels_offence(role: str, data: dict) -> str | None:
    config = data["config.alloy"]
    problems = [f"missing {f!r}" for f in ALLOY_REQUIRED_FRAGMENTS if f not in config]
    problems += [
        f"no job {job!r}"
        for job in ALLOY_REQUIRED_JOBS
        if not re.search(rf'"job"\s*=\s*"{job}"|replacement\s*=\s*"{job}"', config)
    ]
    if 'target_label = "app"' in config or '"app" =' in config:
        problems.append("an `app` label reaches Loki")
    return "; ".join(problems) or None


_ALLOY_CLEAN = "\n".join(
    ALLOY_REQUIRED_FRAGMENTS + tuple(f'"job" = "{job}"' for job in ALLOY_REQUIRED_JOBS)
)

_MOUNT_EXCLUDE_ARG = "--collector.filesystem.mount-points-exclude="

_MOUNTS_TO_EXCLUDE = (
    "/proc",
    "/sys",
    "/dev",
    "/host",
    "/etc",
    "/run/k3s/containerd",
    "/var/lib/kubelet/pods",
    "/var/lib/kubelet/pods/abc-123/volumes/kubernetes.io~empty-dir/cache",
)

# The point of the narrowed exclusion: CSI global mounts must be SCRAPED.
_MOUNTS_TO_SCRAPE = (
    "/var/lib/kubelet/plugins/kubernetes.io/csi/driver.longhorn.io/abc/globalmount",
    "/var/lib/kubelet/plugins_registry",
)


def _node_exporter_mount_exclusion(role: str, tpl: str, doc: dict):
    if role != "node-exporter" or doc.get("kind") != "DaemonSet":
        return
    for container in pod_spec(doc).get("containers", []):
        for arg in container.get("args", []):
            if arg.startswith(_MOUNT_EXCLUDE_ARG):
                yield container["name"], {"pattern": arg[len(_MOUNT_EXCLUDE_ARG) :]}


def _mount_exclusion_offence(role: str, subject: dict) -> str | None:
    pattern = re.compile(subject["pattern"])
    if kept := [p for p in _MOUNTS_TO_EXCLUDE if not pattern.match(p)]:
        return f"{pattern.pattern!r} no longer excludes {kept}"
    if hidden := [p for p in _MOUNTS_TO_SCRAPE if pattern.match(p)]:
        return (
            f"{pattern.pattern!r} excludes {hidden}: the #1243 regression, where an absent "
            "node_filesystem_readonly series reads as healthy rather than blind"
        )
    return None


def _authelia_webauthn(role: str, tpl: str, doc: dict):
    if role != "authelia" or doc.get("kind") != "Secret":
        return
    if doc.get("metadata", {}).get("name") != "authelia-config":
        return
    raw = doc.get("stringData", {}).get("configuration.yml")
    config: dict = as_object(yaml_fast.safe_load(raw or "") or {}, "configuration.yml")
    webauthn = config.get("webauthn")
    if webauthn:
        yield "webauthn", webauthn


# Deliberately narrower than the surface Authelia accepts.
WRITTEN_WEBAUTHN_KEYS = frozenset(
    {
        "disable",
        "enable_passkey_login",
        "display_name",
        "attestation_conveyance_preference",
        "timeout",
        "selection_criteria",
    }
)
WRITTEN_SELECTION_CRITERIA_KEYS = frozenset({"attachment", "user_verification"})


def _webauthn_offence(role: str, webauthn: dict) -> str | None:
    if webauthn.get("disable") is not False:
        return f"webauthn is not enabled (disable={webauthn.get('disable')!r})"
    if webauthn.get("enable_passkey_login"):
        return "enable_passkey_login makes WebAuthn a first factor"
    unchecked = sorted(set(webauthn) - WRITTEN_WEBAUTHN_KEYS) + sorted(
        set(webauthn.get("selection_criteria") or {}) - WRITTEN_SELECTION_CRITERIA_KEYS
    )
    if unchecked:
        return (
            f"carries {unchecked}, never checked against the pinned Authelia version: it "
            "renders, it parses, and the pod refuses to start on it"
        )
    return None


_GOOD_WEBAUTHN = {
    "disable": False,
    "enable_passkey_login": False,
    "display_name": "Authelia example.com",
    "attestation_conveyance_preference": "indirect",
    "timeout": "60 seconds",
    "selection_criteria": {"attachment": "", "user_verification": "preferred"},
}


def _pihole_dns_config(role: str, tpl: str, doc: dict):
    if role == "pihole" and doc.get("kind") == "ConfigMap":
        if doc["metadata"]["name"] == "pihole-dns-config":
            yield "pihole-dns-config", doc.get("data", {})


def _local_wildcard_offence(role: str, data: dict) -> str | None:
    lines = [
        line.strip()
        for conf in data.values()
        for line in conf.splitlines()
        if not line.lstrip().startswith("#")
    ]
    if not any(re.fullmatch(r"local=/local\.[^/]+/", line) for line in lines):
        return "no `local=/local.<domain>/`: an AAAA for a .local. name is forwarded upstream"
    null = [line for line in lines if re.fullmatch(r"address=/[^/]+/(::|#)", line)]
    if null:
        return (
            f"{null} answer the NULL address; a client preferring IPv6 dials `::` first"
        )
    # Without the A wildcard, a template that dropped the block still passes, with `local=` alone
    # giving NXDOMAIN for every .local. name.
    if not any(
        re.fullmatch(r"address=/local\.[^/]+/\d+\.\d+\.\d+\.\d+", line)
        for line in lines
    ):
        return "the .local. A wildcard is gone, so every .local. name resolves nowhere"
    return None


_PIHOLE_WILDCARD = "address=/local.example.com/10.0.0.2\nlocal=/local.example.com/\n"


def _unbound_recovery_offence(role: str, data: dict) -> str | None:
    options = dict(
        line.split(":", 1)
        for line in map(str.strip, data.get("my_settings.conf", "").splitlines())
        if ":" in line and not line.startswith("#")
    )
    if int(options.get("infra-host-ttl", "900")) > 60:
        return "`infra-host-ttl` is over 60s, so unbound skips a recovered server for longer"
    if options.get("infra-keep-probing", "no").strip() != "yes":
        return (
            "`infra-keep-probing` is not `yes`, so unbound stops probing a dead server"
        )
    return None


_UNBOUND_RECOVERS = "server:\n    infra-host-ttl: 60\n    infra-keep-probing: yes\n"


# Airflow's own default for both is 30.
_DAG_PROCESSOR_INTERVALS = (
    "AIRFLOW__DAG_PROCESSOR__MIN_FILE_PROCESS_INTERVAL",
    "AIRFLOW__DAG_PROCESSOR__PRINT_STATS_INTERVAL",
)
_DAG_PROCESSOR_MIN_INTERVAL_S = 600


def _dag_processor_env(role: str, tpl: str, doc: dict):
    if (
        doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] == "airflow-dag-processor"
    ):
        (container,) = pod_spec(doc)["containers"]
        yield (
            "airflow-dag-processor",
            {e["name"]: e.get("value") for e in container["env"]},
        )


def _dag_processor_offence(role: str, env: dict) -> str | None:
    short = [
        name
        for name in _DAG_PROCESSOR_INTERVALS
        if int(env.get(name, 30)) < _DAG_PROCESSOR_MIN_INTERVAL_S
    ]
    return f"{', '.join(short)} is under 600s or unset" if short else None


def _homepage_env(role: str, tpl: str, doc: dict):
    if role == "homepage" and doc.get("kind") == "Deployment":
        (container,) = pod_spec(doc)["containers"]
        yield "homepage", {e["name"]: e.get("value") for e in container["env"]}


def _log_target_offence(role: str, env: dict) -> str | None:
    target = env.get("LOG_TARGETS")
    return None if target == "stdout" else f"LOG_TARGETS is {target!r}, not stdout"


def _longhorn_usage_setting(role: str, tpl: str, doc: dict):
    name = "allow-collecting-longhorn-usage-metrics"
    if doc.get("kind") == "Setting" and doc["metadata"]["name"] == name:
        yield name, doc


def _usage_metrics_offence(role: str, setting: dict) -> str | None:
    value = setting.get("value")
    return None if value == "false" else f"value is {value!r}, not 'false'"


CONFIG_PROPERTIES = (
    Property(
        name="longhorn-sends-no-usage-statistics",
        reason=(
            "Upstream's default adds usage statistics to the version check. Longhorn reads "
            "'true' or 'false', and the Setting keeps its last value if the render drops it."
        ),
        select=_longhorn_usage_setting,
        offence=_usage_metrics_offence,
        red=("longhorn", {"value": "False"}),
        green=("longhorn", {"value": "false"}),
        more_red=(("longhorn", {"value": "true"}),),
        must_find=frozenset({"allow-collecting-longhorn-usage-metrics"}),
    ),
    Property(
        name="homepage-logs-to-stdout-alone",
        reason=(
            "Homepage's /app/config is a 64Mi memory volume. By default the app also writes "
            "logs/homepage.log there, 10 MiB a file and up to 5 files."
        ),
        select=_homepage_env,
        offence=_log_target_offence,
        red=("homepage", {}),
        green=("homepage", {"LOG_TARGETS": "stdout"}),
        more_red=(("homepage", {"LOG_TARGETS": "both"}),),
        must_find=frozenset({"homepage"}),
    ),
    Property(
        name="alloy-emits-the-loki-labels-consumers-select-on",
        reason=(
            "monitor-bridge's selectors, valheim-stats' `{container=...}` "
            'queries and the `{job="syslog"}` deploy annotation on every dashboard select on '
            "`job`, `container`, `pod`, `namespace`, `machine` and `stream`, and on the ABSENCE "
            "of `app`. A missing `machine` or a stray `app` is a shipped-blind bug: the HA ban "
            "check went blind that way on 2026-08-23. The config is River, not YAML, so the "
            "row reads the rendered ConfigMap text."
        ),
        select=_alloy_config,
        offence=_alloy_labels_offence,
        red=("loki-homelab", {"config.alloy": _ALLOY_CLEAN + '\n"app" = "x"'}),
        green=("loki-homelab", {"config.alloy": _ALLOY_CLEAN}),
        must_find=frozenset({"config.alloy"}),
    ),
    Property(
        name="node-exporter-scrapes-csi-global-mounts",
        reason=(
            "A wholesale exclusion of `var/lib/kubelet` hides CSI global mounts from "
            "node_filesystem_readonly, and the `KubeletCSIMountReadOnly` rule reads "
            "green on an EMPTY vector by design. So a regex that widens back to excluding "
            "`var/lib/kubelet/plugins` is invisible to the check: node-exporter stays up, the "
            "family goes empty, and the monitor reads healthy forever (#1243). The pattern must "
            "still exclude the unbounded pod paths, which is what it exists for."
        ),
        select=_node_exporter_mount_exclusion,
        offence=_mount_exclusion_offence,
        # A pattern that hides the CSI global mounts.
        red=(
            "node-exporter",
            {"pattern": r"^/(sys|proc|dev|host|etc|var/lib/kubelet)($|/)"},
        ),
        green=(
            "node-exporter",
            {"pattern": r"^/(sys|proc|dev|host|etc|run|var/lib/kubelet/pods)($|/)"},
        ),
        must_find=frozenset({"node-exporter"}),
    ),
    Property(
        name="authelia-webauthn-is-a-checked-second-factor",
        reason=(
            "`enable_passkey_login` is the first-factor passwordless flow, not a second factor. "
            "Turning it on changes what `one_factor` means for every rule in `access_control`: "
            "a route guarded at one factor becomes reachable with a credential the operator "
            "enrolled as a second one. And Authelia refuses to start on a key it does not "
            "recognise; the pinned version's schema is narrower than the docs site, so "
            "`metadata`, `filtering.prohibit_backup_eligibility` and the experimental passkey "
            "toggles are what a copy-paste brings in. This pod rolls under `Recreate` in front "
            "of most public routes, so that failure lands with the old pod already gone, and "
            "validate/render_lib/k8s.py only asks whether the YAML parses."
        ),
        select=_authelia_webauthn,
        offence=_webauthn_offence,
        red=("authelia", {**_GOOD_WEBAUTHN, "enable_passkey_login": True}),
        green=("authelia", _GOOD_WEBAUTHN),
        more_red=(
            ("authelia", {**_GOOD_WEBAUTHN, "disable": True}),
            # Real in the docs, unchecked here: the copy-paste case.
            ("authelia", {**_GOOD_WEBAUTHN, "metadata": {"enabled": True}}),
            (
                "authelia",
                {
                    **_GOOD_WEBAUTHN,
                    "selection_criteria": {
                        "user_verification": "preferred",
                        "discoverability": "preferred",
                    },
                },
            ),
        ),
        must_find=frozenset({"webauthn"}),
    ),
    Property(
        name="pihole-local-wildcard-answers-aaaa-nodata",
        reason=(
            "Since dnsmasq 2.86 an `address=` line carrying only an IPv4 sends every other record "
            "type upstream, so the `.local.` wildcard needs a second directive to keep AAAA "
            "lookups local. `address=/local.<domain>/::` answers `::`, the IPv6 NULL address: "
            "a client preferring IPv6 tries it first, Happy Eyeballs falls back after a stall, "
            "and grpc-go retries `[::]:443` forever. `local=/local.<domain>/` keeps the query "
            "local and answers NODATA, the form dnsmasq's manual names for restoring the "
            "pre-2.86 behaviour. The property is a pair: `local=` present AND the `::` line "
            "gone, since either alone reads as fixed while the other still answers."
        ),
        select=_pihole_dns_config,
        offence=_local_wildcard_offence,
        red=("pihole", {"02-wildcard.conf": "address=/local.example.com/10.0.0.2\n"}),
        green=("pihole", {"02-wildcard.conf": _PIHOLE_WILDCARD}),
        more_red=(
            (
                "pihole",
                {
                    "02-wildcard.conf": _PIHOLE_WILDCARD
                    + "address=/local.example.com/::\n"
                },
            ),
            ("pihole", {"02-wildcard.conf": "local=/local.example.com/\n"}),
        ),
        must_find=frozenset({"pihole-dns-config"}),
    ),
    Property(
        name="pihole-unbound-retries-dead-servers-within-a-minute",
        reason=(
            "unbound's probes query a name it answers itself, so a WAN outage no longer restarts "
            "it, and a restart was what cleared its memory of servers it had marked dead. With "
            "the defaults, `infra-host-ttl: 900` and `infra-keep-probing: no`, public names can "
            "keep failing for 15 minutes after the WAN returns (#13146)."
        ),
        select=_pihole_dns_config,
        offence=_unbound_recovery_offence,
        red=("pihole", {"my_settings.conf": "server:\n    infra-keep-probing: yes\n"}),
        green=("pihole", {"my_settings.conf": _UNBOUND_RECOVERS}),
        more_red=(
            ("pihole", {"my_settings.conf": "server:\n    infra-host-ttl: 60\n"}),
        ),
        must_find=frozenset({"pihole-dns-config"}),
    ),
    Property(
        name="wg-easy-admin-ui-asks-github-for-no-release",
        reason=(
            "wg-easy caches a failed release lookup for an hour, and its admin UI can stay on "
            "the loading screen while GitHub is unreachable. Renovate tracks the image."
        ),
        select=_wg_easy_env,
        offence=_version_check_offence,
        red=("wg-easy", {}),
        green=("wg-easy", {"DISABLE_VERSION_CHECK": "true"}),
        must_find=frozenset({"wg-easy"}),
    ),
    Property(
        name="slskd-joins-the-distributed-network-only-while-it-shares",
        reason=(
            "Soulseek's distributed network delivers strangers' searches and has each client "
            "relay them. A client with no shared directory spends bandwidth on searches it can "
            "never answer, and a sharing client that stays off the network is never searched."
        ),
        select=_slskd_deployment,
        offence=_dnet_offence,
        red=("slskd", _slskd_env_pod()),
        green=("slskd", _slskd_env_pod(SLSKD_SLSK_NO_DNET="true")),
        more_red=(
            (
                "slskd",
                _slskd_env_pod(SLSKD_SLSK_NO_DNET="true", SLSKD_SHARED_DIR="/music"),
            ),
        ),
        more_green=(("slskd", _slskd_env_pod(SLSKD_SHARED_DIR="/music")),),
        must_find=frozenset({"slskd"}),
    ),
    Property(
        name="the-airflow-dag-processor-rests-between-parses",
        reason=(
            "The DAG files are baked into the image, so a re-parse finds nothing new. At "
            "Airflow's defaults the parses and the stats table write about 50 MB of log a day."
        ),
        select=_dag_processor_env,
        offence=_dag_processor_offence,
        red=("airflow", dict.fromkeys(_DAG_PROCESSOR_INTERVALS, "30")),
        green=("airflow", dict.fromkeys(_DAG_PROCESSOR_INTERVALS, "600")),
        more_red=tuple(("airflow", {name: "600"}) for name in _DAG_PROCESSOR_INTERVALS),
        must_find=frozenset({"airflow-dag-processor"}),
    ),
)
