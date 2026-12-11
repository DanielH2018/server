"""Four census rows that hold a Python builder to the shared shapes in `renderer.builders.workload`.

They are the builder halves of the template rows in `_template_macro_rows.py` and of the
`lsio-env-is-the-macro` and container-resources rows in `test_census_rows_roles.py`. A row
reads each builder's syntax tree, so a comment or an RBAC rule's `resources` list never
matches. The rendered-fleet checks read a builder's output and catch a wrong object. These
rows catch a hand-written copy that matches the shared shape today and drifts later.
"""

import ast
from collections.abc import Iterator

from _row_table import Census, Subject, tracked

_WORKLOAD = "scripts/renderer/builders/workload.py"


def _builders() -> list[str]:
    """Each role's builder, `digest_job.py`, and each library module but `workload.py`.

    `workload.py` owns the shapes the rows hold the rest to.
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


# ── A builder's LSIO env comes from workload.lsio_env ────────────────────────────────────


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

# ── A builder's container securityContext comes from workload.hardened_security_context ──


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
        "The builder half of `container-security-context-comes-from-the-macro`. "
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

# ── A builder's container resources come from workload.container_resources ─────────────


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
        "The builder half of `pod-container-resources-is-the-macro` and "
        "`cronjob-container-resources-is-the-macro`. `workload.container_resources()` writes "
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
        "scripts/renderer/renderer_lib/digest_job.py": (
            "the digest-named Job sets a memory limit and no CPU limit, a shape "
            "container_resources() does not write"
        ),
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

# ── A builder's Deployment and DaemonSet shell comes from workload.spec_shell/pod_shell ──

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


def _shell_offences(subject: Subject) -> list[str]:
    tree = ast.parse(subject.text)
    assigned = _assigned_calls(tree)
    offences = []
    for d in (n for n in ast.walk(tree) if isinstance(n, ast.Dict)):
        fields = _fields(d)
        kind = fields.get("kind")
        if not (
            isinstance(kind, ast.Constant) and kind.value in ("Deployment", "DaemonSet")
        ):
            continue
        label = f"line {d.lineno}: {kind.value}"
        if not isinstance(spec := fields.get("spec"), ast.Dict):
            continue
        if kind.value == "Deployment":
            if not _calls_shell(spec, assigned, "spec_shell"):
                offences.append(f"{label}: no workload.spec_shell() splat")
            offences += [
                f"{label}: `{key}` written out instead of workload.spec_shell()"
                for key in sorted(_SPEC_OWNED & _fields(spec).keys())
            ]
        template = _fields(spec).get("template")
        pod = _fields(template).get("spec") if isinstance(template, ast.Dict) else None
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
    return {
        "kind": "Deployment",
        "spec": {
            **workload.spec_shell("Recreate"),
            "template": {
                "spec": {
                    **shell,
                    "securityContext": {"sysctls": []},
                    "containers": [],
                },
            },
        },
    }


def _pod_shell(ctx):
    return workload.pod_shell("homelab-best-effort")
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
        "The builder half of `workload-shell-comes-from-the-macros`. `workload.spec_shell` "
        "holds a Deployment's `revisionHistoryLimit` and `strategy`, and `workload.pod_shell` "
        "the pod fields every long-running workload shares: `enableServiceLinks`, "
        "`priorityClassName`, `serviceAccountName`, `automountServiceAccountToken` and the "
        "pod `securityContext` uid keys. A copy is where a field drifts. Each Deployment and "
        "DaemonSet dict literal splats `pod_shell`, a Deployment also splats `spec_shell`, "
        "and neither writes an owned key. A splat of a name bound to a call counts as that "
        "call. A splat of a parameter, or a pod spec held in a variable, is not read. Jobs and CronJobs are out of "
        "scope, as in the template row."
    ),
    files=_builders,
    offence=_shell_offences,
    count=lambda s: sum(
        isinstance(kind := _fields(d).get("kind"), ast.Constant)
        and kind.value in ("Deployment", "DaemonSet")
        for d in _dicts(s)
    ),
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
    ),
    green=(
        Subject("builder.py", _SHELL_CLEAN),
        Subject("builder.py", _SHELL_DAEMONSET),
        Subject("builder.py", _SHELL_JOB),
    ),
    min_matches=30,
    must_find=frozenset(
        {
            "k8s/roles/airflow/builder.py",
            "k8s/roles/gpu-exporter/builder.py",
            "scripts/renderer/builders/servarr.py",
        }
    ),
)

BUILDER_SHAPE_ROWS = (_LSIO, _SECURITY_CONTEXT, _RESOURCES, _SHELL)
