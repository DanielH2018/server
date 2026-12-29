"""`chained_timeout.promote_timeout`: how long `promote.py verify` waits, as clean/flagged pairs.

Each bundle is built from the renderer's own `tag_kustomization`, as `test_verify_promotion.py`
builds its bundles, and shares that module's fixtures.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_chained_timeout.py
"""

import random
import re

import pytest
from _k8s_render import render_role_template
from _published_render import published_files
from test_verify_promotion import CHANGED, PROD, T, Clock, ks, ok, reads

from deploy_tools import chained_timeout as ct
from deploy_tools.changed_set import SOAK
from deploy_tools.promote_lib import verify_promotion as vp
from lib import yaml_fast
from lib.json_types import as_object
from lib.git import git_stdout
from lib.repo_paths import REPO


TEN_M = 10 * 60
# The OCIRepository interval and the 2m `retryInterval` the renderer writes.
TAIL = ct.OCI_INTERVAL_S + 2 * 60
HOP = ct.REQUEUE_DEPENDENCY_S


def docs(*kustomizations: str) -> list[dict]:
    return [as_object(yaml_fast.safe_load(k), "kustomization") for k in kustomizations]


def test_a_changed_tag_and_its_deferred_dependent_chain_two_timeouts_a_hop_and_a_round():
    """bento-pdf at the manifests role's 10m rollout timeout, with its `-deferred`."""
    assert vp.expected_set(CHANGED, PROD).timeout_s == 2 * TEN_M + HOP + TEN_M + TAIL


def test_a_three_kustomization_chain_counts_three_timeouts_two_hops_and_one_round():
    chain = docs(ks("a"), ks("b", "a"), ks("c", "b"))
    assert (
        ct.promote_timeout(chain, {"a", "b", "c"}) == 3 * TEN_M + 2 * HOP + TEN_M + TAIL
    )


def test_an_unchanged_ancestor_adds_one_hop_and_no_timeout():
    chain = docs(ks("cluster-vars", timeout="20m"), ks("a", "cluster-vars"))
    assert ct.promote_timeout(chain, {"a"}) == HOP + TEN_M + TEN_M + TAIL


def test_eleven_changed_names_with_one_longer_get_grahams_bound_not_three_rounds():
    """t0's 15m among ten 10m names: 100m / 5 + 15m = 35m of queue, where three rounds of
    15m gave 45m. An unchanged Kustomization with a larger timeout adds nothing."""
    names = [f"t{i}" for i in range(11)]
    bundle = docs(
        *(ks(n) for n in names[1:]), ks("t0", timeout="15m"), ks("idle", timeout="50m")
    )
    found = ct.promote_timeout(bundle, set(names), concurrent=5)
    assert found == 15 * 60 + (10 * TEN_M // 5 + 15 * 60) + TAIL


def test_a_uniform_bundle_keeps_rounds_times_the_largest():
    """Ten 10m names fill two rounds, where Graham's bound gives 9 * 10m / 5 + 10m = 28m."""
    assert ct.queueing_s([TEN_M] * 10, 5) == 2 * TEN_M


def _greedy_makespan(timeouts: list[int], concurrent: int) -> int:
    """When the last job finishes, each free worker taking the next job in order."""
    workers = [0] * concurrent
    for timeout in timeouts:
        workers[workers.index(min(workers))] += timeout
    return max(workers, default=0)


@pytest.mark.parametrize("seed", range(20))
def test_greedy_scheduling_never_finishes_past_the_queueing_bound(seed):
    """Random job lists and orders, at random widths, each against a simulated controller."""
    rng = random.Random(seed)
    for _ in range(200):
        count, concurrent = rng.randint(0, 40), rng.randint(1, 8)
        timeouts = [rng.choice((60, 300, 600, 1800, 3000)) for _ in range(count)]
        bound = ct.queueing_s(timeouts, concurrent)
        assert _greedy_makespan(timeouts, concurrent) <= bound


def test_a_slow_tag_t_leaves_alone_does_not_lengthen_the_wait_on_a_quick_one():
    """The soak's `timeout` is sized for `slow`'s 2h, and T changes only `quick`."""
    others = [ks("quick"), ks("slow", timeout="2h")]
    judging = 17 * 60
    soak = ks("soak", timeout=f"{ct.promote_timeout(docs(*others)) + judging}s")
    bundle = docs(*others, soak)
    alone = TEN_M + TEN_M + TAIL
    assert ct.promote_timeout(bundle, {"quick", "soak"}) == alone + judging
    assert ct.promote_timeout(bundle, {"slow", "soak"}) > 2 * 60 * 60 + judging


def test_a_derived_timeout_past_the_cap_gets_the_cap_and_verify_prints_failed(capsys):
    chain = docs(ks("n0"), *(ks(f"n{i}", f"n{i - 1}") for i in range(1, 40)))
    timeout = ct.promote_timeout(chain)
    assert timeout == ct.VERIFY_CAP_S == 5.5 * 3600
    expected = vp.Expected(frozenset({"homelab", "n39"}), frozenset(), "", timeout)
    clock = Clock()
    verdict = vp.verify(reads({T: ok("homelab")}, clock), T, "", expected)
    assert verdict == vp.Verdict(vp.VerifyVerdict.FAILED, ("n39",))
    assert vp.report(T, verdict, None) == 1
    assert capsys.readouterr().out.endswith(f"target={T} verdict=failed failed=n39\n")


def test_the_requeue_interval_is_the_flag_kustomize_controller_renders():
    """`--concurrent` is the role's other flag; test_flux_role.py holds CONCURRENT to it."""
    rendered = render_role_template("flux", "components.yaml")
    flags = re.findall(r"--requeue-dependency=(\S+)", rendered)
    assert [ct.seconds(flag) for flag in flags] == [ct.REQUEUE_DEPENDENCY_S]


def test_an_empty_bundle_times_out_at_the_roots_floor():
    assert (
        ct.promote_timeout([])
        == ct.ROOT_TIMEOUT_S + ct.OCI_INTERVAL_S + ct.ROOT_RETRY_S
    )


def _sync_docs() -> list[dict]:
    """The flux role's sync objects, as its builder renders them."""
    text = render_role_template("flux", "sync.yaml")
    return [d for d in yaml_fast.safe_load_all(text) if isinstance(d, dict)]


def test_the_floor_matches_the_flux_roles_sync_objects():
    docs = {(d["kind"], d["metadata"]["name"]): d["spec"] for d in _sync_docs()}
    root = docs[("Kustomization", "homelab")]
    assert (
        ct.seconds(docs[("OCIRepository", "homelab")]["interval"]) == ct.OCI_INTERVAL_S
    )
    assert ct.seconds(root["timeout"]) == ct.ROOT_TIMEOUT_S
    assert ct.seconds(root["retryInterval"]) == ct.ROOT_RETRY_S


def _cap_comment() -> list[str]:
    """The `VERIFY_CAP_S =` line in the tracked promotion_window.py and the comment above it."""
    (path,) = git_stdout(
        "ls-files", "--", "scripts/deploy_tools/promotion_window.py", cwd=REPO
    ).split()
    lines = (REPO / path).read_text(encoding="utf-8").splitlines()
    (at,) = [i for i, line in enumerate(lines) if line.startswith("VERIFY_CAP_S =")]
    block = [lines[at]]
    for line in reversed(lines[:at]):
        if not line.startswith("#"):
            break
        block.append(line)
    return block


@pytest.fixture(scope="module")
def published_bundle() -> tuple[list[dict], set[str]]:
    """The published tags' rendered Flux Kustomizations, and every name but `soak`'s."""
    bundle = vp.flux_kustomizations(published_files())
    return bundle, {d["metadata"]["name"] for d in bundle} - {SOAK}


def test_the_decided_clamp_records_a_chain_no_shorter_than_the_published_one(
    published_bundle,
):
    """The `# DECIDED:` at VERIFY_CAP_S records the all-changed chain it accepts.

    The clamp hides the chain from every capped reading, so this lifts the cap and holds the
    measured chain to the figure the marker records. A chain that grows past it turns this
    red, and the PR that grows it re-decides the clamp with the new figure in the marker.
    """
    (recorded,) = [
        int(found)
        for line in _cap_comment()
        for found in re.findall(r"#5868: (\d+)s", line)
    ]
    assert recorded > ct.VERIFY_CAP_S, (
        "the marker records a chain the cap does not clamp"
    )
    bundle, names = published_bundle
    assert {"bento-pdf", "code-server", "karakeep"} <= names, sorted(names)
    chain = ct.promote_timeout(bundle, names, cap_s=10**9)
    assert chain <= recorded, (
        f"the published bundle's all-changed chain is {chain}s, past the {recorded}s the "
        "`# DECIDED:` at VERIFY_CAP_S accepted; re-decide the clamp and record the new figure"
    )
