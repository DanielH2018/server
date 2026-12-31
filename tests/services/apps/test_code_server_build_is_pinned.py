"""Guard: every input to the code-server image build is pinned.

Each guard names one input that would otherwise resolve from the network at build time: the base
tag without a digest, NodeSource's `setup_22.x` script piped to bash, and the CURRENT version of
each VS Code extension, which for a platform-specific extension is whichever build the API lists
first. test_pip_packages_are_pinned.py holds the pip packages. Every guard reads the RENDERED
Dockerfile.

Run: uv run pytest tests/services/apps/test_code_server_build_is_pinned.py
"""

import re
from pathlib import Path

import pytest

from _helpers import K8S_ROLES, load_defaults
from _k8s_render import rendered_build_text, rendered_k8s_text
from lib.proc_testing import run, write_exec

ROLE = K8S_ROLES / "code-server"


def _rendered_dockerfile() -> str:
    """The Dockerfile as image-builder's `template` lookup renders it.

    Every pin below is read off this rather than off the template: the node URL and each
    extension URL come from a role default, so a source scan sees `{{ ... }}`.
    """
    return rendered_build_text("code-server")


def _joined() -> str:
    """The rendered Dockerfile with each continued instruction on one line."""
    return re.sub(r"\\\n\s*", "", _rendered_dockerfile())


def _pinned_extensions() -> list[dict]:
    """The extension table with the Claude Code version filled in."""
    defaults = load_defaults(ROLE)
    key = "code_server_k8s_claude_code_version"
    filled = "{{ " + key + " }}"
    return [
        {k: str(v).replace(filled, str(defaults[key])) for k, v in entry.items()}
        for entry in defaults["code_server_k8s_extensions"]
    ]


# The second set names the per-platform extensions: their URL must select the linux-x64 build.
KNOWN_EXTENSIONS = frozenset(
    {
        "ms-python.python",
        "charliermarsh.ruff",
        "ms-python.vscode-pylance",
        "Anthropic.claude-code",
        "rust-lang.rust-analyzer",
        "tamasfe.even-better-toml",
        "vadimcn.vscode-lldb",
    }
)
PLATFORM_SPECIFIC = frozenset(
    {
        "charliermarsh.ruff",
        "Anthropic.claude-code",
        "rust-lang.rust-analyzer",
        "vadimcn.vscode-lldb",
    }
)
TARGET_PLATFORM = "linux-x64"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RELEASE = re.compile(r"^\d+\.\d+\.\d+$")

# Any one in the Dockerfile means a version is decided at build time.
FLOATING_FORMS = (
    "deb.nodesource.com",
    "| bash",
    "extensionquery",
    "/api/${publisher}",
    "sh.rustup.rs",
)

# Cargo must write none of the backed-up subPath mounts: a target/ there fills the 1 Gi claim and
# rides the weekly B2 backup.
BACKED_UP_MOUNTS = ("/config/workspace", "/config/.ssh", "/config/.config")
CARGO_PATH_VARS = ("CARGO_HOME", "CARGO_TARGET_DIR")


def extension_pin_problems(entries: list[dict]) -> list[str]:
    """Every entry missing a release version, a sha256, or the platform its URL must name.

    Pure over the parsed list so the red half below can hand it a broken entry without editing
    the tree.
    """
    problems: list[str] = []
    for e in entries:
        name = e.get("name", "<unnamed>")
        version = str(e.get("version", ""))
        if not _RELEASE.match(version):
            problems.append(f"{name}: version {version!r} is not an exact release")
        if not _SHA256.match(str(e.get("sha256", ""))):
            problems.append(f"{name}: sha256 is not 64 hex characters")
        url = str(e.get("url", ""))
        if version and version not in url:
            problems.append(f"{name}: url does not name version {version}")
        if name in PLATFORM_SPECIFIC and TARGET_PLATFORM not in url:
            problems.append(f"{name}: url does not select the {TARGET_PLATFORM} build")
    return problems


def cargo_path_problems(dockerfile: str, backed_up: tuple[str, ...]) -> list[str]:
    """Every cargo write path the Dockerfile leaves unset or puts under a backed-up mount."""
    problems: list[str] = []
    for var in CARGO_PATH_VARS:
        m = re.search(rf"^ENV\s+{var}=(\S+)\s*$", dockerfile, re.MULTILINE)
        if m is None:
            problems.append(f"{var} is not set, so cargo writes under $HOME")
            continue
        path = m.group(1).rstrip("/")
        under = [b for b in backed_up if path == b or path.startswith(b + "/")]
        if under:
            problems.append(f"{var}={path} lands on the backed-up mount {under[0]}")
    return problems


def test_the_base_image_carries_a_digest() -> None:
    m = re.search(r"^FROM\s+(\S+)", _rendered_dockerfile(), re.MULTILINE)
    assert m, "no FROM line"
    assert re.search(r":\d+\.\d+\.\d+-ls\d+@sha256:[0-9a-f]{64}$", m.group(1)), (
        f"FROM {m.group(1)} must pin the -lsNN release tag AND its digest: linuxserver "
        "rebuilds a tag in place, so the tag alone names a moving image"
    )


def test_every_extension_is_pinned_by_version_and_sha256() -> None:
    entries = _pinned_extensions()
    names = {e["name"] for e in entries}
    missing = KNOWN_EXTENSIONS - names
    assert not missing, f"extension pin table lost {sorted(missing)}"
    assert not extension_pin_problems(entries)


def test_the_claude_command_runs_the_pinned_extensions_program(tmp_path: Path) -> None:
    """The start script is run with /config/extensions replaced by a tree of two versions."""
    # fact: k8s/roles/code-server/CLAUDE.md#Every build input is pinned, and a floating input is refused
    script = re.search(
        r"^RUN printf .*'(DISABLE_AUTOUPDATER.*)'", _joined(), re.MULTILINE
    )
    assert script, "no step writes the `claude` start script"
    version = str(load_defaults(ROLE)["code_server_k8s_claude_code_version"])
    for held in (version, "0.0.1"):
        folder = tmp_path / f"anthropic.claude-code-{held}-{TARGET_PLATFORM}"
        program = folder / "resources" / "native-binary"
        program.mkdir(parents=True)
        write_exec(program / "claude", f'#!/bin/bash\necho "{held} $*"\n')
    command = script.group(1).replace("/config/extensions", str(tmp_path))
    launcher = write_exec(tmp_path / "claude", f"#!/bin/bash\n{command}\n")
    done = run([str(launcher), "-p", "two words"])
    assert done.stdout == f"{version} -p two words\n", done.stderr


@pytest.mark.parametrize(
    ("toolchain", "download", "saved_as", "sha_key"),
    [
        pytest.param(
            "node",
            "nodejs.org/dist/v{0}/node-v{0}-linux-x64.tar.xz",
            "/tmp/node.tar.xz",
            "node_sha256",
            id="node",
        ),
        pytest.param(
            "rust",
            "static.rust-lang.org/dist/rust-{0}-x86_64-unknown-linux-gnu.tar.xz",
            "/tmp/rust.tar.xz",
            "rust_sha256",
            id="rust",
        ),
        pytest.param(
            "rust",
            "static.rust-lang.org/dist/rust-src-{0}.tar.xz",
            "/tmp/rust-src.tar.xz",
            "rust_src_sha256",
            id="rust-src",
        ),
    ],
)
def test_a_toolchain_is_pinned_and_its_checksum_verified(
    toolchain: str, download: str, saved_as: str, sha_key: str
) -> None:
    defaults = load_defaults(ROLE)
    version = str(defaults[f"code_server_k8s_{toolchain}_version"])
    sha = str(defaults[f"code_server_k8s_{sha_key}"])
    assert _RELEASE.match(version), f"{version!r} is not an exact release"
    assert _SHA256.match(sha), f"{sha_key} is not 64 hex characters"
    rendered = _rendered_dockerfile()
    assert download.format(version) in rendered
    assert re.search(rf'echo "{sha}  {saved_as}" *\\?\s*\|\s*sha256sum -c', rendered), (
        f"the build does not verify {sha_key}"
    )


def test_cargo_writes_stay_off_the_backed_up_claim() -> None:
    # fact: k8s/roles/code-server/CLAUDE.md#Rust is one pinned toolchain with no rustup; cargo writes only to the config volume
    deployment = rendered_k8s_text("code-server", "deployment.yaml")
    for mount in BACKED_UP_MOUNTS:
        assert f"mountPath: {mount}\n" in deployment, (
            f"{mount} is no longer a mount in the rendered deployment; update BACKED_UP_MOUNTS"
        )
    assert not cargo_path_problems(_rendered_dockerfile(), BACKED_UP_MOUNTS)


def test_no_build_step_resolves_a_version_from_the_network() -> None:
    rendered = _rendered_dockerfile()
    back = [form for form in FLOATING_FORMS if form in rendered]
    assert not back, f"network-resolved build step(s) are back: {back}"


def test_the_rendered_build_verifies_every_extension() -> None:
    rendered = _rendered_dockerfile()
    for e in _pinned_extensions():
        assert e["url"] in rendered, (
            f"{e['name']}: pinned URL not in the rendered Dockerfile"
        )
        assert (
            f"{e['sha256']}  /opt/vsix/{e['name']}@{e['version']}.vsix" in rendered
        ), f"{e['name']}: no sha256sum check in the rendered Dockerfile"


def _entry(**overrides) -> dict:
    base = {
        "name": "charliermarsh.ruff",
        "version": "2026.82.0",
        "url": "https://open-vsx.org/api/charliermarsh/ruff/linux-x64/2026.82.0/file/x.vsix",
        "sha256": "b" * 64,
    }
    return {**base, **overrides}


@pytest.mark.parametrize(
    "broken",
    [
        {"version": "latest"},
        {"sha256": "abc"},
        {
            "url": "https://open-vsx.org/api/charliermarsh/ruff/linux-x64/2026.81.0/file/x.vsix"
        },
        {
            "url": "https://open-vsx.org/api/charliermarsh/ruff/alpine-arm64/2026.82.0/file/x.vsix"
        },
    ],
    ids=["floating-version", "short-hash", "url-names-other-version", "wrong-platform"],
)
def test_a_broken_extension_entry_is_flagged(broken: dict) -> None:
    assert extension_pin_problems([_entry(**broken)])


@pytest.mark.parametrize(
    "dockerfile",
    [
        "ENV CARGO_HOME=/config/.cargo\n",
        "ENV CARGO_HOME=/config/.cargo\nENV CARGO_TARGET_DIR=/config/workspace/target\n",
        "ENV CARGO_HOME=/config/.config/cargo\nENV CARGO_TARGET_DIR=/config/.cargo-target\n",
    ],
    ids=[
        "target-dir-unset",
        "target-dir-in-workspace",
        "cargo-home-in-backed-up-config",
    ],
)
def test_a_cargo_path_on_the_backed_up_claim_is_flagged(dockerfile: str) -> None:
    assert cargo_path_problems(dockerfile, BACKED_UP_MOUNTS)
