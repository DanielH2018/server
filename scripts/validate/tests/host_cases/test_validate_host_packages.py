"""The host-package checks CI's `host_packages` job runs: render, diff, lints and triggers.

The maintainer-script lint's line cases live beside the scripts it reads, in
`hosts/lib/tests/host_lib/test_maintainer_scripts.py`. The `.deb` cases here build their packages with
`dpkg-deb --build`, because the pinned nfpm exists only inside the CI job, whose red-proof step
builds `fixtures/host_packages/red/` with it.

Run: uv run pytest scripts/validate/tests/host_cases/test_validate_host_packages.py
"""

import subprocess
import tempfile
from pathlib import Path
from typing import ClassVar

import homelab_tool_fetch
import pytest
from lib import proc_testing, yaml_fast
from lib.json_types import as_object
from lib.repo_paths import REPO
from validate import host_packages
from validate.validate_lib import host_fixtures
from validate.validate_lib.host_specs import load_nfpm

RED = Path(__file__).resolve().parents[1] / "fixtures" / "host_packages" / "red"


def _deb(tmp_path: Path, scripts: dict[str, str], conffiles: str = "") -> Path:
    """A minimal `.deb` whose control archive carries `scripts` and `conffiles`."""
    root = tmp_path / "pkg"
    control = root / "DEBIAN"
    control.mkdir(parents=True)
    # dpkg-deb refuses a control directory the session umask left group-writable.
    control.chmod(0o755)
    (control / "control").write_text(
        "Package: homelab-fixture\nVersion: 1.0\nArchitecture: all\n"
        "Maintainer: homelab\nDescription: fixture\n"
    )
    (root / "etc").mkdir()
    (root / "etc" / "fixture.conf").write_text("x\n")
    if conffiles:
        (control / "conffiles").write_text(conffiles)
    for name, text in scripts.items():
        proc_testing.write_exec(control / name, text)
    deb = tmp_path / "debs" / "homelab-fixture.deb"
    deb.parent.mkdir()
    proc_testing.run(
        ["dpkg-deb", "--root-owner-group", "--build", str(root), str(deb)], check=True
    )
    return deb


def test_every_shipped_render_is_clean(tmp_path):
    assert host_packages.render(REPO, tmp_path) == 0
    # Named member: a glob that stopped finding the specs would lint nothing and pass.
    assert (tmp_path / "packages" / "homelab-updater" / "nfpm.yaml").is_file()
    assert host_packages.lint([tmp_path]) == []


def test_a_tree_renders_with_its_own_scripts_root(tmp_path):
    tree = tmp_path / "tree"
    (tree / "hosts" / "fixture-host").mkdir(parents=True)
    (tree / "hosts" / "fixture-host" / "package.yml").write_text("")
    renderer = tree / "scripts" / "renderer" / "homelab_render.py"
    renderer.parent.mkdir(parents=True)
    (tree / "scripts" / "fixture_only_in_tree.py").write_text("")
    renderer.write_text("import fixture_only_in_tree\n")
    assert host_packages.render(tree, tmp_path / "out") == 0


def test_a_tree_without_hosts_renders_no_package(tmp_path):
    assert host_packages.render(tmp_path, tmp_path / "out") == 0
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("kind", ["config|noreplace", "config"])
def test_a_config_type_is_flagged(kind, tmp_path):
    spec = tmp_path / "nfpm.yaml"
    spec.write_text((RED / "nfpm.yaml").read_text().replace("config|noreplace", kind))
    assert host_packages.lint_config_types(load_nfpm(spec)) == [
        f"/etc/homelab-red.conf: type {kind!r} ships a conffile; "
        "host packages ship plain files only"
    ]


def test_a_deb_with_plain_files_and_a_whitelisted_postinst_is_clean(tmp_path):
    postinst = "#!/bin/sh\nsystemctl daemon-reload || true\nexit 0\n"
    assert host_packages.lint_deb(_deb(tmp_path, {"postinst": postinst})) == []


def test_a_deb_with_a_conffile_and_a_bad_postinst_is_flagged(tmp_path):
    deb = _deb(
        tmp_path,
        {"postinst": (RED / "scripts" / "postinst").read_text()},
        conffiles="/etc/fixture.conf\n",
    )
    assert host_packages.lint_deb(deb) == [
        "conffiles lists /etc/fixture.conf; host packages ship plain files only",
        "postinst:2: 'rm -rf /etc/foo'",
    ]


def test_nothing_to_lint_is_flagged(tmp_path):
    assert host_packages.lint([tmp_path]) == [
        f"[FAIL] {tmp_path}: no nfpm.yaml or .deb to lint"
    ]


def _write(directory: Path, files: dict[str, tuple[str, int]]) -> None:
    for name, (text, mode) in files.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)


def test_identical_renders_have_no_diff(tmp_path):
    files = {"nfpm.yaml": ("name: a\n", 0o644), "root/etc/a": ("a\n", 0o644)}
    _write(tmp_path / "base" / "packages" / "a", files)
    _write(tmp_path / "head" / "packages" / "a", files)
    assert host_packages.diff(tmp_path / "base", tmp_path / "head") == []


def test_each_file_change_is_listed(tmp_path):
    _write(
        tmp_path / "base" / "packages" / "a",
        {
            "nfpm.yaml": ("name: a\n", 0o644),
            "root/edited": ("old\n", 0o644),
            "root/dropped": ("x\n", 0o644),
            "root/chmodded": ("x\n", 0o644),
        },
    )
    _write(tmp_path / "base" / "packages" / "gone", {"nfpm.yaml": ("name: g\n", 0o644)})
    _write(
        tmp_path / "head" / "packages" / "a",
        {
            "nfpm.yaml": ("name: a\n", 0o644),
            "root/edited": ("new\n", 0o644),
            "root/chmodded": ("x\n", 0o755),
            "root/added": ("x\n", 0o644),
        },
    )
    _write(
        tmp_path / "head" / "hosts" / "daniel-pi", {"nfpm.yaml": ("name: p\n", 0o644)}
    )

    assert host_packages.diff(tmp_path / "base", tmp_path / "head") == [
        "- `hosts/daniel-pi`: new, 1 files",
        "- `packages/a/root/added`: added",
        "- `packages/a/root/chmodded`: mode 0644 -> 0755",
        "- `packages/a/root/dropped`: removed",
        "- `packages/a/root/edited`: content changed",
        "- `packages/gone`: dropped",
    ]


def test_an_enable_link_is_diffed_by_its_target_even_when_it_dangles(tmp_path):
    # H3.9b's shape: the host package links the updater's timer, absent from its own root.
    wants = "root/usr/lib/systemd/system/timers.target.wants"
    for side in ("base", "head"):
        _write(tmp_path / side / "hosts" / "p", {"nfpm.yaml": ("name: p\n", 0o644)})
        (tmp_path / side / "hosts" / "p" / wants).mkdir(parents=True)
    (tmp_path / "base/hosts/p" / wants / "a.timer").symlink_to("../a.timer")
    (tmp_path / "base/hosts/p" / wants / "b.timer").symlink_to("../a.timer")
    (tmp_path / "head/hosts/p" / wants / "b.timer").symlink_to("../b.timer")
    (tmp_path / "head/hosts/p" / wants / "c.timer").symlink_to("../c.timer")

    assert host_packages.diff(tmp_path / "base", tmp_path / "head") == [
        f"- `hosts/p/{wants}/a.timer`: removed",
        f"- `hosts/p/{wants}/b.timer`: content changed",
        f"- `hosts/p/{wants}/c.timer`: added",
    ]


_WORKFLOW = """\
jobs:
  host_packages:
    steps:
      - name: cases  # step 5
        run: host_package_cases.py --work /tmp/cases
  hooks:
    steps:
      - run: prek run
"""


def test_an_edit_to_the_job_steps_is_a_job_change():
    edited = _WORKFLOW.replace("--work /tmp/cases", "--work /tmp/other")
    assert host_packages.job_differs(_WORKFLOW, edited, "host_packages")


@pytest.mark.parametrize(
    "edited",
    [
        _WORKFLOW.replace("# step 5", "# step five"),
        _WORKFLOW.replace("prek run", "prek run --all-files"),
    ],
    ids=["comment-only", "another-job"],
)
def test_a_comment_or_another_job_is_not_a_job_change(edited):
    assert not host_packages.job_differs(_WORKFLOW, edited, "host_packages")


def test_a_base_without_the_workflow_is_a_job_change():
    assert host_packages.job_differs(None, _WORKFLOW, "host_packages")


def test_an_edit_to_any_named_job_is_a_change():
    """CI names the build job and the cases job, and an edit to either runs the cases."""
    edited = _WORKFLOW.replace("prek run", "prek run --all-files")
    assert not host_packages.jobs_differ(_WORKFLOW, edited, ["host_packages"])
    assert host_packages.jobs_differ(_WORKFLOW, edited, ["host_packages", "hooks"])


def test_the_same_tree_renders_the_same_fixture(tmp_path):
    """The payload variant's random payload would make every pair of renders differ."""
    assert host_packages.render_fixtures(REPO, tmp_path)
    # Named member: two empty renders would also compare equal.
    dropin = "root/usr/lib/systemd/system/homelab-updater.timer.d/50-homelab.conf"
    assert (tmp_path / "head" / "hosts" / "daniel-pi" / dropin).is_file()
    assert not host_packages.fixture_changed(REPO, REPO)


def test_a_tree_renders_its_packages_with_its_own_lib(tmp_path):
    """A merge base's renderer must not import the checkout's `lib`, which the venv puts on the path."""
    tree = tmp_path / "base"
    (tree / "hosts" / "daniel-pi").mkdir(parents=True)
    (tree / "hosts" / "daniel-pi" / "package.yml").write_text("")
    (tree / "scripts" / "lib").mkdir(parents=True)
    (tree / "scripts" / "lib" / "repo_paths.py").write_text('REPO = "base tree"\n')
    (tree / "scripts" / "renderer").mkdir()
    (tree / "scripts" / "renderer" / "homelab_render.py").write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "from lib.repo_paths import REPO\n"
        "Path(sys.argv[-1], 'repo').write_text(REPO)\n"
    )
    out = tmp_path / "out"
    out.mkdir()
    assert host_packages.render(tree, out) == 0
    assert (out / "repo").read_text() == "base tree"


def test_a_tree_renders_its_fixture_with_its_own_lib(tmp_path):
    """A merge base's render must not import the checkout's `lib`, which the venv puts on the path."""
    tree = tmp_path / "base"
    (tree / "scripts" / "lib").mkdir(parents=True)
    (tree / "scripts" / "lib" / "repo_paths.py").write_text('REPO = "base tree"\n')
    fixtures = tree / "scripts" / "validate" / "validate_lib" / "host_fixtures.py"
    fixtures.parent.mkdir(parents=True)
    fixtures.write_text(
        "from lib.repo_paths import REPO\n"
        'VARIANTS = ("base",)\n'
        "def render_fixture(variant, out, payload_bytes):\n"
        "    out.write_text(REPO)\n"
    )
    out = tmp_path / "out"
    out.mkdir()
    assert host_packages.render_fixtures(tree, out)
    assert (out / "base").read_text() == "base tree"


def test_a_base_without_the_fixture_module_is_a_fixture_change(tmp_path):
    assert host_packages.fixture_changed(tmp_path, REPO)


def test_every_case_job_is_a_job_of_the_ci_workflow():
    """A renamed job reads as None on both sides, so the jobs arm would never fire for it."""
    workflow: dict = as_object(
        yaml_fast.safe_load((REPO / host_packages.CI_WORKFLOW).read_text()), "ci.yml"
    )
    jobs = workflow["jobs"]
    missing = [job for job in host_packages.CASE_JOBS if job not in jobs]
    assert not missing, (
        f"CASE_JOBS names {missing}, which {host_packages.CI_WORKFLOW} lacks"
    )


_CASE_INPUTS = ["hosts/lib/tests/container/", "scripts/validate/host_package_cases.py"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("hosts/lib/tests/container/Dockerfile", True),
        ("hosts/lib/tests/container/fixture/units/homelab-fixture-kept.service", True),
        ("scripts/validate/host_package_cases.py", True),
        ("hosts/lib/tests/container-x/Dockerfile", False),
        ("scripts/validate/host_package_cases.py.orig", False),
        ("scripts/validate/host_package_cases_extra.py", False),
        ("README.md", False),
    ],
)
def test_a_path_touches_the_case_inputs_as_a_pathspec_matches(path, expected):
    assert host_packages.touches_inputs([path], _CASE_INPUTS) is expected


def _arms(changed: str, job: bool, fixture: bool | Exception, consulted: list[str]):
    """Fake arms for `cases_changed`; each arm it consults appends its name to `consulted`."""

    def jobs_changed(_base):
        consulted.append("jobs")
        return job

    def fixture_changed(_tree):
        consulted.append("fixture")
        if isinstance(fixture, Exception):
            raise fixture
        return fixture

    return host_packages.CaseArms(
        changed_paths=lambda _base: changed.splitlines(),
        jobs_changed=jobs_changed,
        fixture_changed=fixture_changed,
    )


def _cases_changed(arms) -> str:
    return (
        host_packages.cases_changed("BASE", Path("base-tree"), _CASE_INPUTS, arms) or ""
    )


def test_a_changed_case_input_runs_the_cases_without_rendering_the_fixture():
    consulted = []
    arms = _arms("hosts/lib/tests/container/Dockerfile\n", False, False, consulted)
    assert "an input of the container cases" in _cases_changed(arms)
    assert consulted == []


def test_a_changed_job_runs_the_cases_without_rendering_the_fixture():
    consulted = []
    arms = _arms("README.md\n", True, False, consulted)
    assert "host package jobs" in _cases_changed(arms)
    assert consulted == ["jobs"]


def test_a_changed_fixture_render_runs_the_cases():
    consulted = []
    assert "fixture renders" in _cases_changed(
        _arms("README.md\n", False, True, consulted)
    )
    assert consulted == ["jobs", "fixture"]


def test_no_arm_firing_reads_no_change():
    consulted = []
    assert _cases_changed(_arms("README.md\n", False, False, consulted)) == ""
    assert consulted == ["jobs", "fixture"]


def test_a_crashing_arm_raises_rather_than_reading_no_change():
    """CI's render step fails on the raise, where a swallowed crash would skip the cases."""
    crash = subprocess.CalledProcessError(1, ["python", "-c", "render"])
    with pytest.raises(subprocess.CalledProcessError):
        _cases_changed(_arms("README.md\n", False, crash, []))


# fetch-tools: the pins of every rendered homelab-tools tree, fetched and verified


def _tools_render(tmp_path: Path, body: bytes) -> Path:
    """A render holding the real homelab-tools trees, their pins repointed at `body`'s digest."""
    import hashlib
    import json

    out = tmp_path / "render"
    assert host_packages.render(REPO, out) == 0
    digest = hashlib.sha256(body).hexdigest()
    pins = sorted(out.rglob("tools.json"))
    for path in pins:
        data = json.loads(path.read_text())
        for pin in data.values():
            pin.update(sha256=digest, url="https://example.invalid/x")
            pin.pop("member", None)
        path.write_text(json.dumps(data))
    # Named member: a render that held no tools tree would fetch nothing and pass.
    assert len(pins) == 2
    return out


class _Body:
    def __init__(self, body: bytes):
        self.body = body

    def __call__(self, request, timeout=None):
        import io

        class Response(io.BytesIO):
            headers: ClassVar[dict[str, str]] = {}

        return Response(self.body)


def test_a_pin_whose_download_matches_is_placed_in_every_architecture(tmp_path):
    render = _tools_render(tmp_path, b"binary")
    problems = host_packages.fetch_tools(render, tmp_path / "cache", _Body(b"binary"))
    assert problems == []
    placed = sorted(
        p.relative_to(render).parts[2] for p in render.rglob("usr/lib/homelab/bin/sops")
    )
    assert placed == ["amd64", "arm64"]


def test_a_pin_whose_download_differs_is_flagged_for_every_architecture(tmp_path):
    render = _tools_render(tmp_path, b"binary")
    problems = host_packages.fetch_tools(render, tmp_path / "cache", _Body(b"other"))
    assert len(problems) == 2
    assert all(p.startswith("[FAIL] ") and "the pin names" in p for p in problems)
    assert not list(render.rglob("usr/lib/homelab/bin/sops"))


def test_an_unavailable_download_stops_at_the_first_architecture(tmp_path):
    render = _tools_render(tmp_path, b"binary")
    calls = []

    def opener(request, timeout=None):
        calls.append(request.full_url)
        raise homelab_tool_fetch.Unavailable("tools", "cannot fetch: HTTP Error 504")

    problems = host_packages.fetch_tools(render, tmp_path / "cache", opener)
    assert len(problems) == 1
    assert problems[0].startswith("[FAIL] ") and "504" in problems[0]
    assert len(calls) == 1


def test_the_fixture_renders_are_assembled_on_disk(tmp_path, monkeypatch):
    # /tmp is a tmpfs with a per-user quota that other sessions' files can fill. A temporary
    # directory made with no `dir=` fails here.
    monkeypatch.setattr(tempfile, "tempdir", "/nonexistent")
    assert host_packages.fixture_changed(tmp_path, tmp_path)
    directory = host_fixtures.render_fixture("base", tmp_path, payload_bytes=0)
    assert (directory / "nfpm.yaml").is_file()
