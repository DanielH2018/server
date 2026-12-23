"""Rendered-manifest property rows whose subject is config a ConfigMap, an arg or a hostPath carries.

`test_rendered_properties.py` runs these rows beside its own. The rules for what makes a row are in
its docstring.
"""

import re

from lib import yaml_fast
from lib.json_types import as_object

from _k8s_render import pod_spec
from _property_table import Property

_PROMETHEUS_ROLE = "observability"


def _speedtest_scrape_job(role: str, tpl: str, doc: dict):
    if role != _PROMETHEUS_ROLE or doc.get("kind") != "ConfigMap":
        return
    config = doc.get("data", {}).get("prometheus.yml")
    if config is None:
        return
    prometheus: dict = as_object(yaml_fast.safe_load(config), "prometheus.yml")
    for job in prometheus["scrape_configs"]:
        if job.get("job_name") == "speedtest":
            yield "speedtest", job


SPEEDTEST_TARGETS = [{"targets": ["speedtest.homelab.svc:80"]}]


def _speedtest_offence(role: str, job: dict) -> str | None:
    if job.get("metrics_path") != "/prometheus":
        return f"metrics_path is {job.get('metrics_path')!r}, not '/prometheus'"
    if job.get("static_configs") != SPEEDTEST_TARGETS:
        return f"targets are {job.get('static_configs')!r}, not {SPEEDTEST_TARGETS!r}"
    return None


def _docs_nginx_conf(role: str, tpl: str, doc: dict):
    if role == "docs" and doc.get("kind") == "ConfigMap":
        data = doc.get("data", {})
        if "default.conf" in data:
            yield "default.conf", data


NO_CACHE = 'add_header Cache-Control "no-cache";'
_CACHE_CONTROL = re.compile(r'add_header Cache-Control "([^"]*)"')


def effective_asset_cache_control(conf: str) -> str | None:
    """The Cache-Control `location /` answers with, under nginx's no-merge rule."""
    location = re.search(r"location / \{(.*?)\n\s*\}", conf, re.DOTALL)
    if location is None:
        return None
    if "add_header" in location.group(1):
        found = _CACHE_CONTROL.search(location.group(1))
        return found.group(1) if found else None
    outside_locations = re.sub(r"location [^{]*\{.*?\n\s*\}", "", conf, flags=re.DOTALL)
    found = _CACHE_CONTROL.search(outside_locations)
    return found.group(1) if found else None


def _docs_no_cache_offence(role: str, data: dict) -> str | None:
    conf = data["default.conf"]
    if NO_CACHE not in conf:
        return f"default.conf does not carry {NO_CACHE}"
    effective = effective_asset_cache_control(conf)
    if effective != "no-cache":
        return (
            f"`location /` answers Cache-Control {effective!r}: an add_header of its own "
            "drops the server-level policy"
        )
    return None


_DOCS_CONF = (
    'server {\n    add_header Cache-Control "no-cache";\n'
    "    location = /healthz {\n        return 200;\n    }\n"
    "    location / {\n        try_files $uri =404;\n    }\n}\n"
)


def _alloy_config(role: str, tpl: str, doc: dict):
    if role == "loki-homelab" and doc.get("kind") == "ConfigMap":
        data = doc.get("data", {})
        if "config.alloy" in data:
            yield "config.alloy", data


ALLOY_REQUIRED_FRAGMENTS = (
    # The containerd envelope strip. Without it a start-anchored parser captures the envelope.
    "stage.cri {}",
    # The Traefik drop stage, scoped to the rotate sidecar and nothing else.
    'selector = "{container=\\"access-log-rotate\\"}"',
    'drop_counter_reason = "traefik_routine_access_log"',
    '"DownstreamStatus\\":(200|204|304),.*\\"Duration\\":[0-9]{1,9},',
    'selector = "{container=\\"home-assistant\\"}"',
    "stage.replace {",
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


_QUIET_APPS = {
    ("blackbox-exporter", "blackbox-exporter"),
    ("karakeep", "karakeep"),
}


def _routine_logging_containers(role: str, tpl: str, doc: dict):
    if doc.get("kind") != "Deployment":
        return
    for container in pod_spec(doc).get("containers", []):
        if container["name"] == "exportarr":
            yield f"{role}:exportarr", container
        elif (role, container["name"]) in _QUIET_APPS:
            yield role, container


def _routine_logging_offence(role: str, container: dict) -> str | None:
    if container["name"] == "blackbox-exporter":
        if "--log.prober=warn" in container.get("args", []):
            return None
        return "blackbox-exporter runs without --log.prober=warn"
    env = {e["name"]: e.get("value") for e in container.get("env", [])}
    if env.get("LOG_LEVEL") != "warn":
        return f"LOG_LEVEL is {env.get('LOG_LEVEL')!r}, not 'warn'"
    if container["name"] == "karakeep" and not env.get("NO_COLOR"):
        return "NO_COLOR is unset, so every line carries ANSI colour codes"
    return None


def _container(name: str, args=(), **env: str) -> dict:
    return {
        "name": name,
        "args": list(args),
        "env": [{"name": k, "value": v} for k, v in env.items()],
    }


CONFIG_PROPERTIES = (
    Property(
        name="speedtest-scraped-at-its-native-endpoint",
        reason=(
            "monitor-bridge's `speedtest` check exports a pass or fail, not the measured speeds. "
            "Only a Prometheus scrape of speedtest-tracker answers whether a slow result is a "
            "one-off or a week-long slide (#996). The app serves `/prometheus` natively, so the "
            "job in observability's prometheus.yml.j2 is the whole integration, and a wrong "
            "path or target leaves a silently empty or 404ing target."
        ),
        select=_speedtest_scrape_job,
        offence=_speedtest_offence,
        red=(
            _PROMETHEUS_ROLE,
            {"metrics_path": "/metrics", "static_configs": SPEEDTEST_TARGETS},
        ),
        green=(
            _PROMETHEUS_ROLE,
            {"metrics_path": "/prometheus", "static_configs": SPEEDTEST_TARGETS},
        ),
        must_find=frozenset({"speedtest"}),
    ),
    Property(
        name="docs-nginx-revalidates-assets",
        reason=(
            "Nothing this repo writes into the docs tree is content-hashed, so a browser or an "
            "edge that caches a script past a rebuild runs the old bundle against the new page. "
            "`no-cache` is revalidate-before-use (an unchanged file still answers 304), and it "
            "sits at `server` level so `location /` inherits it. nginx's `add_header` does not "
            "merge across levels: a location declaring ANY `add_header` drops every inherited "
            "one, which is why `/build-info.json` restates its policy and `location /` must "
            "declare none."
        ),
        select=_docs_nginx_conf,
        offence=_docs_no_cache_offence,
        red=(
            "docs",
            {
                "default.conf": _DOCS_CONF.replace(
                    "try_files", "add_header X-Frame-Options DENY;\n        try_files"
                )
            },
        ),
        green=("docs", {"default.conf": _DOCS_CONF}),
        must_find=frozenset({"default.conf"}),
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
            {"pattern": r"^/(sys|proc|dev|host|etc|var/lib/kubelet/pods)($|/)"},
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
        name="routine-success-logs-at-warn",
        reason=(
            "At info, blackbox-exporter logs two lines per SSO probe, exportarr one per API "
            "request of every scrape, and karakeep two coloured lines per request: about 230k "
            "lines a day nobody reads (#8988). Each runs at warn, so its warnings and errors "
            "still ship."
        ),
        select=_routine_logging_containers,
        offence=_routine_logging_offence,
        red=("sonarr", _container("exportarr", LOG_LEVEL="info")),
        more_red=(
            ("sonarr", _container("exportarr")),
            (
                "blackbox-exporter",
                _container("blackbox-exporter", ["--log.level=warn"]),
            ),
            ("karakeep", _container("karakeep", LOG_LEVEL="warn")),
        ),
        green=("sonarr", _container("exportarr", LOG_LEVEL="warn")),
        more_green=(
            (
                "blackbox-exporter",
                _container("blackbox-exporter", ["--log.prober=warn"]),
            ),
            ("karakeep", _container("karakeep", LOG_LEVEL="warn", NO_COLOR="1")),
        ),
        must_find=frozenset(
            {
                "blackbox-exporter",
                "karakeep",
                "sonarr:exportarr",
                "radarr:exportarr",
                "lidarr:exportarr",
                "prowlarr:exportarr",
            }
        ),
    ),
)
