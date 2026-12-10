"""`policy_type_errors` flags a wrong-typed `object` comparison that a dry-run create accepts."""

import copy

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object

from validate.validate_lib.policy_cel_types import policy_type_errors

DRIVER_CHECK = "object.spec.csi.driver == 'driver.longhorn.io'"


def _deployment_policy(*expressions: str) -> dict:
    return {
        "apiVersion": "admissionregistration.k8s.io/v1",
        "kind": "ValidatingAdmissionPolicy",
        "metadata": {"name": "fixture"},
        "spec": {
            "matchConstraints": {
                "resourceRules": [
                    {
                        "apiGroups": ["apps"],
                        "apiVersions": ["v1"],
                        "resources": ["deployments"],
                        "operations": ["CREATE"],
                    }
                ]
            },
            "validations": [{"expression": e, "message": e} for e in expressions],
        },
    }


def _drill_policy() -> dict:
    docs = [
        as_object(d, "admission-policy.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("longhorn-restore-drill", "admission-policy.yaml.j2")
        )
        if d
    ]
    (policy,) = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicy"]
    return policy


def test_a_string_compared_with_an_int_field_is_flagged() -> None:
    (error,) = policy_type_errors(_deployment_policy('object.spec.replicas == "3"'))
    assert error.startswith(
        "validations[0] on apps/v1/deployments: `==` compares int with string"
    )


def test_the_same_comparison_with_an_int_is_clean() -> None:
    assert policy_type_errors(_deployment_policy("object.spec.replicas == 3")) == []


def test_a_wrong_type_reached_through_a_list_and_a_variable_is_flagged() -> None:
    policy = _deployment_policy(
        "variables.names.all(n, n == 1)",
        "object.spec.template.spec.containers.exists(c, c.ports.exists(p, p.containerPort == '80'))",
    )
    policy["spec"]["variables"] = [
        {
            "name": "names",
            "expression": "object.spec.template.spec.containers.map(c, c.name)",
        }
    ]
    errors = policy_type_errors(policy)
    assert [e.split(":")[0] for e in errors] == [
        "validations[0] on apps/v1/deployments",
        "validations[1] on apps/v1/deployments",
    ]
    assert "compares string with int" in errors[0]
    assert "compares int with string" in errors[1]


def test_a_field_no_concrete_type_describes_is_clean() -> None:
    assert (
        policy_type_errors(
            _deployment_policy(
                "object.spec.strategy.rollingUpdate.maxSurge == 1",
                "object.spec.noSuchField == 'x'",
                "request.operation == 3",
            )
        )
        == []
    )


def test_optional_selects_and_literal_entries_are_clean() -> None:
    assert (
        policy_type_errors(
            _deployment_policy(
                "object.?spec.?replicas.orValue(1) == 3",
                "[?object.?spec.?paused].size() < 2 && {?'k': object.?metadata.?name}.size() < 2",
                "object.spec.template.spec.containers[?0].hasValue()",
            )
        )
        == []
    )


def test_an_expression_that_does_not_parse_is_flagged() -> None:
    (error,) = policy_type_errors(_deployment_policy("object.spec.replicas == "))
    assert "cannot parse" in error


def test_the_real_drill_policy_is_clean() -> None:
    assert policy_type_errors(_drill_policy()) == []


def test_the_real_drill_policy_with_a_wrong_typed_driver_is_flagged() -> None:
    policy = copy.deepcopy(_drill_policy())
    (validation,) = [
        v
        for v in policy["spec"]["validations"]
        if DRIVER_CHECK in " ".join(v["expression"].split())
    ]
    validation["expression"] = " ".join(validation["expression"].split()).replace(
        DRIVER_CHECK, "object.spec.csi.driver == 1"
    )
    errors = policy_type_errors(policy)
    assert errors and all("compares string with int" in e for e in errors)
    assert any(
        e.startswith("validations[") and "v1/persistentvolumes" in e for e in errors
    )
