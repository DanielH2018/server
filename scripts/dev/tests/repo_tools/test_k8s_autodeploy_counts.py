import pytest

from dev import k8s_autodeploy_counts


def test_the_denylist_flag_parses_and_a_mistyped_one_is_refused():
    assert k8s_autodeploy_counts.parse_args(["--denylist"]).denylist
    with pytest.raises(SystemExit) as refused:
        k8s_autodeploy_counts.parse_args(["--denylst"])
    assert refused.value.code == 64
