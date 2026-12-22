"""`tmp-quota check` flags each user whose kernel limit is not the cap or below it."""

import pytest
from tmp_quota import GIB, over_cap


def test_users_at_the_cap_are_clean():
    assert over_cap("/tmp", {"claude": 4 * GIB, "ubuntu": 4 * GIB}, 4) == []


@pytest.mark.parametrize("mount", ["/tmp", "/dev/shm"])
@pytest.mark.parametrize(("limit", "held"), [(12 * GIB, "12.00 GiB"), (0, "no limit")])
def test_a_user_the_kernel_lets_past_the_cap_is_flagged(mount, limit, held):
    assert over_cap(mount, {"claude": 4 * GIB, "ubuntu": limit}, 4) == [
        f"{mount} quota of ubuntu: {held}, over the 4 GiB cap"
    ]
