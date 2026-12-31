#!/usr/bin/env python3
"""What one whole-tree run of the k8s family of `render_templates.py` must report.

`run()` validates every k8s role once, reading each role's render off the run's shared k8s render
(`_k8s_render.rendered_tags()`), and the guards below read different parts of that
single run: unresolved claimNames, schema failures, an
https route with no `tls:`, a NetworkPolicy on a Service's port, and the coverage tail naming
any object no schema checked.

The unit tests for the pieces `run()` calls live beside those pieces: `test_k8s_yaml.py`
and `test_k8s_context.py` under `scripts/lib/tests/`, and `test_k8s_schema.py`
and `test_k8s_net_rules.py` in this directory. What stays here is what needs the real tree.

Run: uv run pytest scripts/validate/tests/renders/test_render_k8s.py
"""

import contextlib
import io

import pytest

import _k8s_render
from lib.k8s_roles import role_dirs
from lib.repo_paths import K8S_ROLES, has_builder
from lib.tag_kinds import DEFERRED, PRECHECK, VERIFY
from renderer.renderer_lib import cluster
from renderer.shadow_diff import stub_vars
from validate.validate_lib import k8s_schema
from validate.render_lib import k8s as v


def _drop(_line: str) -> None:
    """The `[ok]` printer of a run without `-v`."""


class SharedRender:
    """A `render` for `run()` that reads each role off the run's shared k8s render.

    `_k8s_render` readers on the same leg build that render anyway, so `run()` renders
    nothing a second time. A tree that fails to render leaves no shared tags, and each role
    renders afresh, so `run()` still prints its own failure lines.

    Attributes:
        asked: Each role `run()` asked for, in order.
    """

    def __init__(self, tags: dict[str, cluster.RenderedTag]):
        self._tags = tags
        self.asked: list[str] = []

    def __call__(self, role: str, stubs: dict) -> cluster.RenderedTag:
        self.asked.append(role)
        if role in self._tags:
            return self._tags[role]
        return cluster.render_tag(role, stubs)


@pytest.fixture(scope="module")
def shared_render() -> SharedRender:
    tags = {}
    with contextlib.suppress(cluster.RenderError):
        tags = _k8s_render.rendered_tags()
    return SharedRender(tags)


@pytest.fixture(scope="module")
def real_tree(shared_render):
    """Run the family over the real tree ONCE per worker: (failures, stdout, stderr).

    A full run schema-checks every rendered object, which takes several seconds.
    The run is a pure function of the repo tree, so one capture of both streams serves every
    guard below.

    # DECIDED: redirect_stderr/redirect_stdout, not capsys. capsys is function-scoped and
    # pytest refuses to inject it into a module-scoped fixture.
    """
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        _checked, failures = v.run(_drop, render=shared_render)
    return failures, out.getvalue(), err.getvalue()


def test_real_tree_has_no_unresolved_claim_name(real_tree):
    # Every claimName across the real k8s roles must resolve against a rendered PVC; nothing else in
    # the tree checks this.
    failures, _out, err = real_tree
    assert failures == 0
    assert "matches no rendered PersistentVolumeClaim" not in err


def test_real_tree_passes_the_schema(real_tree):
    # Paired with run()'s own failure count so a new failure cannot hide behind a passing older
    # check.
    failures, _out, err = real_tree
    assert failures == 0
    assert "fails the v" not in err


def test_the_real_tree_has_no_netpol_port_mismatch(real_tree):
    _failures, _out, err = real_tree
    assert "is a Service's published port" not in err


_UNCOVERED = "matched neither the v"


def test_the_real_tree_leaves_no_object_unchecked(real_tree):
    """Coverage, enforced rather than observed.

    A kind that neither the vendored core schemas nor a vendored CRD defines makes the validator
    report the object as uncovered, and this fails.
    """
    failures, out, _err = real_tree
    assert failures == 0
    assert _UNCOVERED not in out, out[out.find(_UNCOVERED) - 80 :][:400]


def test_an_object_no_schema_covers_is_flagged(monkeypatch, tmp_path, shared_render):
    """The rejecting half of the test above: with no vendored CRDs, the tail must appear.

    `K8S_ROLES` is patched on `validate.validate_lib.k8s_schema`, the module that reads it.
    """
    monkeypatch.setattr(k8s_schema, "K8S_ROLES", tmp_path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        v.run(_drop, render=shared_render)
    out = buf.getvalue()
    assert _UNCOVERED in out
    assert "traefik.io/v1alpha1/IngressRoute" in out


def test_a_shared_tag_is_the_render_run_would_make():
    assert _k8s_render.rendered_tags()["traefik"] == cluster.render_tag(
        "traefik", stub_vars()
    )


def test_a_role_whose_manifests_come_from_a_builder_is_validated(
    real_tree, shared_render
):
    """Such a role has no top-level template, which is how `run()` finds every other role."""
    built = {d.name for d in role_dirs(K8S_ROLES) if has_builder(d)}
    assert "karma" in built
    assert built <= set(shared_render.asked)


def _run_with_render(render) -> tuple[int, str]:
    """`run()` over the real roles: (failures, stderr), with `render` as the renderer."""
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        _checked, failures = v.run(_drop, render=render)
    return failures, err.getvalue()


def test_a_tag_the_renderer_refuses_is_flagged():
    def refuse(tag, stubs):
        raise cluster.RenderError(f"{tag}: refused")

    failures, err = _run_with_render(refuse)
    assert failures
    assert "[FAIL] traefik: traefik: refused" in err


@pytest.mark.parametrize("kind", [None, DEFERRED, VERIFY, PRECHECK])
def test_invalid_yaml_in_any_rendered_directory_is_flagged(kind):
    bad = {"bad.yaml": "kind: [\n"}

    def render(tag, stubs):
        if kind is None:
            return cluster.RenderedTag(tag, bad)
        return cluster.RenderedTag(tag, {}, {kind: bad})

    failures, err = _run_with_render(render)
    assert failures
    assert "[FAIL] traefik/bad.yaml" in err


MISSPELLED = """\
apiVersion: apps/v1
kind: Deployment
metadata: {name: app}
spec:
  replica: 1
  selector: {matchLabels: {app: app}}
  template:
    metadata: {labels: {app: app}}
    spec: {containers: [{name: app, image: 'app:1'}]}
"""
NO_TLS = """\
apiVersion: traefik.io/v1alpha1
kind: IngressRoute
metadata: {name: app}
spec:
  entryPoints: [https]
  routes:
    - {match: Host(`app.example.com`), kind: Rule, services: [{name: app, port: 80}]}
"""
INT_WITH_STRING = """\
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata: {name: replicas}
spec:
  matchConstraints:
    resourceRules:
      - {apiGroups: [apps], apiVersions: [v1], resources: [deployments], operations: [CREATE]}
  validations:
    - {expression: 'object.spec.replicas == "3"', message: three}
"""

BROKEN_SCRIPT = """\
apiVersion: v1
kind: ConfigMap
metadata: {name: app}
data:
  run.sh: |
    #!/bin/sh
    echo $1
"""


@pytest.mark.parametrize(
    ("text", "message"),
    [
        pytest.param(MISSPELLED, "Deployment fails the v", id="misspelled-field"),
        pytest.param(NO_TLS, "spec.tls", id="https-route-without-tls"),
        pytest.param(
            "type: http\n---\n- Services: []\n",
            "renders 2 document(s) with no `kind`",
            id="app-config-with-no-kind",
        ),
        pytest.param(BROKEN_SCRIPT, "run.sh: shellcheck: ", id="unquoted-expansion"),
        pytest.param(
            INT_WITH_STRING,
            "ValidatingAdmissionPolicy replicas validations[0]",
            id="policy-comparing-int-with-string",
        ),
    ],
)
def test_a_document_the_cluster_would_refuse_or_ignore_fails_the_run(text, message):
    failures, err = _run_with_render(
        lambda tag, stubs: cluster.RenderedTag(tag, {"bad.yaml": text})
    )
    lines = [line for line in err.splitlines() if "[FAIL]" in line]
    assert failures == len(lines) > 0
    assert all("/bad.yaml: " in line and message in line for line in lines), lines[0]
