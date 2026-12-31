"""Which failed jobs' Discord page rings the phone, in daniel-box's package.

The Discord channel notifies on mentions alone. The `failure-alert` component gives a job the
mention through a `mention.conf` drop-in on its `homelab-alert@` instance, and these tests hold
that list to real units and run the alert unit's own curl to read what each page sends.

Run: uv run pytest hosts/lib/tests/components/test_failure_alert_component.py
"""

import json
import re
import shlex
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import leakguard
import pytest
from _checkout_package import render_daniel_box

from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
ALERT = f"{UNITS}/homelab-alert@.service"
DROPIN = re.compile(
    re.escape(f"{UNITS}/homelab-alert@") + r"(.+)\.service\.d/50-homelab-mention\.conf"
)
HOOK = "OnFailure=homelab-alert@%n.service"
RINGS = [
    "homelab-builder.service",
    "homelab-promote-window-end.service",
    "homelab-repo-sign.service",
]


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_daniel_box(
        tmp_path_factory.mktemp("alert"),
        "failure-alert",
        "builder",
        "promote-window-end",
    )


def text(files: dict, dst: str) -> str:
    return files[dst][0].decode()


def mentioned(files: dict) -> dict[str, str]:
    """The drop-in of each job whose page carries the mention, keyed by the job's unit name."""
    return {
        match[1]: text(files, dst) for dst in files if (match := DROPIN.fullmatch(dst))
    }


def mention_problems(files: dict) -> list[str]:
    """Each mentioned job that cannot reach its drop-in: no such unit, or no alert hook."""
    problems = []
    for job in sorted(mentioned(files)):
        unit = f"{UNITS}/{job}"
        if unit not in files:
            problems.append(f"{job}: no unit of that name")
        elif HOOK not in text(files, unit).splitlines():
            problems.append(f"{job}: does not name homelab-alert@")
    return problems


def test_the_mention_list_is_the_three_jobs_and_each_reaches_the_alert(package):
    assert sorted(mentioned(package.files)) == RINGS
    assert mention_problems(package.files) == []


def test_a_mentioned_job_that_is_absent_or_names_no_alert_is_flagged(package):
    dropin = f"{UNITS}/homelab-alert@{{}}.service.d/50-homelab-mention.conf"
    builder = f"{UNITS}/homelab-builder.service"
    silent = text(package.files, builder).replace(
        "OnFailure=homelab-alert@%n.service\n", ""
    )
    files = {
        **package.files,
        builder: (silent.encode(), package.files[builder][1]),
        dropin.format("homelab-gone.service"): (b"", 0o644),
    }
    assert mention_problems(files) == [
        "homelab-builder.service: does not name homelab-alert@",
        "homelab-gone.service: no unit of that name",
    ]


def posted(
    package: host_mode.Package, instance: str, tmp_path, status: int = 204
) -> dict:
    """The body the alert unit's `ExecStart=` posts for `instance`, with its drop-in's
    `Environment=`, run through curl against a local server that answers `status`."""
    bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(status)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        (tmp_path / "homelab-alert" / instance).mkdir(parents=True)
        (tmp_path / "homelab-alert" / instance / "failed-at").write_text("12:00 UTC\n")
        (tmp_path / "discord_webhook").write_text(
            f"http://127.0.0.1:{server.server_port}/\n"
        )
        specifiers = {
            "i": instance,
            "H": "daniel-box",
            "t": str(tmp_path),
            "d": str(tmp_path),
            "%": "%",
        }
        unit = text(package.files, ALERT).replace("\\\n", " ")
        [line] = [
            row
            for row in unit.splitlines()
            if row.startswith("ExecStart=/usr/bin/curl")
        ]
        argv = [
            re.sub("%(.)", lambda m: specifiers[m[1]], arg)
            for arg in shlex.split(line.removeprefix("ExecStart="))
        ]
        # leakguard stubs `curl`; the server's loopback URL is the only address in the call.
        curl = shutil.which("curl", path=str(leakguard._state["real_path"]))
        assert curl
        (tmp_path / "curl").symlink_to(curl)
        argv[0] = str(tmp_path / "curl")
        env = dict(
            assignment.split("=", 1)
            for row in mentioned(package.files).get(instance, "").splitlines()
            if row.startswith("Environment=")
            for assignment in shlex.split(row.removeprefix("Environment="))
        )
        argv += ["--retry", "0"]  # the unit's five retries wait 10 s each
        subprocess.run(argv, env=env, check=True, capture_output=True, timeout=30)
    finally:
        server.shutdown()
        server.server_close()
    return json.loads(bodies[0])


def test_a_listed_job_pings_everyone(package, tmp_path):
    body = posted(package, "homelab-builder.service", tmp_path)
    assert body["content"].startswith("@everyone homelab-builder.service failed on ")
    assert body["allowed_mentions"] == {"parse": ["everyone"]}


def test_another_job_pings_nobody_even_when_its_name_says_everyone(package, tmp_path):
    body = posted(package, "@everyone.service", tmp_path)
    assert body["content"].startswith("@everyone.service failed on ")
    assert body["allowed_mentions"] == {"parse": []}


def test_a_refused_post_fails_the_unit(package, tmp_path):
    """The unit logs a delivery after curl, so a curl that hides the refusal logs a false one."""
    with pytest.raises(subprocess.CalledProcessError):
        posted(package, "homelab-builder.service", tmp_path, status=404)
