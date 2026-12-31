"""The daily check of the off-site etcd copies, run whole against a fake S3 answer.

`hosts/components/k3s-host-checks/templates/etcd-token-drift.sh.j2` takes three verdicts: the
cluster token, the listing of the off-site copies with restore gate 3, and the bucket lock. Each
is a check of its own. The rendered script runs under bash with the real check library; `curl`,
`k3s` and the checkout's interpreter are stubs, and every host path points under `tmp_path`. The
token verdict's own cases are in `test_k3s_cron_textfiles.py`.
"""

import hashlib
import re
import time
from email.utils import formatdate
from pathlib import Path

import _host_packages
import pytest
from _shell_render import render_shell_script
from deploy_tools.runbook_gates_lib import etcd_restore as gates
from lib.proc_testing import fake_bin, run, write_exec
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

CHECK_LIB = "/usr/lib/homelab/homelab-check-lib.sh"
REAL_CHECK_LIB = REPO / "hosts/components/check-lib/files/homelab-check-lib.sh"
TOKEN = "etcd-snapshot-offbox"
LISTING = "etcd-restore-drill-list-only"
LOCK = "etcd-snapshot-lock"
NEWEST = "offbox-daniel-box-1801.zip"
LOCKED = "<Code>ObjectLockedByBucketPolicy</Code>\n409"
STORED = "\n200"


def _head(days: float, code: int = 200) -> str:
    """R2's answer to the age read, for an object written `days` ago."""
    modified = formatdate(time.time() - days * 86400, usegmt=True)
    return f"HTTP/2 {code} \r\nlast-modified: {modified}\r\n\r\n\n{code}"


# Answers the ping, the endpoint probe, the upload, the age read and the delete. `R2_GONE` drops
# the connection.
CURL = r"""#!/bin/bash
for url; do :; done
case "$url" in
  https://hc-ping.com/*) echo "$url" >>"$CASE/pings"; exit 0 ;;
esac
[[ -z "${R2_GONE:-}" ]] || exit 7
method=""
while [[ $# -gt 0 ]]; do
  [[ "$1" != -X ]] || method="$2"
  [[ "$1" != --head ]] || method=HEAD
  shift
done
case "$method" in
  PUT) cat >/dev/null; printf '%s' "$PUT_ANSWER" ;;
  HEAD) cat >/dev/null; printf '%s' "$HEAD_ANSWER" ;;
  DELETE)
    cat >/dev/null
    if [[ -e "$CASE/deletes" && -n "${DELETE_AGAIN:-}" ]]; then
      printf '%s' "$DELETE_AGAIN"
    else
      printf '%s' "$DELETE_ANSWER"
    fi
    echo x >>"$CASE/deletes"
    ;;
esac
"""
K3S = r"""#!/bin/bash
echo "Name Location Size Created"
for name in $LISTED; do echo "$name s3://b/etcd-snapshots/$name 1 now"; done
for name in ${LOCAL:-}; do
  echo "$name file:///var/lib/rancher/k3s/server/db/snapshots/$name 1 now"
done
"""
INTERPRETER = """#!/bin/bash
printf '%s\\n' "$@" >"$CASE/gate-argv"
exit "${GATE_EXIT:-0}"
"""


def _run(case: Path, token_stamp: str | None = None, s3_env: bool = True, **env: str):
    """Run the rendered check once; return each written check's verdict."""
    body = render_shell_script(
        "components", "k3s-host-checks", "etcd-token-drift.sh.j2"
    )
    # The assignment alone: this repo's own path, which the check library's stand-in holds, can
    # start with the same text.
    body, found = re.subn(
        r"^REPO_ROOT=\S+$", f"REPO_ROOT={case / 'checkout'}", body, flags=re.M
    )
    assert found == 1
    paths = {
        CHECK_LIB: REAL_CHECK_LIB,
        "/var/lib/rancher/k3s/server/token": case / "token",
        "/var/lib/homelab/etcd-token.sha256": case / "token.sha256",
        "/etc/rancher/k3s/etcd-s3.env": case / "etcd-s3.env",
        "/var/lib/etcd-restore-drill": case / "stamps",
    }
    for host_path, stand_in in paths.items():
        assert host_path in body, host_path
        body = body.replace(host_path, str(stand_in))
    (case / "token").write_text("token")
    (case / "token.sha256").write_text(
        token_stamp or hashlib.sha256(b"token").hexdigest()
    )
    if s3_env:
        (case / "etcd-s3.env").write_text(
            "AWS_ACCESS_KEY_ID=k\nAWS_SECRET_ACCESS_KEY=s\n"
            "ETCD_S3_BUCKET=b\nETCD_S3_ENDPOINT=e\n"
        )
    (case / "checkout/.venv/bin").mkdir(parents=True)
    write_exec(case / "checkout/.venv/bin/python", INTERPRETER)
    (case / "textfile").mkdir()
    (case / "credentials").mkdir()
    (case / "credentials/healthchecks_ping_key").write_text("ping-key")
    run(
        ["bash", str(write_exec(case / "check.sh", body))],
        env={
            "PATH": "/usr/bin:/bin",
            "CASE": str(case),
            "TEXTFILE_DIR": str(case / "textfile"),
            "CHECK_LIST": _host_packages.installed_check_list(case),
            "CREDENTIALS_DIRECTORY": str(case / "credentials"),
            "LISTED": f"offbox-daniel-box-1789.zip {NEWEST} on-demand-9999",
            "PUT_ANSWER": LOCKED,
            "DELETE_ANSWER": LOCKED,
            "HEAD_ANSWER": _head(1),
        }
        | env,
        stub_bin=fake_bin(case / "bin", curl=CURL, k3s=K3S),
        check=True,
    )
    return {
        path.stem: re.findall(
            r"^homelab_check_success\S* (\d)$", path.read_text(), re.M
        )[0]
        for path in (case / "textfile").glob("*.prom")
    }


def _stamp(case: Path) -> str | None:
    stamp = case / "stamps/last-success-list-only"
    return stamp.read_text() if stamp.exists() else None


def _pings(case: Path) -> list[str]:
    return (case / "pings").read_text().split()


def test_a_good_run_passes_all_three_and_stamps_the_newest_listed_snapshot(tmp_path):
    assert _run(tmp_path) == {TOKEN: "1", LISTING: "1", LOCK: "1"}
    stamp = _stamp(tmp_path)
    assert stamp is not None
    assert f"mode=list-only\nsnapshot={NEWEST}\n" in stamp
    script, *argv = (tmp_path / "gate-argv").read_text().split()
    assert argv == ["etcd-restore", "--gate", "3", NEWEST]
    assert (REPO / Path(script).relative_to(tmp_path / "checkout")).is_file()
    assert gates.GATES[2].check is gates._gate_snapshot, "--gate 3 is another gate"
    assert [url.endswith("/fail") for url in _pings(tmp_path)] == [False]


def test_a_wrong_token_stamp_fails_the_token_verdict_alone(tmp_path):
    assert _run(tmp_path, token_stamp="0" * 64) == {TOKEN: "0", LISTING: "1", LOCK: "1"}
    assert [url.endswith("/fail") for url in _pings(tmp_path)] == [True]


@pytest.mark.parametrize(
    "answers",
    [
        pytest.param({"LISTED": "on-demand-9999"}, id="no-offbox-snapshot"),
        pytest.param({"LISTED": "", "LOCAL": NEWEST}, id="local-copy-only"),
        pytest.param({"GATE_EXIT": "3"}, id="gate-3-refuses"),
        pytest.param({"GATE_EXIT": "69"}, id="gate-3-cannot-ask"),
    ],
)
def test_an_unusable_listing_is_down_and_leaves_no_stamp(tmp_path, answers):
    assert _run(tmp_path, **answers) == {TOKEN: "1", LISTING: "0", LOCK: "1"}
    assert _stamp(tmp_path) is None


def test_a_newer_local_copy_does_not_displace_the_newest_one_in_the_bucket(tmp_path):
    assert _run(tmp_path, LOCAL="offbox-daniel-box-1900.zip")[LISTING] == "1"
    assert f"snapshot={NEWEST}\n" in (_stamp(tmp_path) or "")


@pytest.mark.parametrize(
    ("days", "verdict"),
    [
        pytest.param(7.5, "1", id="inside-the-margin"),
        pytest.param(9, "0", id="outlasts-the-rule"),
    ],
)
def test_a_locked_object_passes_only_while_younger_than_the_rule(
    tmp_path, days, verdict
):
    assert _run(tmp_path, HEAD_ANSWER=_head(days))[LOCK] == verdict


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(_head(1, 403), id="refused"),
        pytest.param(_head(1, 503), id="unavailable"),
        pytest.param("HTTP/2 200 \r\n\r\n\n200", id="no-date"),
    ],
)
def test_an_age_that_cannot_be_read_is_not_measured(tmp_path, answer):
    assert _run(tmp_path, HEAD_ANSWER=answer) == {TOKEN: "1", LISTING: "1"}


def test_the_lock_age_is_the_one_the_rule_is_set_up_with():
    doc = (REPO / "docs/adr/background/longhorn-backup-tiering.md").read_text()
    [days] = re.findall(
        r"r2 bucket lock add .* etcd-snapshots/ --retention-days (\d+)$", doc, re.M
    )
    body = render_shell_script(
        "components", "k3s-host-checks", "etcd-token-drift.sh.j2"
    )
    assert re.findall(r"^LOCK_DAYS=(\d+)$", body, re.M) == [days]


def test_a_refused_delete_of_a_stored_object_passes_the_lock(tmp_path):
    # The accepting half of the delete arm; the good run covers the refused overwrite.
    assert _run(tmp_path, PUT_ANSWER=STORED)[LOCK] == "1"


@pytest.mark.parametrize(
    "answers",
    [
        pytest.param(
            {"PUT_ANSWER": STORED, "DELETE_ANSWER": "\n204"}, id="delete-accepted"
        ),
        pytest.param(
            {"PUT_ANSWER": STORED, "DELETE_ANSWER": "<Code>AccessDenied</Code>\n403"},
            id="delete-refused-for-another-reason",
        ),
        pytest.param({"PUT_ANSWER": "\n403"}, id="upload-refused"),
    ],
)
def test_a_lock_that_does_not_refuse_is_down_and_keeps_the_stamp(tmp_path, answers):
    # The stamp is restore gate 1's evidence, so this verdict must not take it away.
    assert _run(tmp_path, **answers) == {TOKEN: "1", LISTING: "1", LOCK: "0"}
    assert _stamp(tmp_path) is not None


@pytest.mark.parametrize(
    ("answers", "written"),
    [
        pytest.param({"R2_GONE": "1"}, {TOKEN: "1"}, id="no-connection"),
        pytest.param(
            {"PUT_ANSWER": "\n503"}, {TOKEN: "1", LISTING: "1"}, id="upload-503"
        ),
        pytest.param(
            {"PUT_ANSWER": STORED, "DELETE_ANSWER": "\n429"},
            {TOKEN: "1", LISTING: "1"},
            id="delete-429",
        ),
    ],
)
def test_no_answer_is_not_measured_and_leaves_the_ping_green(
    tmp_path, answers, written
):
    assert _run(tmp_path, **answers) == written
    assert [url.endswith("/fail") for url in _pings(tmp_path)] == [False]


def test_missing_credentials_fail_both_network_verdicts_and_not_the_token(tmp_path):
    assert _run(tmp_path, s3_env=False) == {TOKEN: "1", LISTING: "0", LOCK: "0"}


def test_a_down_verdict_is_read_once_more_for_all_three(tmp_path):
    verdicts = _run(
        tmp_path,
        PUT_ANSWER=STORED,
        DELETE_ANSWER="\n204",
        DELETE_AGAIN=LOCKED,
        HOMELAB_RECHECK="",
        HOMELAB_RECHECK_S="0",
    )
    assert verdicts == {TOKEN: "1", LISTING: "1", LOCK: "1"}
    assert len((tmp_path / "deletes").read_text().split()) == 2
    assert len(_pings(tmp_path)) == 1


@pytest.fixture(scope="module")
def package() -> host_mode.Package:
    return _host_packages.package("daniel-box")


def test_the_daily_unit_runs_the_packaged_script_with_k3s_on_its_path(package):
    unit = package.files["/usr/lib/systemd/system/homelab-etcd-token-drift.service"][
        0
    ].decode()
    assert "ExecStart=/usr/lib/homelab/etcd-token-drift.sh\n" in unit
    assert re.search(r"^Environment=PATH=/usr/local/bin:", unit, re.M)
    assert "\nUser=" not in unit, "the R2 env file and the k3s token are root's alone"


def test_the_network_verdicts_outlive_one_run_with_no_answer(package):
    day = 86400
    checks = package.checks
    assert {checks[name].timer for name in (TOKEN, LISTING, LOCK)} == {
        "homelab-etcd-token-drift.timer"
    }
    assert day < checks[TOKEN].deadline_s < 2 * day
    for name in (LISTING, LOCK):
        assert 2 * day < checks[name].deadline_s < 3 * day, name
