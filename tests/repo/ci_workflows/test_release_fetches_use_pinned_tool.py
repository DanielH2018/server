"""Every GitHub release download in the workflows goes through `.github/actions/pinned-tool`.

The action restores the asset from an actions/cache keyed on the tool, version and sha256,
curls the release only on a cache miss with a retry window that outlasts a release-host outage,
and checks the digest on every run. Outside it, a step that curls a release download is a
problem unless `EXEMPT` names its job and the release repo it fetches with the reason, and so is
a download from any other host, which reads as that host
(`_release_fetch_census.py` says which invocations count), and so is
a third-party installer action. Every exempt fetch is held to the action's own cache, retry and
digest shape. A script a step runs is out of scope.

A tool homelab-tools pins has that one pin: the action reads it, and only `promote.yml` passes
a `version` or `sha256` of its own.

Run: uv run pytest tests/repo/ci_workflows/test_release_fetches_use_pinned_tool.py
"""

import re
from pathlib import Path

import pytest
from _helpers import REPO
from _release_fetch_census import UNRESOLVED, release_fetches
from _workflow_rows import load
from homelab_tool_fetch import TOOL_RETRY_WINDOW_S
from lib import yaml_fast
from lib.git_testing import scrubbed_env
from lib.json_types import as_object
from lib.proc_testing import run

ACTION = ".github/actions/pinned-tool/action.yml"
GITLEAKS_ACTION = ".github/actions/gitleaks/action.yml"
USES = "$/.github/actions/pinned-tool"
TOOLS_PACKAGE = "hosts/packages/homelab-tools/package.yml"
FETCH = re.compile(r"(?:^|[\s;&|(`])(?:curl|wget)\s|\bgh release download\b", re.M)
RETRY = re.compile(r"--retry (\d+)\b.*--retry-delay (\d+)\b")
INSTALLER = re.compile(r"setup-|install|/action@|-action@")

NO_CHECKOUT = (
    "checks out nothing (promote.yml's job table), so no local action reaches it"
)
GITLEAKS = (
    "gitleaks checks against the release's checksums.txt, so its version has one home in "
    "prek.toml"
)
FLUX = "fluxcd/flux2"
COSIGN = "sigstore/cosign"
GITLEAKS_REPO = "gitleaks/gitleaks"
# `test_an_exempt_inline_fetch_has_the_actions_shape` fails on a row whose job no longer fetches it.
EXEMPT = {
    ("promote.yml", "publish", FLUX): NO_CHECKOUT,
    ("promote.yml", "publish", COSIGN): NO_CHECKOUT,
    ("promote.yml", "tag", FLUX): NO_CHECKOUT,
    ("promote.yml", "settle", FLUX): NO_CHECKOUT,
    ("promote.yml", "reconcile", FLUX): NO_CHECKOUT,
    ("promote.yml", "reset-move", FLUX): NO_CHECKOUT,
    ("gitleaks", "gitleaks", GITLEAKS_REPO): GITLEAKS,
}
# release repo -> the tool name an inline fetch's `pinned/<tool>` path and `<TOOL>_*` pins use.
INLINE_TOOLS = {FLUX: "flux", COSIGN: "cosign", GITLEAKS_REPO: "gitleaks"}
# The pin the gitleaks action's cache key reads, which is prek.toml's rev.
GITLEAKS_PIN = "steps.gitleaks.outputs.version"
GITLEAKS_DIGEST = r"sha256sum -c --ignore-missing --strict checksums\.txt$"
# installer action -> why it stays.
INSTALLERS = {
    "astral-sh/setup-uv": "fetches uv into its own cache keyed on uv.lock",
    "actions/setup-python": "reads the runner's toolcache, then GitHub's versions manifest",
    "actions/setup-node": "reads the runner's toolcache, then nodejs.org's index",
}
# (file, job, tool) the census must find, so a reshaped workflow cannot pass empty.
KNOWN_CALLERS = {
    ("ci.yml", "flux_roundtrip", "flux"),
    ("ci.yml", "sops_manifest_type_proof", "flux"),
    ("ci.yml", "sops_manifest_type_proof", "sops"),
    ("ci.yml", "sops_manifest_type_proof", "kind"),
    ("ci.yml", "host_packages_build", "nfpm"),
    ("ci.yml", "hooks", "vale"),
    ("flux-deletion-drill.yml", "drill", "flux"),
    ("flux-deletion-drill.yml", "drill", "cosign"),
    ("flux-deletion-drill.yml", "drill", "kind"),
    ("flux-deletion-drill.yml", "drill", "sops"),
    ("pytest-tools", "pytest-tools", "sops"),
    ("pytest-tools", "pytest-tools", "dyff"),
    ("promote.yml", "promote", "cosign"),
    ("prune-artifacts.yml", "prune", "cosign"),
    ("render-diff.yml", "render-diff", "dyff"),
}


def _sources() -> dict[str, dict]:
    """Each workflow, and each composite action but pinned-tool read as a one-job workflow."""
    found: dict[str, dict] = {
        p.name: load(p.relative_to(REPO))
        for p in sorted((REPO / ".github/workflows").glob("*.yml"))
    }
    for action in sorted((REPO / ".github/actions").glob("*/action.yml")):
        if action != REPO / ACTION:
            name = action.parent.name
            steps = load(action.relative_to(REPO))["runs"]["steps"]
            found[name] = {"jobs": {name: {"steps": steps}}}
    return found


def _action_steps() -> list[dict]:
    return load(ACTION)["runs"]["steps"]


def installer_uses(sources: dict[str, dict]) -> set[str]:
    """Every third-party installer action a step runs, by name without its ref."""
    return {
        uses.split("@")[0]
        for workflow in sources.values()
        for job in (workflow.get("jobs") or {}).values()
        for step in job.get("steps") or []
        if INSTALLER.search(uses := str(step.get("uses", "")))
        and not uses.startswith(("$/", "./"))
    }


def callers(sources: dict[str, dict]) -> set[tuple[str, str, str]]:
    """Every (file, job, tool) whose step runs pinned-tool."""
    return {
        (name, job_name, str((step.get("with") or {}).get("tool")))
        for name, workflow in sources.items()
        for job_name, job in (workflow.get("jobs") or {}).items()
        for step in job.get("steps") or []
        if step.get("uses") == USES
    }


def fetch_problems(
    steps: list[dict],
    pins: tuple[str, ...] = (
        "inputs.tool",
        "steps.pin.outputs.version",
        "steps.pin.outputs.sha256",
    ),
    digest: str = r"\$SHA256 .*\| sha256sum -c --strict$",
) -> list[str]:
    """What a cache step and the fetch step after it lack of a cached, retried, checked fetch.

    Args:
        steps: The steps of one tool's fetch, the action's by default.
        pins: The expressions the cache key must read.
        digest: The pattern of the line that checks the download's sha256, up to its end, so a
            check that `|| true` follows does not match.
    """
    found = []
    cache = next(
        (s for s in steps if str(s.get("uses", "")).startswith("actions/cache@")), {}
    )
    key = str((cache.get("with") or {}).get("key", ""))
    for pin in pins:
        if pin not in key:
            found.append(f"the cache key does not read {pin}")
    fetch = next((s for s in steps if FETCH.search(str(s.get("run", "")))), {})
    run = str(fetch.get("run", ""))
    if not (cache and fetch) or steps.index(cache) > steps.index(fetch):
        found.append("no actions/cache step runs before the fetch")
    guard, miss = False, False
    for line in run.splitlines():
        text = line.strip()
        if text.startswith("if ") and "-f " in text:
            guard = True
        elif text == "else" and guard:
            miss = True
        elif text == "fi":
            guard = miss = False
        elif text.startswith("curl "):
            if not miss:
                found.append(f"curls outside the cache-miss branch: {text}")
            m = RETRY.search(text)
            if "--retry-all-errors" not in text or not m:
                found.append(f"curl retries only some errors: {text}")
            elif int(m[1]) * int(m[2]) < TOOL_RETRY_WINDOW_S:
                found.append(f"curl retries for under {TOOL_RETRY_WINDOW_S}s: {text}")
    if not re.search(digest, run, re.M):
        found.append("the fetch does not check the download's sha256")
    return found


def inline_problems(workflow: dict, job: str, repo: str) -> list[str]:
    """What a job's inline fetch from `repo` lacks of the action's cache, retry and digest check."""
    tool = INLINE_TOOLS[repo]
    steps = [
        s
        for s in workflow["jobs"][job]["steps"]
        if f"pinned/{tool}" in str(s.get("run", "")) + str(s.get("with", ""))
    ]
    if repo == GITLEAKS_REPO:
        return fetch_problems(steps, (GITLEAKS_PIN,), GITLEAKS_DIGEST)
    pin = tool.upper()
    return fetch_problems(
        steps,
        (f"env.{pin}_VERSION", f"env.{pin}_SHA256"),
        rf"\${pin}_SHA256 .*\| sha256sum -c --strict$",
    )


def _action_tools() -> set[str]:
    runs = (str(s.get("run", "")) for s in _action_steps())
    run = next(text for text in runs if FETCH.search(text))
    return set(re.findall(r"^\s*([a-z0-9-]+)\)$", run, re.M))


def test_the_action_fetches_from_a_pinned_cache_with_a_retried_digest_checked_curl():
    assert fetch_problems(_action_steps()) == []


@pytest.mark.parametrize(("file", "job", "repo"), sorted(EXEMPT))
def test_an_exempt_inline_fetch_has_the_actions_shape(file, job, repo):
    assert inline_problems(_sources()[file], job, repo) == []


def unknown_tools(
    sources: dict[str, dict], tools: set[str]
) -> set[tuple[str, str, str]]:
    """The callers naming a tool outside `tools`, which the action's `case` would exit 1 on."""
    return {c for c in callers(sources) if c[2] not in tools}


def test_every_caller_names_a_tool_the_action_fetches():
    tools = _action_tools()
    assert {c[2] for c in KNOWN_CALLERS} <= tools, f"the action's case reads as {tools}"
    sources = _sources()
    assert KNOWN_CALLERS <= callers(sources)
    unknown = unknown_tools(sources, tools)
    assert unknown == set(), f"pinned-tool has no release URL for {sorted(unknown)}"


def test_a_caller_naming_an_unknown_tool_is_flagged():
    sources = _sources()
    sources["ci.yml"]["jobs"]["flux_roundtrip"]["steps"].append(
        {"uses": USES, "with": {"tool": "helm"}}
    )
    assert unknown_tools(sources, _action_tools()) == {
        ("ci.yml", "flux_roundtrip", "helm")
    }


def test_no_release_fetch_runs_outside_the_action():
    found = release_fetches(_sources()) - set(EXEMPT)
    assert found == set(), f"fetch these through {USES}: {sorted(found)}"


def test_no_unlisted_installer_action_runs():
    assert installer_uses(_sources()) - set(INSTALLERS) == set()


NFPM = "goreleaser/nfpm"
NFPM_URL = f"https://github.com/{NFPM}/releases/download/fixture/nfpm.tar.gz"


@pytest.mark.parametrize(
    ("run", "sources"),
    [
        (f"mkdir -p d && curl -fsSLo d/f {NFPM_URL}", {NFPM}),
        (f"gh release download v1 -R {NFPM} -p 'nfpm_*'", {NFPM}),
        ('gh release download v1 --repo "$REPO" -p x', {UNRESOLVED}),
        (
            'curl -fsSLo f "https://github.com/${{ env.REPO }}/releases/download/v1/n"',
            {UNRESOLVED},
        ),
        ('u=https://dl.k8s.io/k\nwget -q "$u"', {"dl.k8s.io"}),
        # Neither redirect throws the body away.
        ("curl -fsSL -o k https://dl.k8s.io/k 2>/dev/null", {"dl.k8s.io"}),
        ("curl -fsSL https://dl.k8s.io/k | tar -xz > /dev/null", {"dl.k8s.io"}),
        (
            'curl -fsSLo a "${ENV_URL}checksums.txt"\ncurl -fsSLO https://dl.k8s.io/k',
            {"dl.k8s.io", NFPM},
        ),
    ],
    ids=[
        "a-release",
        "gh",
        "gh-with-no-literal-repo",
        "a-release-with-no-literal-repo",
        "another-host-in-a-variable",
        "stderr-discarded",
        "a-later-command-discarded",
        "a-release-the-jobs-env-names",
    ],
)
def test_an_inline_fetch_beside_an_exempt_one_is_flagged(run: str, sources: set[str]):
    workflows = _sources()
    publish = workflows["promote.yml"]["jobs"]["publish"]
    publish["env"] = {**(publish.get("env") or {}), "ENV_URL": NFPM_URL}
    publish["steps"].append({"run": run + "\n"})
    assert release_fetches(workflows) - set(EXEMPT) == {
        ("promote.yml", "publish", source) for source in sources
    }


def test_an_installer_action_is_flagged():
    sources = _sources()
    sources["ci.yml"]["jobs"]["flux_roundtrip"]["steps"].append(
        {"uses": "sigstore/cosign-installer@v4.0.0"}
    )
    assert installer_uses(sources) - set(INSTALLERS) == {"sigstore/cosign-installer"}


PROMOTE_FETCH = (".github/workflows/promote.yml", "publish", COSIGN)
GITLEAKS_FETCH = (GITLEAKS_ACTION, "gitleaks", GITLEAKS_REPO)
UNCHECKED = "does not check the download"


@pytest.mark.parametrize(
    ("fetch", "old", "new", "problem"),
    [
        (
            ACTION,
            "-${{ steps.pin.outputs.sha256 }}",
            "",
            "does not read steps.pin.outputs.sha256",
        ),
        (ACTION, 'if [[ -f "$download" ]]; then', "if true; then", "outside the cache"),
        (ACTION, "--retry 12", "--retry 3", "curl retries for under"),
        (ACTION, "--retry-all-errors ", "", "curl retries only some errors"),
        (ACTION, "| sha256sum -c --strict", "> /dev/null", UNCHECKED),
        (ACTION, "sum -c --strict", "sum -c --strict || true", UNCHECKED),
        (PROMOTE_FETCH, "-${{ env.COSIGN_SHA256 }}", "", "not read env.COSIGN_SHA256"),
        (
            PROMOTE_FETCH,
            "}}/pinned/cosign\n",
            "}}/elsewhere\n",
            "no actions/cache step",
        ),
        (PROMOTE_FETCH, "| sha256sum -c --strict", "> /dev/null", UNCHECKED),
        (PROMOTE_FETCH, "sum -c --strict", "sum -c --strict || true", UNCHECKED),
        (GITLEAKS_FETCH, "--strict checksums.txt", "--version", UNCHECKED),
        (GITLEAKS_FETCH, "checksums.txt\n", "checksums.txt || true\n", UNCHECKED),
    ],
)
def test_a_weakened_fetch_is_flagged(
    fetch: str | tuple[str, str, str], old: str, new: str, problem: str
):
    path, job, repo = (fetch, "", "") if isinstance(fetch, str) else fetch
    text = (REPO / path).read_text(encoding="utf-8")
    assert old in text, old
    doc: dict = as_object(yaml_fast.safe_load(text.replace(old, new)), path)
    if "runs" in doc:
        doc = {"jobs": {job: doc["runs"]}}
    found = (
        inline_problems(doc, job, repo)
        if repo
        else fetch_problems(doc["jobs"][job]["steps"])
    )
    assert any(problem in p for p in found), found


def _hosts_pins() -> dict[str, dict]:
    doc: dict = as_object(
        yaml_fast.safe_load((REPO / TOOLS_PACKAGE).read_text()), TOOLS_PACKAGE
    )
    return doc["tools"]


def _caller_steps(sources: dict[str, dict]) -> list[tuple[str, str, dict]]:
    """(file, job, `with`) of every step that runs pinned-tool."""
    return [
        (name, job_name, step.get("with") or {})
        for name, workflow in sources.items()
        for job_name, job in (workflow.get("jobs") or {}).items()
        for step in job.get("steps") or []
        if step.get("uses") == USES
    ]


def restated_pins(sources: dict[str, dict]) -> set[tuple[str, str, str]]:
    """Every (file, job, tool) passing a pin the action reads from homelab-tools itself."""
    return {
        (name, job, inputs["tool"])
        for name, job, inputs in _caller_steps(sources)
        if name != "promote.yml"
        and inputs["tool"] in _hosts_pins()
        and {"version", "sha256"} & set(inputs)
    }


def test_no_caller_restates_a_pin_the_hosts_hold():
    assert restated_pins(_sources()) == set()


def test_a_restated_pin_is_flagged():
    sources = _sources()
    sources["ci.yml"]["jobs"]["flux_roundtrip"]["steps"].append(
        {"uses": USES, "with": {"tool": "flux", "version": "v2.0.0"}}
    )
    assert restated_pins(sources) == {("ci.yml", "flux_roundtrip", "flux")}


def _read_pin(tmp_path: Path, tool: str, version: str = "") -> tuple[int, str]:
    """The action's pin step, run as the runner runs it: its exit code and its outputs."""
    script = next(s["run"] for s in _action_steps() if s.get("id") == "pin")
    output = tmp_path / "output"
    output.write_text("")
    env = scrubbed_env(TOOL=tool, VERSION=version, SHA256="", GITHUB_OUTPUT=str(output))
    done = run(["bash", "-c", script], cwd=REPO, env=env)
    return done.returncode, output.read_text()


def test_the_pin_step_reads_the_hosts_pin_for_every_caller_that_passes_none(tmp_path):
    tools = {w["tool"] for _, _, w in _caller_steps(_sources()) if "version" not in w}
    assert {"flux", "nfpm", "vale", "cosign", "sops", "dyff"} <= tools
    native = run(["dpkg", "--print-architecture"], check=True).stdout.strip()
    for tool in sorted(tools):
        arch = native if tool in {"sops", "dyff"} else "amd64"
        pin = _hosts_pins()[tool][arch]
        assert _read_pin(tmp_path, tool) == (
            0,
            f"version={pin['version']}\nsha256={pin['sha256']}\n",
        ), tool


@pytest.mark.parametrize(
    ("tool", "version"),
    [("helm", ""), ("flux", "v2.0.0")],
    ids=["a-tool-the-hosts-do-not-pin", "a-version-with-no-digest"],
)
def test_the_pin_step_stops_on_a_pin_it_cannot_complete(tmp_path, tool, version):
    assert _read_pin(tmp_path, tool, version) == (1, "")
