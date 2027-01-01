"""Census rows that hold a Python builder to the shared shapes in `renderer.builders`.

The shapes are `workload`, `rbac.grant`, `cron.cron_job` and `payload.opaque_secret`.

Each row reads a builder's syntax tree, so a comment or an RBAC rule's `resources` list never
matches. The rendered-fleet checks read a builder's output and catch a wrong object. These
rows catch a hand-written copy that matches the shared shape today and drifts later.
"""

import ast
import re
from collections.abc import Iterator

from _row_table import Census, Subject, tracked

_WORKLOAD = "scripts/renderer/builders/workload.py"
_RBAC = "scripts/renderer/builders/rbac.py"
_CRON = "scripts/renderer/builders/cron.py"
_PAYLOAD = "scripts/renderer/builders/payload.py"


def _builders() -> list[str]:
    """Each role's builder, `digest_job.py`, and each library module but `workload.py`.

    `workload.py` owns the shapes the workload rows hold the rest to.
    """
    return [
        rel
        for rel in tracked(
            "k8s/roles/*/builder.py",
            "k8s/roles/*/builder_lib/*.py",
            "scripts/renderer/builders/*.py",
            "scripts/renderer/renderer_lib/digest_job.py",
        )
        if rel != _WORKLOAD
    ]


def _dicts(subject: Subject) -> Iterator[ast.Dict]:
    return (n for n in ast.walk(ast.parse(subject.text)) if isinstance(n, ast.Dict))


def _fields(node: ast.Dict) -> dict[str, ast.expr]:
    """The dict literal's string keys and their values; a `**` splat has no key."""
    return {
        k.value: v
        for k, v in zip(node.keys, node.values, strict=True)
        if isinstance(k, ast.Constant) and isinstance(k.value, str)
    }


def _callee(node: ast.AST) -> str | None:
    """`f` for a call `f(...)` or `mod.f(...)`, and None for anything else."""
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Name):
        return node.func.id
    return node.func.attr if isinstance(node.func, ast.Attribute) else None


def _calls(subject: Subject, name: str) -> int:
    tree = ast.parse(subject.text)
    return sum(_callee(n) == name for n in ast.walk(tree))


def _lsio_literals(subject: Subject) -> list[str]:
    return [
        f"line {d.lineno}: `{name.value}` written out instead of workload.lsio_env()"
        for d in _dicts(subject)
        if isinstance(name := _fields(d).get("name"), ast.Constant)
        and name.value in ("PUID", "PGID")
    ]


_LSIO = Census(
    name="builder-lsio-env-comes-from-workload",
    reason=(
        "The builder half of `lsio-env-is-the-macro`. A linuxserver.io image chowns its "
        "config to PUID:PGID and drops to that uid, so the PUID, PGID and TZ entries travel "
        "together and come from `workload.lsio_env(ctx)`. A copy is where one goes missing "
        "and the container runs as the image's default uid. TZ alone is never flagged."
    ),
    files=_builders,
    offence=_lsio_literals,
    count=lambda s: _calls(s, "lsio_env"),
    red=(
        Subject(
            "builder.py",
            'ENV = [{"name": "PUID", "value": "1000"}, {"name": "TZ", "value": "UTC"}]\n',
        ),
        Subject("builder.py", 'env = [{"value": ctx["pgid"], "name": "PGID"}]\n'),
    ),
    green=(
        Subject("builder.py", 'env = [*workload.lsio_env(ctx), {"name": "TZ"}]\n'),
        Subject("builder.py", "# Run as PUID, not root.\nx = 1\n"),
    ),
    min_matches=5,
    must_find=frozenset(
        {"k8s/roles/code-server/builder.py", "k8s/roles/freshrss/builder.py"}
    ),
)


def _is_root(context: ast.Dict) -> bool:
    uid = _fields(context).get("runAsUser")
    return isinstance(uid, ast.Constant) and uid.value == 0


def _security_literals(subject: Subject) -> list[str]:
    return [
        f"line {context.lineno}: securityContext written out instead of "
        "workload.hardened_security_context()"
        for d in _dicts(subject)
        if isinstance(context := _fields(d).get("securityContext"), ast.Dict)
        and "allowPrivilegeEscalation" in _fields(context)
        and not _is_root(context)
    ]


_ROOT_CONTEXT = """\
container = {
    "securityContext": {
        "runAsUser": 0,
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"], "add": ["CHOWN"]},
    },
}
"""

_SECURITY_CONTEXT = Census(
    name="builder-container-security-context-comes-from-workload",
    reason=(
        "`workload.hardened_security_context()` holds the `allowPrivilegeEscalation: false` "
        "+ `capabilities.drop: [ALL]` body the containers share, and a hand-written copy is "
        "where it drifts. A literal `securityContext` dict holding `allowPrivilegeEscalation` "
        "must set `runAsUser: 0`: the function refuses uid 0, so a root container writes its "
        "block out beside the reason it needs root. A context built in a variable is not read."
    ),
    files=_builders,
    offence=_security_literals,
    count=lambda s: _calls(s, "hardened_security_context"),
    red=(
        Subject(
            "builder.py",
            _ROOT_CONTEXT.replace('"runAsUser": 0', '"runAsNonRoot": True'),
        ),
        Subject("builder.py", _ROOT_CONTEXT.replace("0,", "1000,")),
    ),
    green=(
        Subject("builder.py", _ROOT_CONTEXT),
        Subject(
            "builder.py",
            'c = {"securityContext": workload.hardened_security_context(non_root=True)}\n',
        ),
        Subject("builder.py", 'c = {"securityContext": {"privileged": True}}\n'),
    ),
    min_matches=50,
    must_find=frozenset(
        {
            "k8s/roles/karma/builder.py",
            "k8s/roles/observability/builder_lib/metrics.py",
            "scripts/renderer/builders/servarr.py",
        }
    ),
)


def _resources_literals(subject: Subject) -> list[str]:
    return [
        f"line {resources.lineno}: `resources` written out instead of "
        "workload.container_resources()"
        for d in _dicts(subject)
        if "image" in _fields(d)
        and isinstance(resources := _fields(d).get("resources"), ast.Dict)
        and {"limits", "requests"} & _fields(resources).keys()
    ]


_RESOURCES = Census(
    name="builder-container-resources-come-from-workload",
    reason=(
        "`workload.container_resources()` writes "
        "limits and requests together, each quantity a string. A copy is where a request "
        "loses its limit and takes the namespace default. Only a container dict, one with an "
        "`image`, is read, so an RBAC rule's list and a PVC's storage request never match."
    ),
    files=_builders,
    offence=_resources_literals,
    count=lambda s: _calls(s, "container_resources"),
    red=(
        Subject(
            "builder.py",
            'c = {"image": i, "resources": {"limits": {"memory": "64Mi"}, "requests": {}}}\n',
        ),
        Subject(
            "builder.py",
            'c = {"image": i, "resources": {"requests": {"cpu": "10m"}}}\n',
        ),
    ),
    green=(
        Subject(
            "builder.py",
            'c = {"resources": workload.container_resources("1", "1Gi", "1m", "1Mi")}\n',
        ),
        Subject("builder.py", 'rule = {"apiGroups": [""], "resources": ["pods"]}\n'),
        Subject("builder.py", 'c = {"image": i, "resources": resources}\n'),
        Subject(
            "builder.py",
            'pvc = {"spec": {"resources": {"requests": {"storage": "1Gi"}}}}\n',
        ),
    ),
    allow={
        "scripts/renderer/builders/servarr.py": (
            "the exportarr sidecar writes requests before limits; container_resources() "
            "writes the reverse, and the swap would move the raw-byte digest of every *arr "
            "role for no change in any object"
        ),
    },
    min_matches=60,
    must_find=frozenset(
        {"k8s/roles/karma/builder.py", "scripts/renderer/builders/crowdsec.py"}
    ),
)

_SPEC_OWNED = frozenset({"revisionHistoryLimit", "strategy"})
_POD_OWNED = frozenset(
    {
        "enableServiceLinks",
        "automountServiceAccountToken",
        "priorityClassName",
        "serviceAccountName",
    }
)
_POD_SECURITY_OWNED = frozenset({"runAsUser", "runAsGroup", "fsGroup", "runAsNonRoot"})


def _assigned_calls(tree: ast.Module) -> dict[str, str]:
    """Each name a module binds once to a call, mapped to the function it calls."""
    return {
        node.targets[0].id: callee
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and (callee := _callee(node.value))
    }


def _splats(node: ast.Dict, assigned: dict[str, str]) -> set[str]:
    """The function each `**` splat of the dict literal calls, through a name it is bound to."""
    names = set()
    for key, value in zip(node.keys, node.values, strict=True):
        if key is not None:
            continue
        if isinstance(value, ast.Name) and value.id in assigned:
            names.add(assigned[value.id])
        elif callee := _callee(value):
            names.add(callee)
    return names


def _calls_shell(node: ast.Dict, assigned: dict[str, str], shell: str) -> bool:
    """Whether a `**` splat calls `shell`, or True when a splat's source cannot be read."""
    splats = [v for k, v in zip(node.keys, node.values, strict=True) if k is None]
    unread = any(
        not _callee(v) and not (isinstance(v, ast.Name) and v.id in assigned)
        for v in splats
    )
    return unread or any(name.endswith(shell) for name in _splats(node, assigned))


# Each Deployment `workload.deployment` cannot write, and what it carries that the shape does not.
_OWN_FRAMES = {
    "k8s/roles/coredns/builder.py": "its own object labels",
    "k8s/roles/jellyfin/builder.py": "an annotation on the Deployment",
    "k8s/roles/pihole/builder.py": "one selector over both instances, and a pod label for each",
    "k8s/roles/traefik/builder_lib/deployment.py": "annotations on the pod template",
}


def _workload_frames(
    tree: ast.Module,
) -> Iterator[tuple[ast.Dict | ast.Call, str, ast.expr | None, ast.expr | None]]:
    """Each workload a builder writes: its node, its kind, its `spec` and its pod `spec`."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and ast.unparse(node.func) == "workload.deployment"
        ):
            _, _, spec, pod = node.args
            yield node, "Deployment", spec, pod
        if isinstance(node, ast.Dict):
            fields = _fields(node)
            kind = fields.get("kind")
            if isinstance(kind, ast.Constant) and kind.value in (
                "Deployment",
                "DaemonSet",
            ):
                spec = fields.get("spec")
                template = (
                    _fields(spec).get("template")
                    if isinstance(spec, ast.Dict)
                    else None
                )
                pod = (
                    _fields(template).get("spec")
                    if isinstance(template, ast.Dict)
                    else None
                )
                yield node, str(kind.value), spec, pod


def _shell_offences(subject: Subject) -> list[str]:
    tree = ast.parse(subject.text)
    assigned = _assigned_calls(tree)
    offences = []
    for node, kind, spec, pod in _workload_frames(tree):
        label = f"line {node.lineno}: {kind}"
        if kind == "Deployment":
            if isinstance(node, ast.Dict) and subject.rel not in _OWN_FRAMES:
                offences.append(
                    f"{label}: written out instead of workload.deployment()"
                )
            if isinstance(spec, ast.Dict):
                if not _calls_shell(spec, assigned, "spec_shell"):
                    offences.append(f"{label}: no workload.spec_shell() splat")
                offences += [
                    f"{label}: `{key}` written out instead of workload.spec_shell()"
                    for key in sorted(_SPEC_OWNED & _fields(spec).keys())
                ]
        if not isinstance(pod, ast.Dict):
            continue
        if not _calls_shell(pod, assigned, "pod_shell"):
            offences.append(f"{label}: no workload.pod_shell() splat")
        security = _fields(pod).get("securityContext")
        owned = _POD_OWNED & _fields(pod).keys()
        if isinstance(security, ast.Dict):
            owned |= _POD_SECURITY_OWNED & _fields(security).keys()
        offences += [
            f"{label}: `{key}` written out instead of workload.pod_shell()"
            for key in sorted(owned)
        ]
    return offences


_SHELL_CLEAN = """\
def deployment(ctx):
    shell = _pod_shell(ctx)
    return workload.deployment(
        ctx,
        "x",
        {**workload.spec_shell("Recreate"), "replicas": 1},
        {**shell, "securityContext": {"sysctls": []}, "containers": []},
    )


def _pod_shell(ctx):
    return workload.pod_shell("homelab-best-effort")
"""

_SHELL_OWN_FRAME = """\
d = {
    "kind": "Deployment",
    "spec": {
        **workload.spec_shell("Recreate"),
        "template": {"spec": {**workload.pod_shell("homelab-critical")}},
    },
}
"""

# revisionHistoryLimit is not owned for a DaemonSet, which has no ReplicaSets.
_SHELL_DAEMONSET = """\
d = {
    "kind": "DaemonSet",
    "spec": {
        "revisionHistoryLimit": 3,
        "template": {"spec": {**workload.pod_shell("homelab-best-effort")}},
    },
}
"""

_SHELL_JOB = """\
j = {
    "kind": "Job",
    "spec": {"template": {"spec": {"enableServiceLinks": False}}},
}
"""

_SHELL = Census(
    name="builder-workload-shell-comes-from-workload",
    reason=(
        "`workload.deployment` writes a Deployment's object, selector and pod labels, so a "
        "Deployment literal stands only in the files `_OWN_FRAMES` names. "
        "`workload.spec_shell` holds a Deployment's `revisionHistoryLimit` and `strategy`, and `workload.pod_shell` "
        "the pod fields every long-running workload shares: `enableServiceLinks`, "
        "`priorityClassName`, `serviceAccountName`, `automountServiceAccountToken` and the "
        "pod `securityContext` uid keys. A copy is where a field drifts. Each Deployment and "
        "DaemonSet splats `pod_shell`, a Deployment also splats `spec_shell`, "
        "and neither writes an owned key. A splat of a name bound to a call counts as that "
        "call. A splat of a parameter, or a pod spec held in a variable, is not read. Jobs and CronJobs are out of "
        "scope, as in the template row."
    ),
    files=_builders,
    offence=_shell_offences,
    count=lambda s: len(list(_workload_frames(ast.parse(s.text)))),
    red=(
        Subject(
            "builder.py", _SHELL_CLEAN.replace("**shell,", '"priorityClassName": "x",')
        ),
        Subject(
            "builder.py",
            _SHELL_CLEAN.replace(
                '**workload.spec_shell("Recreate"),', '"revisionHistoryLimit": 3,'
            ),
        ),
        Subject(
            "builder.py",
            _SHELL_CLEAN.replace('{"sysctls": []}', '{"fsGroup": 1000}'),
        ),
        Subject(
            "builder.py",
            _SHELL_DAEMONSET.replace('**workload.pod_shell("homelab-best-effort")', ""),
        ),
        Subject("builder.py", _SHELL_OWN_FRAME),
    ),
    green=(
        Subject("builder.py", _SHELL_CLEAN),
        Subject("builder.py", _SHELL_DAEMONSET),
        Subject("builder.py", _SHELL_JOB),
        Subject("k8s/roles/coredns/builder.py", _SHELL_OWN_FRAME),
    ),
    min_matches=50,
    must_find=frozenset(
        {
            "k8s/roles/airflow/builder.py",
            "k8s/roles/node-exporter/builder.py",
            "scripts/renderer/builders/servarr.py",
        }
    ),
)


def _rbac_writers() -> list[str]:
    """The builders but `rbac.py`, and the two kinds outside a role that write RBAC."""
    return [rel for rel in _builders() if rel != _RBAC] + tracked(
        "scripts/renderer/renderer_lib/soak.py",
        "scripts/renderer/renderer_lib/snapshot.py",
    )


def _rbac_literals(subject: Subject) -> list[str]:
    return [
        f"line {d.lineno}: a Role or binding written out instead of rbac.grant()"
        for d in _dicts(subject)
        if "roleRef" in (fields := _fields(d))
        or "metadata" in fields
        and isinstance(kind := fields.get("kind"), ast.Constant)
        and kind.value in ("Role", "ClusterRole")
    ]


_RBAC_GRANTS = Census(
    name="builder-role-and-binding-come-from-rbac-grant",
    reason=(
        "`rbac.grant` writes a Role or ClusterRole and the binding of the same name to one "
        "ServiceAccount. A hand-written pair is where `roleRef` and the subject drift from "
        "the role beside them."
    ),
    files=_rbac_writers,
    offence=_rbac_literals,
    count=lambda s: _calls(s, "grant"),
    red=(
        Subject(
            "builder.py", 'r = {"kind": "ClusterRole", "metadata": m, "rules": []}\n'
        ),
        Subject(
            "builder.py",
            'b = {"kind": f"{kind}Binding", "roleRef": ref, "subjects": [s]}\n',
        ),
    ),
    green=(
        Subject("builder.py", 'docs = rbac.grant("x", rules, ("x", namespace))\n'),
        Subject("builder.py", 'ref = {"kind": "Role", "name": "x"}\n'),
    ),
    allow={
        "k8s/roles/cluster-base/builder.py": (
            "one binding's role is the built-in `view`, which no Role here defines"
        ),
        "k8s/roles/coredns/builder.py": (
            "the objects keep upstream's labels and names, which differ between the pair"
        ),
        "k8s/roles/headlamp/builder.py": (
            "each binding names the OIDC Group, and `grant` binds a ServiceAccount"
        ),
        "k8s/roles/traefik/builder_lib/rbac.py": (
            "each Role carries the prune label, and one ClusterRole serves many namespaces"
        ),
    },
    min_matches=20,
    must_find=frozenset(
        {"k8s/roles/homepage/builder.py", "scripts/renderer/renderer_lib/soak.py"}
    ),
)


def _cronjob_literals(subject: Subject) -> list[str]:
    return [
        f"line {d.lineno}: a CronJob written out instead of cron.cron_job()"
        for d in _dicts(subject)
        if "metadata" in (fields := _fields(d))
        and isinstance(kind := fields.get("kind"), ast.Constant)
        and kind.value == "CronJob"
    ]


_CRONJOBS = Census(
    name="builder-cronjob-comes-from-cron-job",
    reason=(
        "`cron.cron_job` writes `concurrencyPolicy: Forbid`, the history limits, the Job's "
        "deadline and TTL and the pod's shared fields. A hand-written CronJob is where one "
        "of them goes missing."
    ),
    files=lambda: [rel for rel in _builders() if rel != _CRON],
    offence=_cronjob_literals,
    count=lambda s: _calls(s, "cron_job"),
    red=(Subject("builder.py", 'c = {"kind": "CronJob", "metadata": m, "spec": s}\n'),),
    green=(
        Subject("builder.py", 'c = cron_job("x", ns, "@daily", pod, deadline=60)\n'),
        Subject("builder.py", 'ref = {"kind": "CronJob", "name": "x"}\n'),
    ),
    min_matches=8,
    must_find=frozenset({"k8s/roles/n8n/builder.py", "k8s/roles/zot/builder.py"}),
)


def _secret_literals(subject: Subject) -> list[str]:
    offences = []
    for d in _dicts(subject):
        fields = _fields(d)
        if (
            isinstance(kind := fields.get("type"), ast.Constant)
            and kind.value == "Opaque"
        ):
            offences.append(
                f"line {d.lineno}: a Secret written out instead of payload.opaque_secret()"
            )
        if isinstance(fields.get("secretKeyRef"), ast.Dict):
            offences.append(
                f"line {d.lineno}: a secretKeyRef written out instead of workload.secret_env()"
            )
    return offences


_LIMIT_VAR = re.compile(r"^\w+_(?:cpu|mem|memory)_(?:limit|request)(?:_mib)?:", re.M)


_LIMITS_IN_PLACE = Census(
    name="container-limits-live-in-the-builder",
    reason=(
        "A container's CPU and memory go in its builder's `container_resources()` call, or in "
        "a constant beside it. A default that one builder reads is a second place to look."
    ),
    files=lambda: tracked("k8s/roles/*/defaults/main.yml"),
    offence=lambda s: [
        f"`{m.group().rstrip(':')}` belongs in the builder"
        for m in _LIMIT_VAR.finditer(s.text)
    ],
    red=(
        Subject("defaults/main.yml", "x_k8s_mem_limit: 256Mi\n"),
        Subject("defaults/main.yml", "x_mem_limit_mib: 512\n"),
    ),
    green=(Subject("defaults/main.yml", "x_k8s_redis_maxmemory: 96mb\n"),),
    must_find=frozenset({"k8s/roles/sonarr/defaults/main.yml"}),
    allow={
        "k8s/roles/longhorn/defaults/main.yml": (
            "Longhorn creates its CSI pods itself, so no container here takes the numbers"
        ),
    },
)


_SECRETS = Census(
    name="builder-secrets-and-their-env-come-from-the-helpers",
    reason=(
        "`payload.opaque_secret` writes an Opaque Secret and `workload.secret_env` the env "
        "entry that reads one key of it, so a Secret's shape has one home."
    ),
    files=lambda: [rel for rel in _builders() if rel != _PAYLOAD],
    offence=_secret_literals,
    count=lambda s: _calls(s, "opaque_secret") + _calls(s, "secret_env"),
    red=(
        Subject("builder.py", 's = {"kind": "Secret", "type": "Opaque"}\n'),
        Subject("builder.py", 'v = {"secretKeyRef": {"name": "x", "key": "y"}}\n'),
    ),
    green=(
        Subject("builder.py", 's = opaque_secret(ctx, "x", {"k": ctx["v"]})\n'),
        Subject("builder.py", 's = {"kind": "Secret", "type": TOKEN_TYPE}\n'),
    ),
    min_matches=30,
    must_find=frozenset(
        {"k8s/roles/homepage/builder.py", "k8s/roles/authelia/builder.py"}
    ),
    allow={
        "scripts/renderer/builders/role.py": "payload.py imports it, so it cannot import back",
    },
)

BUILDER_SHAPE_ROWS = (
    _LSIO,
    _SECURITY_CONTEXT,
    _RESOURCES,
    _LIMITS_IN_PLACE,
    _SHELL,
    _RBAC_GRANTS,
    _CRONJOBS,
    _SECRETS,
)
