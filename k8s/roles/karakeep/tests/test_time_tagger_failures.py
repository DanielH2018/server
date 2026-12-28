"""A failed run of the tagger: its exit status, and what the rendered loop does with it.

Run: uv run pytest k8s/roles/karakeep/tests/test_time_tagger_failures.py
"""

import re
import sys
from pathlib import Path

from _tagger_render import tagger_container
from lib.proc_testing import fake_bin, run

ROLE = Path(__file__).resolve().parents[1]
SCRIPT = ROLE / "files" / "karakeep-time-tagger.py"
LOG_RULES = ROLE.parent / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"

# Every API call raises, as it does with a key karakeep refuses.
_DRIVER = """
import runpy, sys, types

for name, attr, value in (
    ("fire", "Fire", lambda f: None),
    ("tqdm", "tqdm", lambda it=None, **k: it),
    ("bs4", "BeautifulSoup", object),
):
    stub = types.ModuleType(name)
    setattr(stub, attr, value)
    sys.modules[name] = stub


class KarakeepAPI:
    def refuse(self, *args, **kwargs):
        raise RuntimeError("401 Unauthorized")

    get_all_lists = get_current_user_stats = refuse


api = types.ModuleType("karakeep_python_api")
api.KarakeepAPI = KarakeepAPI
sys.modules["karakeep_python_api"] = api

script = runpy.run_path(sys.argv[1], run_name="tagger")
script["main"](reset_all=True, cache_file=sys.argv[2])
"""


def test_a_run_that_cannot_fetch_exits_non_zero(tmp_path):
    done = run(
        [sys.executable, "-c", _DRIVER, str(SCRIPT), str(tmp_path / "bookmarks.temp")]
    )
    assert "Failed to get bookmark count" in done.stderr, done.stderr
    assert done.returncode == 1, done.stderr


def test_a_failed_run_retries_soon_without_a_restart_and_trips_the_log_alert(tmp_path):
    log = tmp_path / "calls"
    stubs = fake_bin(
        tmp_path / "bin",
        # The first run fails and the second succeeds.
        python=f"test -e {log} && exit 0\nexit 1\n",
        touch=f"echo touch >> {log}\n",
        # The second sleep ends the endless loop.
        sleep=f'echo "sleep $1" >> {log}\n'
        f'test "$(grep -c sleep {log})" -lt 2 || kill "$PPID"\n',
    )
    done = run(tagger_container()["command"], stub_bin=stubs)

    # The stamp the liveness probe reads is written after the failed run too.
    assert log.read_text().split("\n")[:-1] == [
        "touch",
        "sleep 120",
        "touch",
        "sleep 3600",
    ]
    stamp_age_limit = re.search(
        r"st_mtime<(\d+)", tagger_container()["livenessProbe"]["exec"]["command"][-1]
    )
    assert stamp_age_limit and int(stamp_age_limit[1]) > 3600

    rule = LOG_RULES.read_text().split("- alert: WorkloadLogErrors", 1)[1]
    match = re.search(r'container!~"[^"]*"\} \|~ `([^`]+)` \[1h\]\)\) > (\d+)', rule)
    assert match, "WorkloadLogErrors no longer has the pattern and threshold this reads"
    pattern, threshold = match.groups()
    (line,) = done.stderr.splitlines()
    assert re.search(pattern, line), line
    # A run's own duration stretches the 120s cycle; the 1.4 leaves it 48s.
    assert 3600 / (120 * 1.4) > int(threshold)
