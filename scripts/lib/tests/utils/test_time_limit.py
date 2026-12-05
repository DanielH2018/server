import signal
import time

import pytest

from lib.time_limit import time_limit


def test_a_block_past_its_limit_raises_and_the_previous_handler_returns():
    before = signal.getsignal(signal.SIGALRM)
    with pytest.raises(TimeoutError, match="over 1s"), time_limit(1):
        time.sleep(30)
    assert signal.getsignal(signal.SIGALRM) is before
    assert signal.alarm(0) == 0


def test_a_block_inside_its_limit_returns_untouched():
    with time_limit(30):
        answer = 42
    assert answer == 42
    assert signal.alarm(0) == 0
