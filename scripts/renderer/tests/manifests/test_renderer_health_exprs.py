"""H6.1b's two Kustomization keys in the renderer: `flux_health_check_exprs` and `flux_timeout`.

A role that sets them gets `spec.healthCheckExprs` and its own `spec.timeout` on `<tag>`, and a
role that sets neither renders neither. Each fixture role is a `defaults/main.yml` under
`tmp_path`, which `bundle_files` reads as `roles`. ADR-0025 records how the Plans' outcome
reaches `flux/system-upgrade`.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_health_exprs.py
"""

from _fixture_bundle import TIMEOUT, bundle, configmap, kustomizations

from lib.k8s_roles import role_defaults

WITH = """\
flux_timeout: 100m
flux_health_check_exprs:
  - apiVersion: example.io/v1
    kind: Widget
    inProgress: "status.version != spec.version"
    current: "status.version == spec.version"
"""


def _roles(tmp_path, **defaults: str):
    for tag, text in defaults.items():
        (tmp_path / tag / "defaults").mkdir(parents=True)
        (tmp_path / tag / "defaults" / "main.yml").write_text(text)
    return tmp_path


def test_a_role_with_both_keys_renders_them_and_a_role_without_renders_neither(
    tmp_path,
):
    roles = _roles(tmp_path, **{"with": WITH, "without": "x: 1\n"})
    directories = {"with": configmap(), "without": configmap()}
    docs = kustomizations(bundle(directories, ["with", "without"], roles=roles))
    spec = docs["with"]["spec"]
    assert spec["timeout"] == "100m"
    assert spec["healthCheckExprs"] == [
        {
            "apiVersion": "example.io/v1",
            "kind": "Widget",
            "inProgress": "status.version != spec.version",
            "current": "status.version == spec.version",
        }
    ]
    assert docs["without"]["spec"]["timeout"] == TIMEOUT
    assert "healthCheckExprs" not in docs["without"]["spec"]


def test_a_flux_timeout_wins_over_the_rollout_timeout(tmp_path):
    roles = _roles(tmp_path, **{"with": "flux_timeout: 9m\n"})
    (roles / "with" / "builder.py").write_text('ROLLOUT_TIMEOUT = "5m"\n')
    found, problems = role_defaults(["with"], roles)
    assert problems == [] and found["with"].timeout == "9m"


def test_a_malformed_key_is_a_problem_and_the_tag_is_left_out(tmp_path):
    roles = _roles(
        tmp_path,
        bad_timeout="flux_timeout: soon\n",
        bad_list="flux_health_check_exprs: nope\n",
        bad_item="flux_health_check_exprs:\n  - {apiVersion: a/v1, kind: K, current: x, extra: y}\n",
    )
    found, problems = role_defaults(["bad_timeout", "bad_list", "bad_item"], roles)
    assert found == {}
    assert len(problems) == 3


def test_an_expression_that_embeds_a_pin_is_refused(tmp_path):
    roles = _roles(
        tmp_path,
        pinned="""\
pin: v1.2.3
flux_health_check_exprs:
  - {apiVersion: a/v1, kind: K, current: "status.version == '{{ pin }}'"}
""",
    )
    found, [problem] = role_defaults(["pinned"], roles)
    assert found == {}
    assert "templates ['current']" in problem
