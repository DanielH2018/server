"""`crowdsec-start.sh` fetches the newest rules and joins the Central API, each on its own.

The script runs with its fixed paths moved under a temporary directory, and with stubs for
`cscli`, `yq`, `/docker_start.sh` and `crowdsec`. A stub call fails while a file of its name
sits in `down/`. The stub `crowdsec` prints the rules and the credentials it loads at its start
and at each reload.

Run: uv run pytest tests/services/crowdsec/test_crowdsec_start_goes_online.py
"""

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from _container_script import running, wait_until
from _helpers import REPO
from lib.proc_testing import fake_bin

SCRIPT = REPO / "k8s/roles/crowdsec/files/crowdsec-start.sh"
LOKI_RULES = REPO / "k8s/roles/loki-homelab/files/rules/homelab-logs.yaml"

CSCLI = """#!/bin/bash
shift 2
echo "cscli $*" >>ROOT/calls
[ ! -e "ROOT/slow" ] || sleep 1.2
[ ! -e "ROOT/down/$1-$2" ] || exit 1
case "$1 $2" in
"hub update") echo newest >ROOT/etc/crowdsec/hub/.index.json ;;
"collections install")
  [ ! -L ROOT/etc/crowdsec/collections/old.yaml ] || { echo tainted; exit 1; }
  cp ROOT/etc/crowdsec/hub/.index.json ROOT/etc/crowdsec/hub/rules
  ln -s ROOT/etc/crowdsec/hub/rules ROOT/etc/crowdsec/collections/rules.yaml ;;
"capi register") echo registered >"$4" ;;
esac
"""
# Installs what is missing from the index it finds, as upstream's own entrypoint does.
DOCKER_START = """
[ -L ROOT/etc/crowdsec/collections/rules.yaml ] || cscli -c x collections install $COLLECTIONS
exec ROOT/bin/crowdsec
"""
CROWDSEC = """#!/bin/bash
load() {
  echo "$1 rules=$(cat ROOT/etc/crowdsec/collections/rules.yaml)" \\
    "capi=$(cat ROOT/etc/crowdsec/online_api_credentials.yaml)"
}
trap 'load reloaded' HUP
load started
while true; do sleep 0.05; done
"""


class Container:
    """The script's moved root, and what it and the stub `crowdsec` printed."""

    def __init__(self, root: Path, edit: Callable[[str], str] = lambda text: text):
        self.root = root
        baked = root / "staging/etc/crowdsec"
        for directory in (baked / "hub", baked / "collections", root / "down"):
            directory.mkdir(parents=True)
        (root / "staging/var/lib/crowdsec/data").mkdir(parents=True)
        (root / "staging/var/lib/crowdsec/data/geo.mmdb").write_text("")
        (root / "var/lib/crowdsec/data").mkdir(parents=True)
        (root / "etc/crowdsec").mkdir(parents=True)
        (root / "tmp").mkdir()
        for name in ("config", "online_api_credentials", "local_api_credentials"):
            (baked / f"{name}.yaml").write_text("")
        (baked / "hub/.index.json").write_text("baked\n")
        stubs = {"cscli": CSCLI, "crowdsec": CROWDSEC, "yq": "exit 0\n"}
        stubs["docker_start.sh"] = DOCKER_START
        moved_stubs = {k: text.replace("ROOT", str(root)) for k, text in stubs.items()}
        fake_bin(root / "bin", **moved_stubs)
        moved, count = re.subn(
            r"(?<![\w.])/(staging|etc/crowdsec|var/lib/crowdsec|tmp)\b",
            rf"{root}/\1",
            SCRIPT.read_text(),
        )
        assert count > 10
        for old, new in {
            "/bin/bash /docker_start.sh": f"/bin/bash {root}/bin/docker_start.sh",
            "sleep 60": "sleep 0.2",
        }.items():
            assert old in moved
            moved = moved.replace(old, new)
        self.script = root / "start.sh"
        self.script.write_text(edit(moved))
        self.out = root / "out"

    def fail(self, *calls: str) -> None:
        for call in calls:
            (self.root / "down" / call).write_text("")

    def recover(self, call: str) -> None:
        (self.root / "down" / call).unlink()

    @contextmanager
    def started(self, **env: str) -> Iterator[None]:
        settings = {"PATH": f"{self.root}/bin:/usr/bin:/bin", "COLLECTIONS": "a/b"}
        assignments = [f"{k}={v}" for k, v in (settings | env).items()]
        command = ["/usr/bin/env", *assignments, "/bin/bash", str(self.script)]
        with running(command, self.out):
            yield

    def says(self, text: str) -> None:
        wait_until(lambda: text in self.out.read_text(), f"{text!r} is printed")

    def calls(self) -> list[str]:
        return (self.root / "calls").read_text().splitlines()


@pytest.fixture
def container(tmp_path) -> Container:
    return Container(tmp_path)


def test_an_online_start_runs_the_newest_rules_joined_and_tries_nothing_again(
    container,
):
    with container.started():
        container.says("started rules=newest capi=registered")
        done = len(container.calls())
        time.sleep(1)
        assert len(container.calls()) == done


def test_an_offline_start_runs_the_baked_rules_and_reloads_once_online(container):
    container.fail("hub-update", "capi-register")
    with container.started():
        container.says("started rules=baked capi=\n")
        container.says("crowdsec_start: still missing: rules central-api")
        container.recover("hub-update")
        container.recover("capi-register")
        container.says("reloaded rules=newest capi=registered")


def test_the_newest_rules_load_while_the_central_api_still_refuses(container):
    container.fail("hub-update", "capi-register")
    with container.started():
        container.says("missing: rules central-api")
        container.recover("hub-update")
        container.says("reloaded rules=newest capi=\n")
        container.says("crowdsec_start: still missing: central-api")
        updates = container.calls().count("cscli hub update --with-content")
        time.sleep(1)
        assert container.calls().count("cscli hub update --with-content") == updates


def test_the_engine_joins_the_central_api_while_the_hub_still_fails(container):
    container.fail("hub-upgrade", "capi-register")
    with container.started():
        container.says("started rules=baked capi=\n")
        container.recover("capi-register")
        container.says("reloaded rules=baked capi=registered")
        container.says("crowdsec_start: still missing: rules")


def test_a_joined_engine_restarted_offline_starts_without_its_credentials(container):
    """CrowdSec exits when it holds credentials and cannot log in with them."""
    with container.started():
        container.says("started rules=newest capi=registered")
    container.fail("capi-status")
    with container.started():
        container.says("started rules=newest capi=\n")
        container.recover("capi-status")
        container.says("reloaded rules=newest capi=registered")
    assert sum(c.startswith("cscli capi register") for c in container.calls()) == 1


def test_a_log_reader_never_calls_the_central_api(container):
    with container.started(DISABLE_LOCAL_API="true"):
        container.says("started rules=newest capi=\n")
        assert not any(c.startswith("cscli capi") for c in container.calls())


def test_the_links_an_older_index_installed_are_replaced(container):
    old = container.root / "staging/etc/crowdsec/hub/old"
    old.write_text("")
    installed = container.root / "etc/crowdsec/collections"
    installed.mkdir()
    (installed / "old.yaml").symlink_to(old)
    with container.started():
        container.says("started rules=newest")


def test_the_downloads_share_one_deadline(tmp_path):
    """Each download is within the limit, and together they are past it."""

    def two_seconds(text: str) -> str:
        assert text.count("\ngo_online 30 120\n") == 1
        return text.replace("\ngo_online 30 120\n", "\ngo_online 2 3\n")

    container = Container(tmp_path, two_seconds)
    (tmp_path / "slow").write_text("")
    with container.started(DISABLE_LOCAL_API="true"):
        container.says("starting on the rules it holds, missing: rules")


def test_the_alert_matches_the_line_a_failed_retry_prints(container):
    alert = LOKI_RULES.read_text().partition("alert: CrowdsecRefreshFailing\n")[2]
    [line] = re.findall(r'\|= "([^"]+)"', alert.partition("- alert:")[0])
    container.fail("hub-update")
    with container.started():
        container.says(line)
