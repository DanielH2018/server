"""Properties of `host_wait.settled` over generated targets and Prometheus states.

A target whose own package changes settles on the host package's applied SHA. A target the
merge reaches only through shared packages settles on the installed SHA of every package in
its `via`, whatever the host package's applied SHA reads. The property tests run under the
profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_settle_properties.py
"""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.host_wait import HostReads, HostState, HostTarget, settled

MERGE = "a" * 40
DESCENDANT = "d" * 12
COVERING = {MERGE[:12], DESCENDANT}
PACKAGES = ["homelab-tools", "homelab-updater", "homelab-extra"]


def _git(*args, cwd=None, check=True):
    """`merge-base --is-ancestor MERGE <sha>` holds only for DESCENDANT."""
    return SimpleNamespace(returncode=0 if args[-1] == DESCENDANT else 1, stdout="")


READS = HostReads(git=_git)
_sha = st.sampled_from([MERGE[:12], DESCENDANT, "c" * 12, "not-hex"])
_shas = st.lists(_sha, max_size=3)
_states = st.builds(
    HostState,
    applied=_shas,
    installed=st.dictionaries(st.sampled_from(PACKAGES), _shas),
    reconcile_ok=st.sampled_from([None, 0.0, 1.0]),
)
_via = st.frozensets(st.sampled_from(PACKAGES))


def _covered(shas: list[str]) -> bool:
    return any(sha in COVERING for sha in shas)


@given(_via, _states)
def test_settled_reads_the_via_packages_installed_shas_or_else_the_applied_sha(
    via, state
):
    target = HostTarget("daniel-box", via=via)
    if via:
        expected = all(_covered(state.installed.get(name, [])) for name in via)
    else:
        expected = _covered(state.applied)
    assert settled(target, state, MERGE, Path("/p"), READS) == (
        state.reconcile_ok == 1 and expected
    )


@given(_via.filter(bool), _states, _shas)
def test_a_shared_package_target_ignores_the_host_package_s_applied_sha(
    via, state, applied
):
    target = HostTarget("daniel-box", via=via)
    assert settled(target, state, MERGE, Path("/p"), READS) == settled(
        target, replace(state, applied=applied), MERGE, Path("/p"), READS
    )
