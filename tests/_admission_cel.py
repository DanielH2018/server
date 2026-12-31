"""Evaluate a ValidatingAdmissionPolicy's CEL against one request, as the API server does.

`verdicts` evaluates the policy's match conditions, then its variables in order, then each
validation, with `request`, `object`, `oldObject`, `params` and `variables` bound as the API server
binds them. The evaluator is cel-rust (`common-expression-language`), not the API server's cel-go, so
a policy keeps to the subset both evaluate alike: `has`, `all`, `in`, `startsWith`, `==`, `>=`,
`int` of a string, list `+` and the ternary operator.

cel-rust reads plain dicts and type-checks nothing against the OpenAPI schema. It evaluates a
comparison with a value of the wrong type to false, so only a case whose verdict turns on that
comparison finds the mistake. The `every-admission-policy-is-evaluated-by-a-test` row in
`tests/k8s/rendered_properties/_security_property_rows.py` requires such cases of each policy.
"""

import contextlib
import copy

import cel


def verdicts(
    policy: dict,
    request: dict,
    obj: dict | None,
    old_object: dict | None,
    params: dict | None = None,
) -> dict[str, bool]:
    """Each validation's message mapped to its result; empty when a match condition is false.

    A variable whose expression errors is left unbound, as the API server binds variables
    lazily: a validation that then reads it raises, and one that short-circuits past it does
    not. A validation that errors raises too, because `failurePolicy: Fail` would refuse the
    request for a reason the test should name.
    """
    spec = policy["spec"]
    context = {
        "request": request,
        "object": obj,
        "oldObject": old_object,
        "params": params,
    }
    for condition in spec.get("matchConditions", []):
        if cel.evaluate(condition["expression"], context) is not True:
            return {}
    variables: dict = {}
    for variable in spec.get("variables", []):
        with contextlib.suppress(Exception):
            variables[variable["name"]] = cel.evaluate(
                variable["expression"], {**context, "variables": variables}
            )
    context["variables"] = variables
    results = {}
    for validation in spec["validations"]:
        result = cel.evaluate(validation["expression"], context)
        assert isinstance(result, bool), (validation["expression"], result)
        results[validation["message"]] = result
    return results


def negated(policy: dict) -> dict:
    """The policy with every validation wrapped in `!( … )`, the red half of an admitted case."""
    flipped = copy.deepcopy(policy)
    for validation in flipped["spec"]["validations"]:
        validation["expression"] = f"!({validation['expression']})"
    return flipped
