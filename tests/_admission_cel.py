"""Evaluate a ValidatingAdmissionPolicy's CEL against one request, as the API server does.

`verdicts` evaluates the policy's match conditions, then its variables in order, then each
validation, with `request`, `object`, `oldObject` and `variables` bound as the API server binds
them. The evaluator is cel-rust (`common-expression-language`), not the API server's cel-go, so
a policy keeps to the subset both evaluate alike: `has`, `all`, `in`, `startsWith`, `==`, list
`+` and the ternary operator.

cel-rust reads plain dicts and type-checks nothing against the OpenAPI schema, so a wrong-typed
comparison can still pass here. `scripts/validate/validate_lib/policy_cel_types.py` catches one
on an `object` field, and `scripts/validate/cluster_dry_run.py`'s server dry run catches one on a
`request` field.
"""

import contextlib
import copy

import cel


def verdicts(
    policy: dict, request: dict, obj: dict | None, old_object: dict | None
) -> dict[str, bool]:
    """Each validation's message mapped to its result; empty when a match condition is false.

    A variable whose expression errors is left unbound, as the API server binds variables
    lazily: a validation that then reads it raises, and one that short-circuits past it does
    not. A validation that errors raises too, because `failurePolicy: Fail` would refuse the
    request for a reason the test should name.
    """
    spec = policy["spec"]
    context = {"request": request, "object": obj, "oldObject": old_object}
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
