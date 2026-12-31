"""The rendered `builder` and `failure-alert` components in daniel-box's package.

They hold the sandbox lists, the credential that keeps the token out of the settings, the
interpreter the builder runs on, the fingerprint script, the alert unit's credential and the ufw
rules.

Run: uv run pytest hosts/lib/tests/package_builder/test_builder_component.py
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
from _checkout_package import render_daniel_box

from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object, as_object_list
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

UNITS = "/usr/lib/systemd/system"
BUILDER = f"{UNITS}/homelab-builder.service"
SIGNER = f"{UNITS}/homelab-repo-sign.service"
REPO_UNIT = f"{UNITS}/homelab-apt-repo.service"
TIMER = f"{UNITS}/homelab-builder.timer"
ALERT = f"{UNITS}/homelab-alert@.service"
SETTINGS = "/usr/lib/homelab/builder/builder.conf"
FINGERPRINT = REPO / "hosts" / "lib" / "builder-fingerprint"
PUBLISH = REPO / "hosts" / "lib" / "publish-textfile"

_BOTH = {
    "NoNewPrivileges": ["yes"],
    "ProtectSystem": ["strict"],
    "ProtectHome": ["yes"],
    "PrivateTmp": ["yes"],
    "PrivateDevices": ["yes"],
    "ProtectKernelTunables": ["yes"],
    "ProtectKernelModules": ["yes"],
    "ProtectControlGroups": ["yes"],
    "RestrictSUIDSGID": ["yes"],
    "CapabilityBoundingSet": [""],
}
SANDBOX = {
    BUILDER: {
        **_BOTH,
        "ReadWritePaths": ["/var/lib/homelab-builder", "-/var/lib/gh-quota"],
    },
    SIGNER: {
        **_BOTH,
        "PrivateNetwork": ["yes"],
        "ReadWritePaths": [
            "/var/lib/homelab-signer",
            "/var/lib/homelab-builder/staged",
        ],
    },
}


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_daniel_box(
        tmp_path_factory.mktemp("builder"), "failure-alert", "builder"
    )


def text(package: host_mode.Package, dst: str) -> str:
    return package.files[dst][0].decode()


def directives(unit: str) -> dict[str, list[str]]:
    """Each `Key=value` line of a unit, every value of a repeated key in order."""
    found: dict[str, list[str]] = {}
    for line in unit.splitlines():
        if "=" in line and not line.startswith(("#", ";", "[")):
            key, _, value = line.partition("=")
            found.setdefault(key.strip(), []).append(value.strip())
    return found


def sandbox_problems(unit: str, wanted: dict[str, list[str]]) -> list[str]:
    got = directives(unit)
    return [
        f"{key}={got.get(key)} where the plan names {value}"
        for key, value in wanted.items()
        if got.get(key) != value
    ]


@pytest.mark.parametrize("dst", sorted(SANDBOX))
def test_each_unit_carries_the_plans_sandbox(package, dst):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    assert sandbox_problems(text(package, dst), SANDBOX[dst]) == []


def test_a_signer_with_a_network_or_a_second_writable_path_is_flagged(package):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    unit = text(package, SIGNER).replace("PrivateNetwork=yes\n", "")
    assert sandbox_problems(unit, SANDBOX[SIGNER])
    assert sandbox_problems(unit + "ReadWritePaths=/etc\n", SANDBOX[SIGNER])


def test_both_units_keep_a_state_directory_at_0711_and_log_at_notice(package):
    # fact: hosts/components/builder/CLAUDE.md#The builder's run
    for dst, name in ((BUILDER, "homelab-builder"), (SIGNER, "homelab-signer")):
        got = directives(text(package, dst))
        assert got["StateDirectory"] == [name]
        assert got["StateDirectoryMode"] == ["0711"]
        # This host's journald stores notice and above, so a lower level loses a traceback.
        assert got["SyslogLevel"] == ["notice"]


def test_the_apt_repository_drops_only_its_not_modified_request_lines(package):
    [pattern] = directives(text(package, REPO_UNIT))["LogFilterPatterns"]
    assert pattern.startswith("~")
    deny = re.compile(pattern.removeprefix("~"))
    line = '192.0.2.1 - - [31/Dec/2026 00:00:00] "GET /dists/InRelease HTTP/1.1" {} -'
    assert deny.search(line.format(304))
    assert not deny.search(line.format(200))


def test_both_oneshots_page_through_the_shared_alert_template(package):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    builder = directives(text(package, BUILDER))
    signer = directives(text(package, SIGNER))
    assert builder["User"] == ["homelab-builder"]
    assert signer["User"] == ["homelab-signer"]
    assert builder["OnFailure"] == signer["OnFailure"] == ["homelab-alert@%n.service"]
    assert ALERT in package.files


def test_every_successful_builder_run_starts_the_signer_and_waits_for_a_running_one(
    package,
):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    builder = directives(text(package, BUILDER))
    assert builder["OnSuccess"] == ["homelab-repo-sign.service"]
    assert "homelab-repo-sign.service" in builder["After"]
    signer = text(package, SIGNER)
    # The reverse After= would be an ordering cycle, and a timer of its own would sign between a
    # builder run's writes.
    assert "homelab-builder.service" not in " ".join(
        directives(signer).get("After", [])
    )
    assert f"{UNITS}/homelab-repo-sign.timer" not in package.files
    assert "\n[Install]" not in signer
    assert directives(signer)["OnSuccess"] == ["homelab-updater-poll.service"]


def test_the_timer_fires_every_minute_and_is_enabled(package):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    timer = directives(text(package, TIMER))
    assert timer["OnUnitActiveSec"] == ["1min"]
    assert timer["AccuracySec"] == ["5s"]
    assert package.links[f"{UNITS}/timers.target.wants/homelab-builder.timer"] == (
        "../homelab-builder.timer"
    )
    assert package.links[f"{UNITS}/multi-user.target.wants/homelab-apt-repo.service"]


def test_the_token_is_a_credential_and_the_settings_hold_none(package):
    got = directives(text(package, BUILDER))
    assert got["LoadCredential"] == [
        "github_token:/run/credstore/homelab_builder_github_token"
    ]
    assert "homelab_builder_github_token" in package.credentials
    assert "GITHUB_TOKEN" not in text(package, SETTINGS)


def test_the_builder_runs_on_the_hosts_python_and_keeps_uv_for_the_render(package):
    got = directives(text(package, BUILDER))
    assert got["ExecStart"] == [
        "/usr/bin/python3 /usr/lib/homelab/builder/host_package_builder.py"
    ]
    env = dict(line.split("=", 1) for line in got["Environment"])
    assert env["HOMELAB_UV"] == "/usr/lib/homelab/bin/uv"
    assert env["HOMELAB_NFPM"] == "/usr/lib/homelab/bin/nfpm"
    assert env["UV_PYTHON_INSTALL_DIR"].startswith(env["HOME"])
    assert env["UV_CACHE_DIR"].startswith(env["HOME"])


# `-I -S` keeps PYTHONPATH, the working directory and every site-packages off the path, so only the
# standard library and hosts/lib/ can answer an import.
IMPORT_PROBE = """
import importlib, importlib.util, sys
sys.path.insert(0, sys.argv[1])
for name in sys.argv[3:]:
    importlib.import_module(name)
spec = importlib.util.spec_from_file_location("gh_quota", sys.argv[2])
spec.loader.exec_module(importlib.util.module_from_spec(spec))
print(*sys.version_info[:2])
"""


def test_the_builders_modules_import_on_the_hosts_python_without_the_uv_environment(
    tmp_path,
):
    """The builder ships its own fix, so a module only the repo's newer Python loads stops it.

    ruff targets 3.14 and so holds the grammar, not a standard-library name 3.15 added. The CI
    runner's /usr/bin/python3 is the release the hosts run.
    """
    component = as_object(
        yaml_fast.safe_load(
            (REPO / "hosts/components/builder/component.yml").read_text()
        ),
        "builder component.yml",
    )
    modules = [
        str(entry["lib"]).removesuffix(".py")
        for entry in as_object_list(component["files"], "files")
        if str(entry.get("lib", "")).endswith(".py")
    ]
    assert "host_package_builder" in modules
    done = subprocess.run(
        [
            "/usr/bin/python3",
            "-I",
            "-S",
            "-B",
            "-c",
            IMPORT_PROBE,
            str(REPO / "hosts" / "lib"),
            # Loaded by path at run time (github_rest.py), so no import statement reaches it.
            str(REPO / "hosts/components/gh-quota/files/gh_quota.py"),
            *modules,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert tuple(map(int, done.stdout.split())) >= (3, 14)


def test_the_fingerprint_script_runs_as_root_before_the_builder(package):
    pre = directives(text(package, BUILDER))["ExecStartPre"]
    assert "+/usr/lib/homelab/builder-fingerprint" in pre


def test_both_units_publish_their_own_series_as_root(package):
    for dst, prefix in ((BUILDER, "homelab_builder_"), (SIGNER, "homelab_repo_")):
        [post] = directives(text(package, dst))["ExecStopPost"]
        assert post.startswith(f"-+/bin/sh /usr/lib/homelab/publish-textfile {prefix} ")


def test_the_settings_carry_the_shared_ci_contexts_and_the_prometheus_cluster_ip(
    package,
):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    # fact: hosts/components/builder/CLAUDE.md#The rollout gate
    # fact: hosts/components/builder/CLAUDE.md#What the component installs
    settings = dict(
        line.split("=", 1)
        for line in text(package, SETTINGS).splitlines()
        if line and not line.startswith("#")
    )
    groups = shared_vars()
    assert settings["CI_CONTEXTS"] == ",".join(groups["ci_required_contexts"])
    assert settings["CI_ANCESTOR_WALK_MAX"] == str(groups["ci_ancestor_walk_max"])
    observability: dict = as_object(
        yaml_fast.safe_load(
            (REPO / "k8s/roles/observability/defaults/main.yml").read_text()
        ),
        "observability defaults/main.yml",
    )
    ip = observability["observability_prometheus_cluster_ip"]
    assert settings["PROMETHEUS_URLS"] == f"http://{ip}:9090"


def test_the_alert_template_reads_the_webhook_credential_the_package_declares(package):
    assert directives(text(package, ALERT))["LoadCredential"] == [
        "discord_webhook:/run/credstore/discord_alert_webhook"
    ]
    assert "discord_alert_webhook" in package.credentials


def test_the_apt_repository_rules_open_its_port_to_each_other_host(package):
    assert {r["id"] for r in package.ufw_rules} == {
        "apt-repo-daniel-server",
        "apt-repo-daniel-pi0",
        "apt-repo-daniel-pi5",
    }
    assert all(
        r["spec"].endswith("to any port 8791 proto tcp") for r in package.ufw_rules
    )


def test_the_tmpfiles_file_gives_the_directories_the_roles_modes(package):
    rows = {
        line.split()[1]: line.split()[2:5]
        for line in text(
            package, "/usr/lib/tmpfiles.d/homelab-builder.conf"
        ).splitlines()
        if line.startswith("d ")
    }
    assert rows["/var/lib/homelab-builder/staged"] == [
        "2770",
        "homelab-builder",
        "homelab-signer",
    ]
    assert rows["/var/lib/homelab-signer/gnupg"][0] == "0700"
    assert rows["/var/lib/homelab-signer/repo"][0] == "0755"
    assert rows["/var/lib/homelab-builder"][0] == "0711"


def test_the_tmpfiles_file_keeps_the_release_file_readable_by_the_builder(package):
    conf = text(package, "/usr/lib/tmpfiles.d/homelab-builder.conf")
    rows = [line.split()[:5] for line in conf.splitlines() if line.startswith("z ")]
    assert rows == [["z", "/etc/homelab-builder/release", "0644", "root", "root"]]


def test_the_repository_listens_on_the_hosts_address(package):
    exec_start = directives(text(package, REPO_UNIT))["ExecStart"][0]
    assert re.search(r"--bind \d+\.\d+\.\d+\.\d+ 8791 ", exec_start)
    assert exec_start.endswith("--directory /var/lib/homelab-signer/repo")


def gpg(home: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "gpg",
            "--homedir",
            str(home),
            "--batch",
            "--pinentry-mode",
            "loopback",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )


def make_key(home: Path, uid: str) -> str:
    gpg(
        home,
        "--passphrase",
        "",
        "--quick-generate-key",
        uid,
        "ed25519",
        "sign",
        "never",
    )
    listing = gpg(home, "--with-colons", "--list-keys", uid).stdout
    subprocess.run(
        ["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"],
        check=False,
        timeout=30,
    )
    return next(
        line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")
    )


def fingerprint(tmp_path: Path, home: Path, out: Path) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "HOMELAB_SIGNER_GNUPG": str(home),
        "HOMELAB_FPR_FILE": str(out),
        "HOMELAB_RUNAS": "",
    }
    return subprocess.run(
        ["/bin/sh", str(FINGERPRINT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.fixture
def signer_home(tmp_path) -> Path:
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o700)
    return home


def test_the_fingerprint_script_writes_the_key_at_0644(tmp_path, signer_home):
    key = make_key(signer_home, "a <a@example.invalid>")
    out = tmp_path / "archive-key.fpr"
    result = fingerprint(tmp_path, signer_home, out)
    assert result.returncode == 0, result.stderr
    assert out.read_text() == key + "\n"
    assert out.stat().st_mode & 0o777 == 0o644
    assert [
        p.name for p in tmp_path.iterdir() if p.name.startswith(".archive-key")
    ] == []


def test_a_home_with_no_key_leaves_no_file_and_exits_0(tmp_path, signer_home):
    out = tmp_path / "archive-key.fpr"
    out.write_text("STALE\n")
    result = fingerprint(tmp_path, signer_home, out)
    assert result.returncode == 0, result.stderr
    assert not out.exists(), (
        "a stale fingerprint would let the builder trust an old key"
    )


def test_a_home_with_two_keys_fails_and_keeps_the_file(tmp_path, signer_home):
    make_key(signer_home, "a <a@example.invalid>")
    make_key(signer_home, "b <b@example.invalid>")
    out = tmp_path / "archive-key.fpr"
    out.write_text("KEEP\n")
    result = fingerprint(tmp_path, signer_home, out)
    assert result.returncode == 1
    assert out.read_text() == "KEEP\n"


def publish(tmp_path: Path, source: Path, *, textfile: Path | None = None):
    textfile = textfile or tmp_path / "textfile"
    return subprocess.run(
        ["/bin/sh", str(PUBLISH), "homelab_builder_", str(source)],
        env={**os.environ, "TEXTFILE_DIR": str(textfile)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_publish_textfile_copies_only_the_units_series_at_0644(tmp_path):
    (tmp_path / "textfile").mkdir()
    source = tmp_path / "homelab_builder.prom"
    source.write_text(
        "# TYPE homelab_builder_fetch_timestamp_seconds gauge\n"
        "homelab_builder_fetch_timestamp_seconds 1\n"
        'homelab_builder_unbuilt_since_timestamp_seconds{reason="ok",sha="ab"} 0\n'
        "homelab_repo_published_info 1\n"
        "node_load1 9\n"
    )
    assert publish(tmp_path, source).returncode == 0
    out = tmp_path / "textfile" / "homelab_builder.prom"
    assert out.read_text().splitlines() == [
        "# TYPE homelab_builder_fetch_timestamp_seconds gauge",
        "homelab_builder_fetch_timestamp_seconds 1",
        'homelab_builder_unbuilt_since_timestamp_seconds{reason="ok",sha="ab"} 0',
    ]
    assert out.stat().st_mode & 0o777 == 0o644


def test_publish_textfile_refuses_a_symlink_and_a_missing_directory(tmp_path):
    (tmp_path / "textfile").mkdir()
    link = tmp_path / "link.prom"
    link.symlink_to("/etc/hostname")
    assert publish(tmp_path, link).returncode == 1
    source = tmp_path / "homelab_builder.prom"
    source.write_text("homelab_builder_fetch_timestamp_seconds 1\n")
    assert publish(tmp_path, source, textfile=tmp_path / "absent").returncode == 1
    assert not (tmp_path / "absent").exists(), "it created the directory"
