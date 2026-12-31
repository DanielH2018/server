#!/usr/bin/env python3
"""Check the alert plane's inputs and five server configs with the tools that load them.

A `prometheus.yml` that Prometheus rejects at startup leaves the `Recreate` Deployment with no
running Prometheus, and monitor-bridge reads that Prometheus every cycle. Neither `check-yaml`
nor the k8s manifest validator can see it, because the file is valid YAML inside a valid
ConfigMap. Only Prometheus's own parser can, and promtool is that parser.

THE TOOL PHASE. The script renders the observability, loki-homelab and traefik roles through the
renderer in stub mode, so every secret is its stub. It extracts each rendered file `RENDERED`
names and runs:

- `promtool check config --syntax-only` on `prometheus.yml`. `--syntax-only` skips the files
  the config references, such as the scrape-credential and service-account paths, which do
  not exist outside the pod.
- `amtool check-config` on `alertmanager.yml`, with `homelab.tmpl` written beside it, because
  the config names its template by that relative path. The credentials are `*_file` paths,
  which amtool does not open.
- `promtool check rules` on every rule file in the role's `files/rules/`.
- `promtool test rules` on every test file in the role's `tests/rules/`, each split into parts
  that run in parallel and evaluate only the rules their groups can observe
  (`validate_lib/rule_test_parts.py`). `--every-rule` evaluates every rule in every group, which
  the nightly sweep does.
- `amtool template render` of each notification define in `homelab.tmpl` against each group
  under the role's `tests/alertmanager/`, compared with its expected text
  (`scripts/validate/notification_renders.py`).
- `otelcol-contrib validate` on the collector's `config.yaml` (THE COLLECTOR, below).
- `loki -verify-config` on both Loki servers' `loki.yaml`, and `traefik healthcheck` on Traefik's
  `traefik.yml` (LOKI AND TRAEFIK, below).
- `pint --offline lint` on the role's `files/rules/`, with `scripts/validate/pint/offline.hcl`.
  pint checks what promtool does not, such as a required label's value. `--offline` skips every
  check that queries a Prometheus, because CI cannot reach the cluster;
  `scripts/validate/pint/live.hcl` is the by-hand run that does.

The script also renders the loki-homelab role's `loki-homelab-rules` ConfigMap and runs
`lokitool rules lint --dry-run` on every rule file in that role's `files/rules/` (THE LOKI
RULER, below).

The rendered `prometheus.yml` holds no stubbed value, so the stubbing changes nothing promtool
reads. The stubbed `alertmanager.yml` reads `email` as a placeholder address, which amtool
accepts as it accepts the real one. `FLOOR` names the rendered files the run must find. A
render that stopped producing one fails instead of checking nothing.

THE RULE CONVENTIONS. `scripts/validate/alert_conventions.py:rule_problems` holds the rule
files to the conventions promtool does not check, before the tools run. This script supplies
the rule groups and the rendered `prometheus-rules` keys from the role's render.

THE HOST RULES. A rule about several hosts takes `service` from `origin`, and
`scripts/validate/validate_lib/host_rules.py:host_rule_problems` holds such rules to the
inventory, so a new host that a matcher skips is flagged.

THE SECOND READING. `scripts/validate/validate_lib/alert_retries.py:retry_problems` refuses an alert, in either
rule plane, that posts on one bad reading and is not named there with its reason.

THE THIRD `service` SOURCE. An alert carries `service` as a literal, through a join to a
service mapping's recording rule, or from its scrape job's targets. The third source is for an alert like
`probe_success{job="x"} == 0`, whose series carry `service` because every target of the job
sets it. `alert_conventions.service_from_job` and `rule_test_problems` accept an alert with no
literal `service` on this source only when all three conditions hold:

1. Every vector selector in its expression carries a `job` matcher by equality, and all of them
   name the same job. A regex matcher, a selector with no `job` matcher, or two jobs fail.
2. Every target of that job in the rendered `prometheus.yml` sets `service` in its `labels`.
   A job that discovers its targets sets no static label, so it fails, and so does a job with
   one target that lacks `service`. So does a job whose `relabel_configs` or
   `metric_relabel_configs` can drop or rewrite `service` or `job`, because the static label
   would then never reach the series.
3. Every `exp_alerts` entry for the alert in its promtool test lists `service` in
   `exp_labels`. promtool compares whole label sets, so an expression that drops `service`
   fails that case in the tool phase. An aggregation whose `by` omits it, a `without
   (service)`, an `absent()` and vector matching with `on()` all fail there, without a lexical
   check having to name each shape.

The script hands the rendered `prometheus.yml` to `rule_problems` for condition 2. The second
`promtool test rules` proof shows condition 3 rests on promtool: its bad fixture is an
aggregation whose firing case lists `service`, and promtool fails it because the fired alert
carries none.

THE LOKI RULER. loki-homelab's ruler evaluates LogQL rules from that role's `files/rules/`,
which the role's builder carries into the `loki-homelab-rules` ConfigMap one
key per group in `loki_homelab_rule_groups`. Two checks cover them:

- `lokitool rules lint --dry-run` parses each file's LogQL. Without `--dry-run` lint rewrites
  the file, so `LOKITOOL_ARGS` carries the flag and no call site adds it.
- `alert_conventions.group_list_problems`, with the loki-homelab names, fails when the rule
  files' stems, `loki_homelab_rule_groups` and the rendered ConfigMap's keys are not one set.
  A file the list does not name never reaches the ruler. `LOKI_GROUP_FLOOR` names the group a
  run must find, so an emptied directory, list and ConfigMap fail rather than agree on nothing.

Nothing else in `rule_problems` reads that directory, and pint does not lint it. LogQL has no
`promtool test rules` counterpart, so the fires-in-a-test conventions cannot apply, and the
directory's separation from the observability role's `files/rules/` is what exempts it.

THE GO-TEMPLATE SURVIVAL CHECK. `alertmanager.yml` is part of a Jinja template, and every Go
template expression in it sits inside a Jinja raw block. Jinja refuses most Go expressions as
syntax errors, and the hook reports that failed render. A Go expression that Jinja can parse
is consumed instead, and the rendered file still passes amtool. `go_template_problems`
therefore requires three things of the render, none of which an edit to the Jinja source can
take away by rewriting the expression:

- the text of every raw block in the source, verbatim;
- `{{ template "<name>" . }}` for every template `homelab.tmpl` defines, so a reference
  rewritten outside its raw block is still required;
- `{{ .Status }}`, the Watchdog's payload.

THE ALLOY LOAD. loki-homelab's `config.alloy` holds stage selectors that Alloy parses itself,
and neither Loki nor lokitool parses them the same way. A selector with a `| json` stage is
valid to both and crash-loops the DaemonSet. `alloy validate` never builds the components, so it
misses an error only the build finds. `alloy run` builds them, and
a config it rejects at the initial load ends the process. The script renders the role's
Alloy ConfigMap and boots the pinned Alloy on its `config.alloy` key for `ALLOY_LOAD_SECONDS`. An
exit before then fails the check, and a process still running after it passes.
`discovery.kubernetes` gets a kubeconfig (`ALLOY_KUBECONFIG`) because the run has no
service-account token to read, which shifts the line number of any error after that block by
one. The run sets `HOSTNAME` because the config reads it.

THE COLLECTOR. The `otel-collector` DaemonSet loads `config.yaml` from the role's
`otel-collector-config` ConfigMap, and a key the pinned collector refuses crash-loops it on every
node. `otelcol-contrib validate`, at the tag of `observability_k8s_collector_image`, unmarshals
the config and builds its pipelines without starting them, so a Renovate bump to a release that
refuses a key fails its PR rather than its deploy. The config reads `NODE_NAME`, which the pod
gets from the downward API, so the run sets it: without it the `resource/node` processor fails
to build.

LOKI AND TRAEFIK. Each refuses to start on a key it does not know. Traefik's Deployment is
`Recreate`, so a refused `traefik.yml` leaves the cluster with no ingress. `loki -verify-config`
loads the config and exits. Traefik has no such command. Its `healthcheck` loads the config, then
asks the ping port, where nothing listens outside the pod. So a refused connection means that the
config loaded, and any other failure is the config's.

THE TOOLS. `scripts/validate/alert_tools.sh` provisions promtool, amtool and otelcol-contrib at
the observability role's image tags, loki, lokitool and alloy at loki-homelab's, traefik at the
traefik role's, and pint at the version it pins, into `alert-tools/` under the git common dir,
which every worktree of a clone shares. Every tool call goes through it.

THE REMEMBERED PASSES. With `--skip-passed`, a rule-test file that passed `promtool test rules`
is skipped until one of its inputs changes (`validate_lib/rule_test_passes.py`). The passes live
in `alert-rule-passes/` under the git common dir, which every worktree shares, and deleting that
directory clears them. Only the commit hook's entry in `prek.toml` passes the flag. CI runs the
same entry, so the flag does nothing where `CI` is set. Every other check runs each time.

`--prove-red` runs each tool command against `PROOFS`, the fixtures in
`scripts/validate/tests/fixtures/alert_rules/`. It exits 0 only when every tool accepts its
good fixture and rejects its bad one with the expected message. The accepting half proves the
tool ran at all: a missing binary also exits non-zero, and without the good fixture it would
read as a rejection. CI's `hooks` job runs this step after provisioning. The pytest shards
install no binaries, so that step is the tools' red proof.

Run directly or via the `validate-alert-rules` prek hook. Exits non-zero on any problem and
prints each one, with the tool's output, on stderr.
"""

import functools
import os
import re
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from lib.cli_help import ArgumentParser
from lib.git import git_stdout
from lib.k8s_roles import k8s_entries
from lib.render_context import render_context
from lib.repo_paths import K8S_ROLES, REPO
from validate.notification_renders import RENDER_CASES, render_problems
from validate.validate_lib.alert_retries import retry_problems
from validate.validate_lib.host_rules import host_rule_problems
from validate.validate_lib.rule_test_parts import split_rule_test
from validate.validate_lib.rule_test_passes import RuleTestPasses
from validate.validate_lib.scratch import SCRATCH_ROOT
from validate.alert_conventions import (
    RULE_TESTS_DIR,
    RULES_CONFIGMAP,
    RULES_DIR,
    group_list_problems,
    rule_problems,
)

ROLE = "observability"
ROLE_DIR = K8S_ROLES / ROLE
TOOLS = REPO / "scripts" / "validate" / "alert_tools.sh"
FIXTURES = REPO / "scripts" / "validate" / "tests" / "fixtures" / "alert_rules"
PINT_OFFLINE = REPO / "scripts" / "validate" / "pint" / "offline.hcl"
# INFO lines go to stderr and colour codes would land in the problem text, so the run is quiet and
# plain.
PINT_ARGS = (
    "--no-color",
    "--log-level",
    "warn",
    "--offline",
    "--config",
    str(PINT_OFFLINE),
    "lint",
)

LOKI_ROLE = "loki-homelab"

# Each file the tools check, mapped to the role that renders it, the kind and name of the object
# that carries it, and its key there.
RENDERED = {
    "prometheus.yml": (ROLE, "ConfigMap", "prometheus-config", "prometheus.yml"),
    "alertmanager.yml": (ROLE, "Secret", "alertmanager-config", "alertmanager.yml"),
    "homelab.tmpl": (ROLE, "Secret", "alertmanager-config", "homelab.tmpl"),
    "config.yaml": (ROLE, "ConfigMap", "otel-collector-config", "config.yaml"),
    "loki.yaml": (ROLE, "ConfigMap", "loki-config", "loki.yaml"),
    "loki-homelab.yaml": (LOKI_ROLE, "ConfigMap", "loki-homelab-config", "loki.yaml"),
    "traefik.yml": ("traefik", "ConfigMap", "traefik-static", "traefik.yml"),
}

FLOOR = frozenset(
    {
        "prometheus.yml",
        "alertmanager.yml",
        "homelab.tmpl",
        "config.yaml",
        "loki.yaml",
        "loki-homelab.yaml",
        "traefik.yml",
    }
)

# `{{ .Status }}` is the Watchdog's payload and is required whatever the source holds.
ALERTMANAGER_SOURCE = ROLE_DIR / "templates" / "config" / "alertmanager.yml.j2"
WATCHDOG_STATUS = "{{ .Status }}"
RAW_BLOCK = re.compile(r"\{% raw %\}(.*?)\{% endraw %\}", re.DOTALL)
TEMPLATE_DEFINE = re.compile(r'\{\{-? define "([^"]+)" -?\}\}')

LOKI_ROLE_DIR = K8S_ROLES / LOKI_ROLE
LOKI_RULES_DIR = LOKI_ROLE_DIR / "files" / "rules"
LOKI_RULES_CONFIGMAP = "loki-homelab-rules"
LOKI_RULE_GROUPS = "loki_homelab_rule_groups"
LOKI_GROUP_FLOOR = frozenset({"homelab-logs"})
# lokitool's arguments before the rule file. `--dry-run` keeps lint from rewriting the file.
LOKITOOL_ARGS = ("rules", "lint", "--dry-run")
LOKI_ARGS = ("-verify-config", "-config.file")
TRAEFIK_ARGS = ("healthcheck", "--configFile")
# `traefik healthcheck` got as far as the ping port, free or taken, so it loaded the config.
TRAEFIK_LOADED = re.compile(
    r"/ping\": dial tcp \S*:\d+: connect: connection refused|^Bad healthcheck status",
    re.M,
)

ALLOY_CONFIGMAP = "loki-homelab-alloy-config"
ALLOY_CONFIG_KEY = "config.alloy"
# A config Alloy rejects ends the process in under a second, so the window only bounds the passing
# case.
ALLOY_LOAD_SECONDS = 8
# `discovery.kubernetes` reads the service-account token when the component loads, which does not
# exist outside a pod; a kubeconfig for an address nothing listens on lets it build.
ALLOY_KUBE_COMPONENT = re.compile(r'^(discovery\.kubernetes "[^"]+" \{)$', re.MULTILINE)
ALLOY_KUBECONFIG = """\
apiVersion: v1
kind: Config
clusters: [{name: c, cluster: {server: "http://127.0.0.1:1"}}]
contexts: [{name: x, context: {cluster: c, user: u}}]
current-context: x
users: [{name: u, user: {}}]
"""


# A tool run: the argv after `alert_tools.sh`, returning (exit code, combined output).
Runner = Callable[[list[str]], tuple[int, str]]


@dataclass(frozen=True)
class Proof:
    """One tool's red proof: a fixture it must accept and one it must reject.

    Attributes:
        tool: A tool `alert_tools.sh` runs.
        args: The tool's arguments, ending before the fixture path.
        good: The fixture the tool must accept.
        bad: The fixture the tool must reject.
        marker: Text the rejection's output must hold, so a crash or a usage error does not
            pass as the validation failing.
    """

    tool: str
    args: tuple[str, ...]
    good: str
    bad: str
    marker: str


PROOFS = (
    Proof(
        "promtool",
        ("check", "rules"),
        "good-rules.yaml",
        "bad-rules.yaml",
        "parse error",
    ),
    Proof(
        "promtool",
        ("test", "rules"),
        "good-rules.test.yaml",
        "bad-rules.test.yaml",
        "alertname: FixtureTargetDown, time: 3m",
    ),
    Proof(
        "promtool",
        ("test", "rules"),
        "good-job-service-rules.test.yaml",
        "bad-job-service-rules.test.yaml",
        "alertname: FixtureProbesAggregated, time: 3m",
    ),
    Proof(
        "amtool",
        ("check-config",),
        "good-alertmanager.yml",
        "bad-alertmanager.yml",
        "undefined receiver",
    ),
    Proof(
        "promtool",
        ("check", "config", "--syntax-only"),
        "good-prometheus.yml",
        "bad-prometheus.yml",
        "not found in type",
    ),
    Proof(
        "pint",
        PINT_ARGS,
        "good-rules.yaml",
        "bad-pint-rules.yaml",
        "`severity` label is required",
    ),
    Proof(
        "lokitool",
        LOKITOOL_ARGS,
        "good-loki-rules.yaml",
        "bad-loki-rules.yaml",
        "could not parse expression",
    ),
    Proof(
        "alloy",
        ("run",),
        "good-alloy.alloy",
        "bad-alloy.alloy",
        "unsupported stage in selector",
    ),
    Proof(
        "otelcol-contrib",
        ("validate", "--config"),
        "good-collector.yaml",
        "bad-collector.yaml",
        "use resource_constant_labels instead",
    ),
    Proof(
        "loki",
        LOKI_ARGS,
        "good-loki.yaml",
        "bad-loki.yaml",
        "field auth_enable not found",
    ),
    Proof(
        "traefik",
        TRAEFIK_ARGS,
        "good-traefik.yml",
        "bad-traefik.yml",
        "field not found, node: graceTimeoutSeconds",
    ),
)


def _free_port() -> int:
    """A TCP port on loopback that nothing held a moment ago."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run_alloy_load(config: Path) -> tuple[int, str]:
    """Boot the pinned Alloy on `config` and report whether its initial load succeeded.

    Returns:
        (0, "") when Alloy is still running after `ALLOY_LOAD_SECONDS`, else the exit code
        (1 for an exit with code 0) and the combined output of the process that ended.
    """
    # Provision first, so a cold cache's 167 MB fetch is not counted against the window.
    fetched = subprocess.run(
        [str(TOOLS), "alloy", "--version"],
        capture_output=True,
        text=True,
        timeout=1500,
        check=False,
    )
    if fetched.returncode != 0:
        return fetched.returncode, fetched.stdout + fetched.stderr
    with tempfile.TemporaryDirectory(prefix="alloy-load-", dir=SCRATCH_ROOT) as tmp:
        work = Path(tmp)
        kubeconfig = work / "kubeconfig"
        kubeconfig.write_text(ALLOY_KUBECONFIG)
        booted = work / "config.alloy"
        booted.write_text(
            ALLOY_KUBE_COMPONENT.sub(
                rf'\1\n  kubeconfig_file = "{kubeconfig}"', config.read_text()
            )
        )
        log = work / "alloy.log"
        with log.open("w") as sink:
            proc = subprocess.Popen(
                [
                    str(TOOLS),
                    "alloy",
                    "run",
                    f"--server.http.listen-addr=127.0.0.1:{_free_port()}",
                    "--disable-reporting",
                    f"--storage.path={work / 'data'}",
                    str(booted),
                ],
                stdout=sink,
                stderr=subprocess.STDOUT,
                env={**os.environ, "HOSTNAME": "alloy-config-check"},
            )
            try:
                proc.wait(timeout=ALLOY_LOAD_SECONDS)
            except subprocess.TimeoutExpired:
                # alert_tools.sh execs the tool, so this is Alloy itself; SIGKILL because a graceful
                # stop of a loaded config takes over two minutes.
                proc.kill()
                proc.wait()
                return 0, ""
        return proc.returncode or 1, log.read_text()


def run_tool(argv: list[str]) -> tuple[int, str]:
    """Run `alert_tools.sh <argv>` and return its exit code and combined output.

    `alloy run <config>` goes through `run_alloy_load`, because the process never ends on its own
    when the config loads. `traefik healthcheck` reads as 0 once it loaded its config, though
    nothing answers its ping port. Every other tool gets a `TMPDIR` of
    its own under `SCRATCH_ROOT`, removed when it ends.
    """
    if argv[:2] == ["alloy", "run"]:
        return run_alloy_load(Path(argv[-1]))
    with tempfile.TemporaryDirectory(prefix="alert-tool-", dir=SCRATCH_ROOT) as scratch:
        proc = subprocess.run(
            [str(TOOLS), *argv],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            env={
                **os.environ,
                "NODE_NAME": "collector-config-check",
                "TMPDIR": scratch,
            },
        )
    output = proc.stdout + proc.stderr
    if argv[0] == "traefik" and TRAEFIK_LOADED.search(output):
        return 0, output
    return proc.returncode, output


@functools.cache
def _rendered_objects(role: str) -> dict[tuple[str, str], dict[str, str]]:
    """Each ConfigMap and Secret of `role`'s stub-mode render, as its data by kind and name.

    Raises:
        RuntimeError: the role failed to render.
    """
    from renderer.renderer_lib.cluster import RenderError, render_tag
    from renderer.renderer_lib.documents import parse_documents
    from renderer.template_filters.secret_stubs import stub_vars

    try:
        rendered = render_tag(role, stub_vars())
    except RenderError as exc:
        raise RuntimeError(f"{role} failed to render: {exc}") from exc
    return {
        (obj.kind, obj.name): doc.get("data") or doc.get("stringData") or {}
        for obj, doc in parse_documents(rendered.manifest_texts())
        if obj.kind in ("ConfigMap", "Secret")
    }


def rendered_files() -> dict[str, str]:
    """The text of every file `RENDERED` names, from its role's render.

    A file whose object or key the render does not produce is left out, which `FLOOR` turns
    into a problem rather than a silent skip.

    Raises:
        RuntimeError: a role failed to render.
    """
    return {
        name: data[key]
        for name, (role, kind, obj, key) in RENDERED.items()
        for data in [_rendered_objects(role).get((kind, obj), {})]
        if key in data
    }


def floor_problems(found: Mapping[str, str]) -> list[str]:
    """A problem for each `FLOOR` file the render did not produce."""
    return [
        f"{key}: the render produced no such file, so nothing checked it"
        for key in sorted(FLOOR - found.keys())
    ]


def go_template_problems(source: str, rendered: str, templates: str) -> list[str]:
    """A problem for each Go template expression the render of `source` lost.

    Args:
        source: The text of the Jinja template that renders `alertmanager.yml`.
        rendered: The rendered `alertmanager.yml`.
        templates: The text of `homelab.tmpl`. The render must reference each `define` that no
            other template in it does.
    """
    references = (
        f'{{{{ template "{name}" . }}}}' for name in TEMPLATE_DEFINE.findall(templates)
    )
    required = {
        WATCHDOG_STATUS,
        *(block for block in RAW_BLOCK.findall(source) if block.strip()),
        *(reference for reference in references if reference not in templates),
    }
    if not TEMPLATE_DEFINE.search(templates):
        return [
            "homelab.tmpl: defines no template, so nothing says which references "
            "alertmanager.yml must keep"
        ]
    return [
        f"alertmanager.yml: the render lost `{expr}`. A Go expression outside a Jinja raw "
        "block is consumed by the render, and Alertmanager then sends an empty field."
        for expr in sorted(required)
        if expr not in rendered
    ]


def rendered_rule_keys() -> tuple[list[str], set[str]]:
    """`observability_rule_groups` and the rendered `prometheus-rules` ConfigMap's data keys.

    Raises:
        RuntimeError: the role failed to render.
    """
    ctx = render_context(
        ROLE_DIR, overrides={"container_item": k8s_entries()[ROLE]}, strict=True
    )
    keys = set(_rendered_objects(ROLE).get(("ConfigMap", RULES_CONFIGMAP), {}))
    return list(ctx.get("observability_rule_groups") or []), keys


def rendered_loki_rule_keys() -> tuple[list[str], set[str]]:
    """`loki_homelab_rule_groups` and the rendered `loki-homelab-rules` ConfigMap's data keys.

    Raises:
        RuntimeError: the role failed to render.
    """
    ctx = render_context(LOKI_ROLE_DIR, strict=True)
    return list(ctx.get(LOKI_RULE_GROUPS) or []), set(
        _rendered_objects(LOKI_ROLE).get(("ConfigMap", LOKI_RULES_CONFIGMAP), {})
    )


def rendered_alloy_config() -> str:
    """The `config.alloy` key of loki-homelab's rendered `loki-homelab-alloy-config` ConfigMap.

    Raises:
        RuntimeError: the role failed to render or the ConfigMap carries no such key.
    """
    text = (
        _rendered_objects(LOKI_ROLE)
        .get(("ConfigMap", ALLOY_CONFIGMAP), {})
        .get(ALLOY_CONFIG_KEY)
    )
    if text:
        return text
    raise RuntimeError(
        f"{LOKI_ROLE} renders no {ALLOY_CONFIGMAP} ConfigMap with a {ALLOY_CONFIG_KEY} key, "
        "so nothing checked the Alloy config"
    )


def loki_group_problems(
    groups: list[str], keys: set[str], rules_dir: Path = LOKI_RULES_DIR
) -> list[str]:
    """A problem for each group the Loki rule files, their list and their ConfigMap disagree on.

    Args:
        groups: `loki_homelab_rule_groups`.
        keys: The rendered `loki-homelab-rules` ConfigMap's data keys.
        rules_dir: The Loki rule files.
    """
    return group_list_problems(
        {p.stem for p in rules_dir.glob("*.yaml")},
        groups,
        keys,
        floor=LOKI_GROUP_FLOOR,
        list_name=LOKI_RULE_GROUPS,
        configmap=LOKI_RULES_CONFIGMAP,
        rules_path=f"{LOKI_ROLE}/files/rules",
    )


def tool_checks(
    rendered: Mapping[str, Path],
    rules_dir: Path = RULES_DIR,
    tests_dir: Path = RULE_TESTS_DIR,
    loki_rules_dir: Path = LOKI_RULES_DIR,
) -> list[list[str]]:
    """The tool invocations for every discovered input, as `alert_tools.sh` argv lists."""
    checks = []
    if "alertmanager.yml" in rendered:
        checks.append(["amtool", "check-config", str(rendered["alertmanager.yml"])])
    if "prometheus.yml" in rendered:
        checks.append(
            [
                "promtool",
                "check",
                "config",
                "--syntax-only",
                str(rendered["prometheus.yml"]),
            ]
        )
    if "config.yaml" in rendered:
        checks.append(
            ["otelcol-contrib", "validate", "--config", str(rendered["config.yaml"])]
        )
    checks += [
        ["loki", *LOKI_ARGS, str(rendered[name])]
        for name in ("loki.yaml", "loki-homelab.yaml")
        if name in rendered
    ]
    if "traefik.yml" in rendered:
        checks.append(["traefik", *TRAEFIK_ARGS, str(rendered["traefik.yml"])])
    checks += [
        ["promtool", "check", "rules", str(p)] for p in sorted(rules_dir.glob("*.yaml"))
    ]
    checks += [
        ["promtool", "test", "rules", str(p)]
        for p in sorted(tests_dir.glob("*.test.yaml"))
    ]
    checks.append(["pint", *PINT_ARGS, str(rules_dir)])
    checks += [
        ["lokitool", *LOKITOOL_ARGS, str(p)]
        for p in sorted(loki_rules_dir.glob("*.yaml"))
    ]
    return checks


def check_tree(
    run: Runner = run_tool,
    render: Callable[[], dict[str, str]] | None = None,
    render_rules: Callable[[], tuple[list[str], set[str]]] | None = None,
    rules_dir: Path = RULES_DIR,
    tests_dir: Path = RULE_TESTS_DIR,
    render_loki_rules: Callable[[], tuple[list[str], set[str]]] | None = None,
    loki_rules_dir: Path = LOKI_RULES_DIR,
    render_cases: Path = RENDER_CASES,
    render_alloy: Callable[[], str] | None = None,
    jobs: int = os.process_cpu_count() or 1,
    passes_dir: Path | None = None,
    every_rule: bool = False,
) -> list[str]:
    """Render the role, apply the floors and the rule conventions, and run every tool check.

    Args:
        run: Runs one tool invocation.
        render: Returns the rendered files; `rendered_files` unless a test passes another.
        render_rules: Returns the rule groups and the rendered rule keys;
            `rendered_rule_keys` unless a test passes another.
        rules_dir: The rule files.
        tests_dir: Their promtool tests.
        render_loki_rules: Returns the Loki rule groups and the rendered Loki rule keys;
            `rendered_loki_rule_keys` unless a test passes another.
        loki_rules_dir: The Loki ruler's rule files.
        render_cases: The alert groups and expected text of the notification renders.
        render_alloy: Returns loki-homelab's rendered Alloy config; `rendered_alloy_config`
            unless a test passes another.
        jobs: The most tool calls to run at once, which also sets how finely a rule-test file
            is split (`validate_lib/rule_test_parts.py`). `run` must be safe to call from
            that many threads.
        passes_dir: Where the rule-test files that passed are remembered. None runs every
            test and remembers nothing.
        every_rule: Evaluate every rule in every test group, not only the ones the group can
            observe.
    """
    try:
        found = (render or rendered_files)()
        groups, keys = (render_rules or rendered_rule_keys)()
        loki_groups, loki_keys = (render_loki_rules or rendered_loki_rule_keys)()
        alloy_config = (render_alloy or rendered_alloy_config)()
    except RuntimeError as err:
        # A Go expression outside a raw block usually lands here, as a Jinja syntax error.
        return [str(err)]
    problems = floor_problems(found) + rule_problems(
        groups,
        keys,
        rules_dir,
        tests_dir,
        prometheus_yml=found.get("prometheus.yml"),
    )
    problems += host_rule_problems(rules_dir)
    problems += loki_group_problems(loki_groups, loki_keys, loki_rules_dir)
    # Over part of the tree, a row whose rule is in the other part would read as stale.
    whole_tree = (rules_dir, loki_rules_dir) == (RULES_DIR, LOKI_RULES_DIR)
    if whole_tree and "alertmanager.yml" in found:
        problems += retry_problems(
            [*sorted(rules_dir.glob("*.yaml")), *sorted(loki_rules_dir.glob("*.yaml"))],
            found["alertmanager.yml"],
        )
    if "alertmanager.yml" in found and "homelab.tmpl" in found:
        problems += go_template_problems(
            ALERTMANAGER_SOURCE.read_text(),
            found["alertmanager.yml"],
            found["homelab.tmpl"],
        )
    with tempfile.TemporaryDirectory(prefix="alert-rules-", dir=SCRATCH_ROOT) as tmp:
        paths = {}
        for key, text in found.items():
            paths[key] = Path(tmp) / key
            paths[key].write_text(text)
        parts_dir = Path(tmp) / "rule-test-parts"
        parts_dir.mkdir()
        passes = RuleTestPasses(passes_dir, run) if passes_dir else None
        test_passed: dict[Path, bool] = {}
        skipped = 0
        runs = []
        for argv in tool_checks(paths, rules_dir, tests_dir, loki_rules_dir):
            if argv[:3] != ["promtool", "test", "rules"]:
                runs.append((" ".join(argv), argv, None))
                continue
            test_file = Path(argv[-1])
            if passes and passes.has_passed(test_file):
                skipped += 1
                continue
            test_passed[test_file] = True
            parts = split_rule_test(test_file, jobs, parts_dir, every_rule=every_rule)
            for part, groups in parts:
                label = " ".join(argv)
                if len(parts) > 1:
                    label += (
                        f" (its test groups {', '.join(str(g + 1) for g in groups)})"
                    )
                runs.append((label, [*argv[:-1], str(part)], test_file))
        if skipped:
            print(f"{skipped} rule-test files skipped: passed, and no input changed")
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(run, [argv for _label, argv, _test in runs]))
        for (label, _argv, test_file), (code, output) in zip(
            runs, results, strict=True
        ):
            if code != 0:
                problems.append(f"`{label}` exited {code}:\n{output.rstrip()}")
                if test_file:
                    test_passed[test_file] = False
        if passes:
            for test_file, passed in test_passed.items():
                if passed:
                    passes.remember(test_file)
        alloy_path = Path(tmp) / ALLOY_CONFIG_KEY
        alloy_path.write_text(alloy_config)
        # After the pool: a load slowed past ALLOY_LOAD_SECONDS by contention reads as a pass.
        code, output = run(["alloy", "run", str(alloy_path)])
        if code != 0:
            problems.append(
                f"`alloy run {ALLOY_CONFIG_KEY}` exited {code} on loki-homelab's rendered "
                f"config:\n{output.rstrip()}"
            )
    problems += render_problems(run, cases=render_cases)
    return problems


def prove_red(run: Runner = run_tool, fixtures: Path = FIXTURES) -> list[str]:
    """A problem for each tool that fails to accept its good fixture or reject its bad one."""
    problems = []
    for proof in PROOFS:
        command = " ".join((proof.tool, *proof.args))
        code, output = run([proof.tool, *proof.args, str(fixtures / proof.good)])
        if code != 0:
            problems.append(
                f"`{command}` exited {code} on {proof.good}, which it must accept. Until it "
                f"does, a rejection proves nothing:\n{output.rstrip()}"
            )
        code, output = run([proof.tool, *proof.args, str(fixtures / proof.bad)])
        if code == 0:
            problems.append(f"`{command}` accepted {proof.bad}, which it must reject")
        elif proof.marker not in output:
            problems.append(
                f"`{command}` exited {code} on {proof.bad} without saying "
                f"{proof.marker!r}:\n{output.rstrip()}"
            )
    return problems


def remembered_passes_dir(skip_passed: bool, env: Mapping[str, str]) -> Path | None:
    """The directory of remembered passes, or None when this run must test everything.

    Args:
        skip_passed: Whether the run was given `--skip-passed`.
        env: The process environment. A non-empty `CI` overrides the flag.
    """
    if not skip_passed or env.get("CI"):
        return None
    common = git_stdout(
        "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=REPO
    )
    return Path(common) / "alert-rule-passes"


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--prove-red",
        action="store_true",
        help="run each tool against its good and bad fixture instead of the tree",
    )
    parser.add_argument(
        "--write-renders",
        action="store_true",
        help="rewrite the expected notification renders from homelab.tmpl instead of checking",
    )
    parser.add_argument(
        "--skip-passed",
        action="store_true",
        help="skip each rule-test file that passed and whose inputs are unchanged; "
        "ignored where CI is set",
    )
    parser.add_argument(
        "--every-rule",
        action="store_true",
        help="evaluate every rule in every rule-test group, not only the ones the group can "
        "observe; several times slower",
    )
    args = parser.parse_args(argv)
    if args.write_renders:
        problems = render_problems(run_tool, write=True)
    elif args.prove_red:
        problems = prove_red()
    else:
        problems = check_tree(
            passes_dir=remembered_passes_dir(args.skip_passed, os.environ),
            every_rule=args.every_rule,
        )
    for problem in problems:
        print(f"[FAIL] {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
