"""`homelab-tools` renders pins, not bytes: one tree per architecture, each tool at a private path.

ADR-0029 records the `homelab-tools` pins. The real package holds
`/usr/lib/homelab/bin/sops` and `/usr/lib/homelab/bin/chezmoi` as named members. The spec cannot
name another install path, so the reject fixtures below are the ways a tool could end up
elsewhere or unpinned.

Run: uv run pytest scripts/renderer/tests/host/test_renderer_host_tools.py
"""

import json
import re

import pytest

from lib import yaml_fast
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.cluster import RenderRefused
from deploy_tools.land_lib.host_shared import HOST_ARCHES
from renderer.renderer_lib.host_tools import ARCHES, BIN_DIR, PINS_FILE
from lib.json_types import as_object
from lib.repo_paths import REPO

NAMED_MEMBERS = frozenset(
    {
        f"{BIN_DIR}/{t}"
        for t in (
            "sops",
            "chezmoi",
            "nfpm",
            "node-exporter",
            "uv",
            "flux",
            "vale",
            "coredns",
            "dyff",
            "cosign",
        )
    }
)
# nfpm and uv name the amd64 build x86_64, Vale names it 64-bit, and uv names the arm64 build
# aarch64.
UPSTREAM_ARCH = {"amd64": ("x86_64", "64-bit"), "arm64": ("aarch64",)}
# daniel-pi is the one arm64 host, so the arm64 package ships what its packages name.
ARM64_TOOLS = frozenset({"node-exporter", "sops"})
TOOL_PATH = re.compile(rf"{re.escape(BIN_DIR)}/([a-z0-9][a-z0-9-]*)")
DIGEST = "a" * 64
PACKAGE_SPEC = REPO / "hosts/packages/homelab-tools/package.yml"


def missing_named_members(package) -> list[str]:
    """Each named member the package does not install, sorted."""
    return sorted(NAMED_MEMBERS - set(package.installed_paths()))


def pin(version: str = "v1.2.3", **extra) -> dict:
    return {
        "version": version,
        "sha256": DIGEST,
        "url": "https://example.invalid/{version}/x-{bare}",
        **extra,
    }


def spec(**tools: dict) -> dict:
    """A package spec whose tools each pin `pin()` for both architectures."""
    return {"tools": {name: {a: pin() for a in ARCHES} for name in tools or ["sops"]}}


def render(hosts, package: dict, where: str = "packages/homelab-tools"):
    root = hosts(package, where=where)
    name = where.rsplit("/", 1)[-1]
    if where.startswith("packages/"):
        return host_mode.render_package(name, root)
    return host_mode.render_host(name, root)


def test_the_real_package_installs_its_tools_under_the_private_bin_dir():
    package = host_mode.render_package("homelab-tools")
    assert missing_named_members(package) == []
    assert not any(path.startswith("/usr/local/") for path in package.installed_paths())


def test_a_package_that_moves_sops_is_missing_a_named_member(hosts):
    # The fixture installs every other named tool at its path and sops under another tool name.
    package = render(
        hosts,
        {
            "tools": {
                "chezmoi": dict.fromkeys(ARCHES, pin()),
                "nfpm": dict.fromkeys(ARCHES, pin()),
                "node-exporter": dict.fromkeys(ARCHES, pin()),
                "uv": dict.fromkeys(ARCHES, pin()),
                "flux": dict.fromkeys(ARCHES, pin()),
                "vale": dict.fromkeys(ARCHES, pin()),
                "coredns": dict.fromkeys(ARCHES, pin()),
                "dyff": dict.fromkeys(ARCHES, pin()),
                "cosign": dict.fromkeys(ARCHES, pin()),
                "sops-old": dict.fromkeys(ARCHES, pin()),
            }
        },
    )
    assert missing_named_members(package) == [f"{BIN_DIR}/sops"]


def test_a_render_writes_one_tree_per_architecture_with_its_own_pins(tmp_path):
    out = tmp_path / "out"
    package = host_mode.render_package("homelab-tools")
    host_mode.write_packages([package], out)
    for arch in ARCHES:
        tree = out / "packages" / "homelab-tools" / arch
        nfpm: dict = as_object(
            yaml_fast.safe_load((tree / "nfpm.yaml").read_text()), "nfpm.yaml"
        )
        assert nfpm["arch"] == arch
        shipped = {
            "amd64": {member.rsplit("/", 1)[-1] for member in NAMED_MEMBERS},
            "arm64": ARM64_TOOLS,
        }[arch]
        assert {c["dst"] for c in nfpm["contents"]} == {
            f"{BIN_DIR}/{tool}" for tool in shipped
        }
        pins = json.loads((tree / PINS_FILE).read_text())
        assert set(pins) == shipped
        assert all(
            arch in p["url"] or any(a in p["url"] for a in UPSTREAM_ARCH[arch])
            for p in pins.values()
        )
        # The render carries pins and no bytes.
        assert not (tree / "root").exists()


def test_a_package_without_tools_keeps_one_tree_and_arch_all(tmp_path):
    out = tmp_path / "out"
    host_mode.write_packages([host_mode.render_package("homelab-updater")], out)
    nfpm: dict = as_object(
        yaml_fast.safe_load((out / "packages/homelab-updater/nfpm.yaml").read_text()),
        "nfpm.yaml",
    )
    assert nfpm["arch"] == "all"
    assert not (out / "packages/homelab-updater" / PINS_FILE).exists()


def test_the_pi_package_depends_on_homelab_tools():
    assert "homelab-tools" in host_mode.render_host("daniel-pi").depends


def arm64_scope_problems(
    packages: list, shipped: set[str], pinned: set[str]
) -> list[str]:
    """Each way the arm64 tool list differs from the pinned tools `packages` name by path."""
    named = {
        tool
        for package in packages
        for content, _ in package.files.values()
        for tool in TOOL_PATH.findall(content.decode(errors="replace"))
    } & pinned
    return [
        *(
            f"{tool} is named by a Pi package and not shipped"
            for tool in sorted(named - shipped)
        ),
        *(
            f"{tool} is shipped and no Pi package names it"
            for tool in sorted(shipped - named)
        ),
    ]


def pi_packages() -> list:
    arm64_hosts = [host for host, arch in HOST_ARCHES.items() if arch == "arm64"]
    assert arm64_hosts == ["daniel-pi", "daniel-pi5"]
    return [
        *(host_mode.render_host(host) for host in arm64_hosts),
        host_mode.render_package("homelab-updater"),
    ]


def test_the_arm64_package_ships_exactly_the_tools_the_pi_names_is_clean():
    tools = host_mode.render_package("homelab-tools").tools
    shipped = {tool for tool, arches in tools.items() if "arm64" in arches}
    assert shipped == ARM64_TOOLS
    assert arm64_scope_problems(pi_packages(), shipped, set(tools)) == []


def test_ci_runs_each_arm64_tool_on_the_arm64_runner():
    loop = re.search(
        r"for tool in ([^;]+); do", (REPO / ".github/workflows/ci.yml").read_text()
    )
    assert loop and set(loop.group(1).split()) == ARM64_TOOLS


def test_an_arm64_list_that_adds_or_drops_a_tool_is_flagged():
    pinned = set(host_mode.render_package("homelab-tools").tools)
    assert arm64_scope_problems(pi_packages(), {"sops", "coredns"}, pinned) == [
        "node-exporter is named by a Pi package and not shipped",
        "coredns is shipped and no Pi package names it",
    ]


def test_tools_on_narrows_one_architecture_and_leaves_the_other_whole(hosts, tmp_path):
    package = render(hosts, {**spec(sops={}, uv={}), "tools_on": {"arm64": ["sops"]}})
    assert {tool: sorted(arches) for tool, arches in package.tools.items()} == {
        "sops": ["amd64", "arm64"],
        "uv": ["amd64"],
    }
    host_mode.write_packages([package], tmp_path / "out")
    tree = tmp_path / "out/packages/homelab-tools/arm64"
    nfpm: dict = as_object(
        yaml_fast.safe_load((tree / "nfpm.yaml").read_text()), "nfpm.yaml"
    )
    assert [c["dst"] for c in nfpm["contents"]] == [f"{BIN_DIR}/sops"]
    assert set(json.loads((tree / PINS_FILE).read_text())) == {"sops"}


@pytest.mark.parametrize(
    ("tools_on", "message"),
    [
        pytest.param(["sops"], "not a mapping", id="a-list"),
        pytest.param({"riscv64": ["sops"]}, "not a mapping", id="architecture-unknown"),
        pytest.param({"arm64": []}, "non-empty list", id="nothing-shipped"),
        pytest.param({"arm64": "sops"}, "non-empty list", id="a-bare-name"),
        pytest.param({"arm64": ["sops", "sops"]}, "distinct", id="a-repeat"),
        pytest.param({"arm64": ["flux"]}, "does not pin", id="tool-not-pinned"),
        pytest.param(
            {"amd64": ["sops"], "arm64": ["sops"]},
            "uv on no architecture",
            id="tool-shipped-nowhere",
        ),
    ],
)
def test_a_tools_on_that_is_malformed_or_strands_a_tool_is_refused(
    hosts, tools_on, message
):
    with pytest.raises(RenderRefused, match=message):
        render(hosts, {**spec(sops={}, uv={}), "tools_on": tools_on})


def test_tools_on_without_tools_is_refused(hosts):
    with pytest.raises(RenderRefused, match="tools is not a non-empty mapping"):
        render(
            hosts, {"tools_on": {"arm64": ["sops"]}}, where="packages/homelab-updater"
        )


def test_a_valid_fixture_renders_and_expands_both_placeholders(hosts):
    package = render(hosts, spec())
    assert (
        package.tools["sops"]["arm64"].url == "https://example.invalid/v1.2.3/x-1.2.3"
    )


def test_a_member_one_directory_down_renders(hosts):
    package = spec()
    package["tools"]["sops"]["amd64"]["member"] = "uv-x/uv"
    assert render(hosts, package).tools["sops"]["amd64"].member == "uv-x/uv"


def test_a_member_expands_the_version_placeholders(hosts):
    package = spec()
    package["tools"]["sops"]["amd64"]["member"] = "x-{bare}.linux/x"
    assert render(hosts, package).tools["sops"]["amd64"].member == "x-1.2.3.linux/x"


def test_a_member_with_another_placeholder_is_refused(hosts):
    package = spec()
    package["tools"]["sops"]["amd64"]["member"] = "x-{arch}/x"
    with pytest.raises(RenderRefused, match="member"):
        render(hosts, package)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(
            lambda t: t["sops"]["amd64"].update(dst="/usr/local/bin/sops"),
            "an entry holds only",
            id="install-path-on-path",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(url="http://example.invalid/x"),
            "must be https",
            id="plain-http",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(url="https://example.invalid/{arch}"),
            "may hold only",
            id="unknown-placeholder",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(sha256="ABC"),
            "64 lowercase hex",
            id="short-digest",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(version="latest"),
            "is not vX.Y.Z",
            id="floating-version",
        ),
        pytest.param(
            lambda t: t["sops"]["arm64"].update(version="v1.2.4"),
            "different versions per architecture",
            id="versions-differ",
        ),
        pytest.param(
            lambda t: t["sops"].pop("arm64"),
            "not exactly",
            id="architecture-missing",
        ),
        pytest.param(
            lambda t: t["sops"].update(riscv64=pin()),
            "not exactly",
            id="architecture-unknown",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(member="../sops"),
            "not a plain file name",
            id="member-escapes",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(member="a/b/c"),
            "not a plain file name",
            id="member-two-directories-deep",
        ),
        pytest.param(
            lambda t: t["sops"]["amd64"].update(member="a/../sops"),
            "not a plain file name",
            id="member-escapes-after-a-directory",
        ),
        pytest.param(
            lambda t: t.update({"a/b": t.pop("sops")}),
            "not a plain name",
            id="tool-name-with-slash",
        ),
    ],
)
def test_a_tool_spec_that_would_misplace_or_leave_a_binary_unpinned_is_refused(
    hosts, change, message
):
    package = spec()
    change(package["tools"])
    with pytest.raises(RenderRefused, match=message):
        render(hosts, package)


def test_a_host_package_lists_no_tools(hosts):
    with pytest.raises(RenderRefused, match="a host package lists no tools"):
        render(hosts, spec(), where="daniel-pi")


def test_a_file_entry_cannot_install_over_a_tool(hosts):
    package = {
        **spec(),
        "files": [{"src": "x", "dst": f"{BIN_DIR}/sops", "mode": "0755"}],
    }
    root = hosts(package, where="packages/homelab-tools")
    (root / "packages/homelab-tools/x").write_text("x")
    with pytest.raises(RenderRefused, match="two files install"):
        host_mode.render_package("homelab-tools", root)


RELEASE_TAG = re.compile(r"^https://github\.com/[^/]+/[^/]+/releases/download/([^/]+)/")
# Every tool the spec fetches from a GitHub release; the census below must find each one.
RELEASE_TOOLS = frozenset(
    {"sops", "chezmoi", "node-exporter", "flux", "coredns", "nfpm", "uv"}
)


def release_tag_problem(url: str) -> str | None:
    """Why a GitHub release URL would 404 Renovate's digest lookup, or None.

    Renovate's github-release-attachments datasource fetches the release whose tag is the
    pinned `version` exactly, so the URL's tag segment must be `{version}`, never `v{bare}`.
    """
    tag = RELEASE_TAG.match(url)
    if tag and tag.group(1) != "{version}":
        return f"release tag segment {tag.group(1)!r} is not {{version}}"
    return None


def test_a_release_url_tagged_by_version_is_clean():
    url = "https://github.com/o/r/releases/download/{version}/r-{bare}.tar.gz"
    assert release_tag_problem(url) is None


def test_a_release_url_tagged_by_bare_version_is_flagged():
    url = "https://github.com/o/r/releases/download/v{bare}/r-{bare}.tar.gz"
    assert release_tag_problem(url) == "release tag segment 'v{bare}' is not {version}"


def test_every_real_release_url_names_its_tag_as_the_pinned_version():
    raw: dict = as_object(yaml_fast.safe_load(PACKAGE_SPEC.read_text()), "package spec")
    found, problems = set(), []
    for tool, arches in raw["tools"].items():
        for arch, pin in arches.items():
            if RELEASE_TAG.match(pin["url"]):
                found.add(tool)
            if problem := release_tag_problem(pin["url"]):
                problems.append(f"{tool}/{arch}: {problem}")
    assert found >= RELEASE_TOOLS, sorted(RELEASE_TOOLS - found)
    assert not problems, problems


def test_the_real_spec_pins_one_version_per_tool_with_a_digest_per_architecture():
    raw: dict = as_object(yaml_fast.safe_load(PACKAGE_SPEC.read_text()), "package spec")
    for tool, arches in raw["tools"].items():
        assert set(arches) == set(ARCHES), tool
        assert len({a["version"] for a in arches.values()}) == 1, tool
        assert len({a["sha256"] for a in arches.values()}) == len(ARCHES), tool
