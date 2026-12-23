"""`alert_conventions.rule_shape` over rules built from one template.

Two copies of a rule for different services and jobs share a shape, whatever the names are. Both
copies are built from the template, because a finished rule whose label alone changes still holds
the old service name in its expression.

Run: uv run pytest scripts/validate/tests/alerts/test_rule_shape_properties.py
"""

from hypothesis import assume, given
from hypothesis import strategies as st

from validate import alert_conventions

# Upper case, so no drawn name occurs in the template's own text.
NAMES = st.from_regex(r"[A-Z]{3,8}(-[A-Z]{3,8})?", fullmatch=True)


@st.composite
def subjects(draw):
    """A service and two different jobs, none of which holds the service's name."""
    service, first, second = draw(st.tuples(NAMES, NAMES, NAMES))
    assume(first != second and service not in first and service not in second)
    return service, first, second


def _rule(subject, second_operator="=~", space=" ", threshold=0):
    service, first, second = subject
    return {
        "alert": "Down",
        "expr": f'up{{job="{first}", origin="{service}"}}{space}== {threshold}{space}unless on () '
        f'{service}_up{{job{second_operator}"{second}"}} or up{{job="{first}"}} == 2',
        "for": "10m",
        "labels": {"severity": "warning", "service": service},
    }


@given(subjects(), subjects(), st.sampled_from([" ", "\n", "\n    "]))
def test_copies_of_one_rule_for_two_services_share_a_shape(one, other, space):
    assert alert_conventions.rule_shape(_rule(one)) == alert_conventions.rule_shape(
        _rule(other, second_operator="=", space=space)
    )


@given(subjects(), subjects())
def test_a_copy_that_reads_one_job_twice_has_another_shape(one, other):
    service, first, _second = other
    assert alert_conventions.rule_shape(_rule(one)) != alert_conventions.rule_shape(
        _rule((service, first, first))
    )


@given(subjects(), subjects())
def test_a_copy_with_another_threshold_has_another_shape(one, other):
    assert alert_conventions.rule_shape(_rule(one)) != alert_conventions.rule_shape(
        _rule(other, threshold=1)
    )


@given(subjects(), subjects())
def test_a_negative_job_matcher_stays_in_the_shape(one, other):
    assume(one[2] != other[2])
    assert alert_conventions.rule_shape(
        _rule(one, second_operator="!~")
    ) != alert_conventions.rule_shape(_rule(other, second_operator="!~"))
