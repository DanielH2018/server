"""pihole's sibling guard: the Job that holds instance 1's Flux roll while pihole-2 serves nothing.

The script tests run `pihole_sibling_guard.main` against `Slices`, a fixture API server that
answers each EndpointSlice list from a queue per Service, so a test can script pihole-2 coming
back mid-wait. The render tests render a copy of the role, so an edit reaches the guard as the
renderer emits it. The guard runs before `pihole`, from `k8s/roles/pihole/builder.py:precheck`, whose ordering
test_pihole_precheck.py checks (#5719). Its RBAC is tested against the script's calls in
tests/k8s/rbac/test_rbac_against_rest_script.py.

Run: uv run pytest k8s/roles/pihole/tests/test_pihole_sibling_guard.py
"""

import shutil
from collections.abc import Mapping, Sequence

import pytest

import pihole_sibling_guard
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import SECRETS
from lib.role_files import cluster_vars_source_path
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from lib.tag_kinds import PRECHECK, VERIFY

TAG = "pihole"
NAMESPACE = "homelab"
ENV = {
    "GUARD_NAMESPACE": NAMESPACE,
    "GUARD_INSTANCE_SERVICE": "pihole",
    "GUARD_SIBLING_SERVICE": "pihole-2-web",
    "GUARD_WAIT_SECONDS": "300",
    "PIHOLE_INSTANCE_1_ROLL_DIGEST8": "abcd1234",
}
READY = {"addresses": ["10.42.0.7"], "conditions": {"ready": True}}
NOT_READY = {"addresses": ["10.42.0.7"], "conditions": {"ready": False}}
# Inside its grace period: the API may still report it ready.
TERMINATING = {
    "addresses": ["10.42.0.7"],
    "conditions": {"ready": True, "terminating": True},
}


def _list(*endpoints: Mapping) -> dict:
    """One EndpointSlice list holding one slice with `endpoints`, or no slice for none."""
    return {"items": [{"endpoints": list(endpoints)}] if endpoints else []}


# The empty slice the EndpointSlice controller keeps for a Service with no endpoints.
PLACEHOLDER = {"items": [{"endpoints": None}]}


class Slices(pihole_sibling_guard.Kube):
    """A fixture API server: each Service's list answers come off its own queue.

    The last answer in a queue repeats once the queue runs dry, so a sibling that never comes
    back is one answer.
    """

    def __init__(
        self,
        instance: list[dict],
        sibling: list[dict],
        statuses: Sequence[int] = (200,),
    ):
        super().__init__("https://api", "token")
        self.answers = {"pihole": instance, "pihole-2-web": sibling}
        # One status per read, across both Services, the last repeating like an answer.
        self.statuses = list(statuses)
        self.reads: list[str] = []

    def get(self, path: str) -> tuple[int, dict]:
        for service, queue in self.answers.items():
            if path == pihole_sibling_guard.slices_path(NAMESPACE, service):
                self.reads.append(service)
                statuses = self.statuses
                status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
                if status != 200:
                    return status, {"message": "endpointslices is forbidden"}
                return 200, queue.pop(0) if len(queue) > 1 else queue[0]
        raise AssertionError(f"unexpected read {path}")


class Clock:
    """A monotonic clock that `sleep` advances, so a 300s wait runs in no time."""

    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def _main(kube: Slices) -> int:
    clock = Clock()
    return pihole_sibling_guard.main([], ENV, kube, clock.sleep, clock)


@pytest.mark.parametrize(
    "endpoint",
    [READY, {"addresses": ["10.42.0.7"]}],
    ids=["ready", "readiness-unstated"],
)
def test_a_ready_sibling_lets_instance_1_roll(endpoint, capsys):
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    kube = Slices([_list(READY)], [_list(endpoint)])
    assert _main(kube) == 0
    assert "pihole-2-web has 1 ready endpoint(s), so pihole may roll" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "sibling",
    [_list(), PLACEHOLDER, _list(NOT_READY), _list(TERMINATING)],
    ids=["no-slice", "placeholder", "not-ready", "terminating"],
)
def test_a_sibling_with_no_ready_endpoint_holds_instance_1(sibling, capsys):
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    kube = Slices([_list(READY)], [sibling])
    assert _main(kube) == 1
    assert (
        "pihole-2-web had no ready endpoint for 300s, so rolling pihole would leave the LAN "
        "with no resolver" in capsys.readouterr().err
    )
    # It polled through the wait rather than failing on the first read.
    assert kube.reads.count("pihole-2-web") > 1


def test_a_sibling_that_comes_back_inside_the_wait_lets_instance_1_roll():
    kube = Slices([_list(READY)], [_list(), _list(NOT_READY), _list(READY)])
    assert _main(kube) == 0
    assert kube.reads == ["pihole", "pihole-2-web", "pihole-2-web", "pihole-2-web"]


def test_a_first_apply_passes_without_reading_the_sibling(capsys):
    """No slice for `pihole`: pihole-2 exists only after `pihole-deferred`, which waits on `pihole`."""
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    kube = Slices([_list()], [_list()])
    assert _main(kube) == 0
    assert kube.reads == ["pihole"]
    assert "pihole has no EndpointSlice, so this is its first apply" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "instance", [PLACEHOLDER, _list(NOT_READY)], ids=["placeholder", "not-ready"]
)
def test_an_instance_1_serving_nothing_still_waits_on_the_sibling(instance):
    """Only a missing slice is a first apply; a Service with no ready pod is held too."""
    kube = Slices([instance], [_list()])
    assert _main(kube) == 1
    assert kube.reads.count("pihole-2-web") > 1


def test_an_api_error_fails_at_once(capsys):
    kube = Slices([_list(READY)], [_list(READY)], statuses=[403])
    assert _main(kube) == 1
    assert kube.reads == ["pihole"]
    assert "answered HTTP 403: endpointslices is forbidden" in capsys.readouterr().err


@pytest.mark.parametrize("status", [0, 429, 503], ids=["no-answer", "429", "503"])
def test_a_transient_read_is_retried_inside_the_wait(status):
    """An API blip must not fail a guard whose sibling is serving: its name would not change."""
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    kube = Slices([_list(READY)], [_list(READY)], statuses=[200, status, status, 200])
    assert _main(kube) == 0
    assert kube.reads == ["pihole", "pihole-2-web", "pihole-2-web", "pihole-2-web"]


def test_a_read_that_never_answers_fails_at_the_end_of_the_wait(capsys):
    kube = Slices([_list(READY)], [_list(READY)], statuses=[200, 0])
    assert _main(kube) == 1
    assert "pihole-2-web's EndpointSlices got no answer" in capsys.readouterr().err
    assert kube.reads.count("pihole-2-web") > 1


def test_a_transport_error_reads_as_no_answer():
    """`open_url` re-raises a read timeout or a reset; `get` turns it into status 0."""

    def opener(request, timeout):
        raise TimeoutError("timed out")

    kube = pihole_sibling_guard.Kube("https://api", "token", opener)
    assert kube.get("/apis") == (0, {"message": "TimeoutError('timed out')"})


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


def _render_copy(tmp_path, stubs, edit=None) -> cluster.RenderedTag:
    """The render of a copy of the role.

    `edit(role)` changes the copied role first.
    """
    tree = tmp_path
    role = tree / "k8s" / "roles" / TAG
    shutil.copytree(K8S_ROLES / TAG, role)
    (tree / "secrets").mkdir()
    shutil.copy(SECRETS / "cluster-vars.source", tree / "secrets")
    if edit:
        edit(role)
    return cluster.render_tag(TAG, stubs, roles=tree / "k8s" / "roles")


@pytest.fixture(scope="module")
def guard_tag(stubs, tmp_path_factory) -> cluster.RenderedTag:
    return _render_copy(tmp_path_factory.mktemp("guard"), stubs)


@pytest.fixture(scope="module")
def guard_render(guard_tag) -> dict[str, str]:
    return guard_tag.kinds[PRECHECK]


def _guard_docs(files: dict[str, str]) -> list[dict]:
    return [
        as_object(doc, name)
        for name, text in sorted(files.items())
        if name != cluster.KUSTOMIZATION
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


def _jobs(files: dict[str, str]) -> dict[str, dict]:
    return {
        doc["metadata"]["name"].rsplit("-", 1)[0]: doc
        for name, text in files.items()
        for doc in _guard_docs({name: text})
        if doc["kind"] == "Job"
    }


def _env(job: dict) -> dict[str, str]:
    (container,) = job["spec"]["template"]["spec"]["containers"]
    return {env["name"]: env.get("value") for env in container["env"]}


def test_the_guard_ships_its_identity_and_a_job_that_never_retries(guard_render):
    """test_pihole_precheck.py checks the Job census rows in `pihole-precheck` (#5719)."""
    docs = _guard_docs(guard_render)
    assert sorted(doc["kind"] for doc in docs) == [
        "ConfigMap",
        "Job",
        "Role",
        "RoleBinding",
        "ServiceAccount",
    ]
    (job,) = [doc for doc in docs if doc["kind"] == "Job"]
    assert job["spec"]["backoffLimit"] == 0


def test_the_guard_reads_the_two_single_instance_services(guard_tag, guard_render):
    """`pihole-dns` selects both instances, so instance 1's own endpoint would satisfy it."""
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    env = _env(_jobs(guard_render)["pihole-sibling-guard"])
    assert (env["GUARD_INSTANCE_SERVICE"], env["GUARD_SIBLING_SERVICE"]) == (
        "pihole",
        "pihole-2-web",
    )
    services = {
        doc["metadata"]["name"]: doc["spec"]["selector"]
        for name, text in guard_tag.files.items()
        for doc in _guard_docs({name: text})
        if doc["kind"] == "Service"
    }
    assert services["pihole"]["instance"] == "pihole"
    assert services["pihole-2-web"]["instance"] == "pihole-2"


def _edit(name: str, old: str, new: str):
    def edit(role) -> None:
        path = role / name
        text = path.read_text()
        assert old in text, name
        path.write_text(text.replace(old, new))

    return edit


def _rotate_the_password(role) -> None:
    source = cluster_vars_source_path(role)
    lines = source.read_text().splitlines()
    (row,) = [n for n, line in enumerate(lines) if line.startswith("pihole_password ")]
    key, _digest, *rest = lines[row].split()
    lines[row] = " ".join([key, "0" * 64, *rest])
    source.write_text("\n".join(lines) + "\n")


# Each edit, and whether it rolls instance 1 under Flux.
EDITS = {
    "instance-1-deployment": (
        _edit("builder.py", 'ctx["pihole_k8s_claim"]', '"pihole-etc-moved"'),
        True,
    ),
    "shared-config": (
        _edit(
            "templates/config/pihole-dnsmasq.conf.j2", "\n", "\n# a dnsmasq-only edit\n"
        ),
        True,
    ),
    "instance-2-deployment": (
        _edit("builder.py", 'ctx["pihole_k8s_claim_2"]', '"pihole-etc-2-moved"'),
        False,
    ),
    "secret-key": (
        _edit(
            "builder.py",
            '{"FTLCONF_webserver_api_password": f"{ctx[\'pihole_password\']}"}',
            '{"FTLCONF_webserver_api_password": f"{ctx[\'pihole_password\']}", "EXTRA": "x"}',
        ),
        True,
    ),
    "rotation": (_rotate_the_password, True),
}


@pytest.mark.parametrize("case", sorted(EDITS))
def test_the_guard_renames_exactly_when_instance_1_rolls(
    case, stubs, guard_tag, tmp_path
):
    """An instance-2-only fix keeps the name, so a down pihole-2 cannot hold its own fix."""
    # fact: k8s/roles/pihole/CLAUDE.md#The sibling guard and its break-glass
    edit, renames = EDITS[case]
    after = _render_copy(tmp_path, stubs, edit)
    # The gravity Job reads every roll input of both instances, so it shows the edit reached
    # the render.
    gravity_renamed = (
        _jobs(after.kinds[VERIFY])["pihole-gravity"]
        != _jobs(guard_tag.kinds[VERIFY])["pihole-gravity"]
    )
    assert gravity_renamed
    renamed = (
        _jobs(after.kinds[PRECHECK])["pihole-sibling-guard"]["metadata"]["name"]
        != _jobs(guard_tag.kinds[PRECHECK])["pihole-sibling-guard"]["metadata"]["name"]
    )
    assert renamed is renames
