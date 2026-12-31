"""H3.9b: the host wait inside the landing -- the candidate at resolve, the render after CI,
the routes through `deploy_phase`, the step before the verdict and the verdict wording.

`host_wait`'s own behaviour (targets, transport, settle rule, deadline) is
`test_land_host_wait.py`. Here `pipeline.host_wait` is a fake (`install_host_wait`), so no
test renders a package or reaches Prometheus.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_wait_wiring.py
"""

from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib.host_wait import HostTarget

PI = HostTarget("daniel-pi0", armed=True)
PI_PACKAGE = "hosts/daniel-pi0/package.yml"


def _files(*paths: str) -> dict:
    return {
        "files,changedFiles,headRefOid": {
            "files": [{"path": p} for p in paths],
            "changedFiles": len(paths),
        }
    }


def _hosts_only(**kw) -> Fakes:
    """A PR that changes only the Pi's package: no tag, no plane, nothing self-applied."""
    return Fakes(gh_views=_files(PI_PACKAGE), derived=([], "pr"), **kw)


def _names(calls):
    return [c[0] for c in calls]


def test_a_truncated_file_list_still_renders_the_hosts(land_run):
    """`gh` cut the list short, so a host package may be among the paths it left out."""
    views = {
        "files,changedFiles,headRefOid": {
            "files": [{"path": "docs/x.md"}],
            "changedFiles": 137,
        }
    }
    fakes = Fakes(gh_views=views, derived=([], "fallback"), host_targets=[PI])
    _, _, _, calls, _ = land_run(["--since", "beefbeef"], fakes)
    assert "wait_for_hosts" in _names(calls)


def test_a_red_master_ci_never_renders(land_run):
    rc, _, _, calls, _ = land_run([], _hosts_only(await_ci=[(1, "red")]))
    assert rc == 1
    assert "host_targets" not in _names(calls)


def test_a_hosts_only_landing_deploys_nothing_and_waits_for_the_host(land_run):
    rc, out, _, calls, _ = land_run([], _hosts_only(host_targets=[PI]))
    assert (
        rc == 0
        and f"VERDICT: settled (PR #999, {MERGE_SHA}, tags: , hosts: daniel-pi0)" in out
    )
    # The render runs the merge commit's code, so nothing renders before its CI is read.
    assert _names(calls).index("host_targets") > _names(calls).index("await_ci")
    [wait] = [c for c in calls if c[0] == "wait_for_hosts"]
    assert wait[1][:2] == (["daniel-pi0"], MERGE_SHA)


def test_a_plane_with_host_targets_still_needs_a_hand_and_names_the_host(land_run):
    fakes = _hosts_only(host_targets=[PI], plane="`ansible-playbook x.yml`")
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 1 and "VERDICT: needs-manual-apply" in out
    assert "reaches no service tag, but is not done" in out
    assert "the package of daniel-pi0; this landing did not wait" in out
    assert "wait_for_hosts" not in _names(calls)


def test_a_tag_and_a_host_wait_on_the_promotion_then_the_host(land_run):
    fakes = Fakes(
        gh_views=_files("k8s/roles/sonarr/defaults/main.yml", PI_PACKAGE),
        host_targets=[PI],
    )
    rc, out, _, calls, _ = land_run([], fakes)
    assert rc == 0
    assert _names(calls).index("land_wait") < _names(calls).index("wait_for_hosts")
    assert _names(calls).index("wait_for_hosts") < _names(calls).index("gate")
    assert "services deployed" not in out
