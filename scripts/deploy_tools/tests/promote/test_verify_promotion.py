"""`promote.py verify`: what it expects of T, and the verdict it prints, as clean/flagged pairs.

Each bundle is a file map in the shape `flux push artifact` publishes: `digests.json`, the
kustomize `flux/kustomization.yaml`, and one `flux/<name>.yaml` per Kustomization, written by
the renderer's own `tag_kustomization`. Statuses come from a fake read whose answer can move
with a fake clock, so a timeout costs no real time.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_verify_promotion.py
"""

import argparse
from collections.abc import Callable

import pytest
import yaml
from _promote_fakes import bundle_files
from renderer.renderer_lib.bundle import tag_kustomization

from deploy_tools import forge
from deploy_tools.promote_lib import verify_promotion as vp

T = "a" * 40
PRIOR = "b" * 40


def ks(name: str, *depends: str, suspend: bool = False, timeout: str = "10m") -> str:
    """One Kustomization as the renderer writes a tag's, with `dependsOn` and `suspend`."""
    doc = tag_kustomization(name, substitutes=False, timeout=timeout)
    if depends:
        doc["spec"]["dependsOn"] = [{"name": d} for d in depends]
    if suspend:
        doc["spec"]["suspend"] = True
    return yaml.safe_dump(doc, sort_keys=False)


def digests(**footprints: str) -> dict:
    found = {
        name.replace("_", "-"): {"own": f"o-{v}", "footprint": v}
        for name, v in footprints.items()
    }
    found.setdefault("-unclassified", {"own": "u", "footprint": "u"})
    found["_unclassified"] = found.pop("-unclassified")
    return found


PROD = bundle_files(
    digests(bento_pdf="a", sonarr="s"), **{"bento-pdf": ks("bento-pdf")}
)
CHANGED = bundle_files(
    digests(bento_pdf="b", sonarr="s"),
    **{
        "bento-pdf": ks("bento-pdf"),
        "bento-pdf-deferred": ks("bento-pdf-deferred", "bento-pdf"),
        "sonarr": ks("sonarr"),
    },
)


class Clock:
    """A monotonic clock that `sleep` advances, then `on_sleep` reads the new time."""

    def __init__(self, on_sleep: Callable[[float], None] | None = None) -> None:
        self.now = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self.now)


def reads(statuses: dict[str, dict[str, str]], clock: Clock | None = None):
    """Status reads that answer `statuses[commit]`, `{}` for a commit with none."""
    clock = clock or Clock()
    return vp.StatusReads(
        lambda sha, since: dict(statuses.get(sha, {})), clock.sleep, clock
    )


def ok(*names: str) -> dict[str, str]:
    return {f"flux/{n}": "success" for n in names}


def test_every_expected_status_success_is_good():
    expected = vp.expected_set(CHANGED, PROD)
    statuses = {T: ok("homelab", "bento-pdf", "bento-pdf-deferred")}
    assert vp.verify(reads(statuses), T, PRIOR, expected) == vp.Verdict(
        vp.VerifyVerdict.GOOD
    )


def test_an_error_status_is_failed_and_a_pending_one_keeps_waiting():
    expected = vp.expected_set(CHANGED, PROD)
    errored = {**ok("homelab", "bento-pdf-deferred"), "flux/bento-pdf": "error"}
    assert vp.verify(reads({T: errored}), T, PRIOR, expected).failed == ("bento-pdf",)
    clock = Clock()
    pending = {**ok("homelab", "bento-pdf-deferred"), "flux/bento-pdf": "pending"}
    verdict = vp.verify(reads({T: pending}, clock), T, PRIOR, expected)
    assert verdict.failed == ("bento-pdf",)
    assert clock.now >= expected.timeout_s, "a pending status waited out the timeout"


def test_a_timeout_names_each_expected_name_with_no_status():
    expected = vp.expected_set(CHANGED, PROD)
    verdict = vp.verify(reads({T: ok("homelab")}), T, PRIOR, expected)
    assert verdict == vp.Verdict(
        vp.VerifyVerdict.FAILED, ("bento-pdf", "bento-pdf-deferred")
    )


def soaked_bundle(footprint: str) -> dict[str, bytes]:
    """A bundle that renders the soak, with bento-pdf's own files at `footprint`."""
    prints = digests(bento_pdf=footprint, soak="k")
    prints["bento-pdf"]["suspended"] = False  # only a deploy tag's entry holds it
    return bundle_files(
        prints,
        **{
            "bento-pdf": ks("bento-pdf"),
            "bento-pdf-verify": ks("bento-pdf-verify", "bento-pdf"),
            "soak": ks("soak", timeout="13m"),
        },
    )


@pytest.mark.parametrize(
    "soak", [{}, {"flux/soak": "failure"}], ids=["no status", "a failure"]
)
def test_every_other_status_success_holds_naming_soak(soak):
    """The soak gates `verify` although T changes only bento-pdf."""
    states = {**ok("homelab", "bento-pdf", "bento-pdf-verify"), **soak}
    expected = vp.expected_set(soaked_bundle("b"), soaked_bundle("a"))
    verdict = vp.verify(reads({T: states}), T, PRIOR, expected)
    assert verdict == vp.Verdict(vp.VerifyVerdict.FAILED, ("soak",))


def test_a_status_that_never_arrived_is_proven_by_the_soak(capsys):
    expected = vp.expected_set(soaked_bundle("b"), soaked_bundle("a"))
    clock = Clock()
    states = ok("homelab", "bento-pdf", "soak")
    verdict = vp.verify(reads({T: states}, clock), T, PRIOR, expected)
    assert (verdict, clock.sleeps) == (vp.Verdict(vp.VerifyVerdict.GOOD), 0)
    assert "no flux/bento-pdf-verify arrived" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["pending", "failure"])
def test_the_soak_proves_no_status_that_did_arrive(state):
    expected = vp.expected_set(soaked_bundle("b"), soaked_bundle("a"))
    states = {**ok("homelab", "bento-pdf", "soak"), "flux/bento-pdf-verify": state}
    verdict = vp.verify(reads({T: states}), T, PRIOR, expected)
    assert verdict.failed == ("bento-pdf-verify",)


def test_the_soak_proves_nothing_when_t_equals_last_good():
    """After a hold `prod` differs from `last-good`. The soak compares T with the latter, and
    passes without a wait when no service differs."""
    expected = vp.expected_set(
        soaked_bundle("b"), soaked_bundle("a"), last_good=soaked_bundle("b")
    )
    verdict = vp.verify(reads({T: ok("bento-pdf", "soak")}), T, PRIOR, expected)
    assert verdict.failed == ("bento-pdf-verify", "homelab")


def test_a_failed_status_read_is_retried_rather_than_read_as_good():
    expected = vp.expected_set(PROD, PROD)
    clock = Clock()
    answers = [forge.ForgeError("HTTP 502"), ok("homelab")]

    def statuses(sha, since):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    verdict = vp.verify(vp.StatusReads(statuses, clock.sleep, clock), T, "", expected)
    assert verdict == vp.Verdict(vp.VerifyVerdict.GOOD) and clock.sleeps == 1


def test_an_unchanged_failing_tag_neither_holds_nor_blocks_last_good_is_clean():
    expected = vp.expected_set(CHANGED, PROD)
    states = {
        **ok("homelab", "bento-pdf", "bento-pdf-deferred"),
        "flux/sonarr": "failure",
    }
    assert vp.verify(reads({T: states}), T, PRIOR, expected) == vp.Verdict(
        vp.VerifyVerdict.GOOD
    )


@pytest.mark.parametrize("flag, names", [(True, set()), (False, {"sonarr-deferred"})])
def test_digests_suspended_leaves_out_every_kustomization_of_the_tag(flag, names):
    """The `suspended` field decides even for a document that carries no `spec.suspend`."""
    prints = digests(bento_pdf="a", sonarr="s2")
    prints["sonarr"]["suspended"] = flag
    target = bundle_files(
        prints,
        **{
            "bento-pdf": ks("bento-pdf"),
            "sonarr": ks("sonarr", suspend=True),
            "sonarr-deferred": ks("sonarr-deferred", "sonarr"),
        },
    )
    assert vp.expected_set(target, PROD).names == {"homelab"} | names


def test_a_bundle_without_digests_json_expects_every_kustomization_it_holds():
    files = bundle_files(None, **{name: ks(name) for name in ("bento-pdf", "sonarr")})
    found = vp.expected_set(files, PROD)
    assert found.names == {"homelab", "bento-pdf", "sonarr"} and found.widened


# A node outage: `longhorn` fails on every revision. `longhorn-backup` and `longhorn-reconcile`
# depend on `longhorn`, which depends on `cluster-base`. `bento-pdf` and `metallb` stand apart.
OUTAGE_GRAPH = {
    "cluster-base": ks("cluster-base"),
    "longhorn": ks("longhorn", "cluster-base"),
    "longhorn-backup": ks("longhorn-backup", "longhorn"),
    "longhorn-reconcile": ks("longhorn-reconcile", "longhorn"),
    "metallb": ks("metallb"),
    "bento-pdf": ks("bento-pdf"),
}
OUTAGE_NAMES = ("cluster_base", "longhorn", "longhorn_backup", "longhorn_reconcile")


def outage(**moved: str) -> dict[str, bytes]:
    """The outage bundle, each footprint `a` unless `moved` names another."""
    prints = {n: "a" for n in (*OUTAGE_NAMES, "metallb", "bento_pdf")} | moved
    return bundle_files(digests(**prints), **OUTAGE_GRAPH)


OUTAGE_PROD = outage()
# T changes only cluster-base's footprint.
CLUSTER_BASE_T = outage(cluster_base="b")
EXPECTED_ELSEWHERE = ok(
    "homelab", "cluster-base", "longhorn-backup", "longhorn-reconcile"
)


def test_a_cluster_base_change_expects_longhorn_and_its_dependents_as_dependents():
    expected = vp.expected_set(CLUSTER_BASE_T, OUTAGE_PROD)
    assert expected.names == {
        "homelab",
        "cluster-base",
        "longhorn",
        "longhorn-backup",
        "longhorn-reconcile",
    }
    assert expected.dependents == {"longhorn", "longhorn-backup", "longhorn-reconcile"}


def test_a_dependent_that_read_failure_on_prods_commit_is_excused_is_clean(capsys):
    expected = vp.expected_set(CLUSTER_BASE_T, OUTAGE_PROD)
    states = {**EXPECTED_ELSEWHERE, "flux/longhorn": "failure"}
    verdict = vp.verify(
        reads({T: states}), T, PRIOR, expected, recorded={"longhorn": "failure"}
    )
    assert verdict == vp.Verdict(vp.VerifyVerdict.GOOD, excused=("longhorn",))
    assert "excused longhorn" in capsys.readouterr().out


@pytest.mark.parametrize(
    "recorded",
    [{"longhorn": "success"}, {"longhorn": "error"}, {}],
    ids=["success-before", "error-before", "no-record"],
)
def test_a_dependent_not_recorded_as_failure_still_holds_is_flagged(recorded):
    """The red half: only a recorded `failure` excuses, so T may have broken the rest."""
    expected = vp.expected_set(CLUSTER_BASE_T, OUTAGE_PROD)
    states = {**EXPECTED_ELSEWHERE, "flux/longhorn": "failure"}
    verdict = vp.verify(reads({T: states}), T, PRIOR, expected, recorded=recorded)
    assert verdict == vp.Verdict(vp.VerifyVerdict.FAILED, ("longhorn",))


def test_a_name_whose_footprint_t_changed_is_never_excused():
    expected = vp.expected_set(outage(cluster_base="b", longhorn="b"), OUTAGE_PROD)
    states = {**EXPECTED_ELSEWHERE, "flux/longhorn": "failure"}
    verdict = vp.verify(
        reads({T: states}), T, PRIOR, expected, recorded={"longhorn": "failure"}
    )
    assert verdict == vp.Verdict(vp.VerifyVerdict.FAILED, ("longhorn",))


@pytest.mark.parametrize("t_changes", ["bento_pdf", "cluster_base"])
def test_a_failed_change_that_a_hold_left_on_prod_fails_the_next_commit(t_changes):
    """The soak waits for longhorn, whether or not T changes something it depends on."""
    expected = vp.expected_set(
        outage(longhorn="b", **{t_changes: "b"}),
        outage(longhorn="b"),
        last_good=OUTAGE_PROD,
    )
    clock = Clock()
    verdict = vp.verify(
        reads({T: {"flux/longhorn": "failure"}}, clock),
        T,
        PRIOR,
        expected,
        recorded={"longhorn": "failure"},
    )
    assert verdict == vp.Verdict(vp.VerifyVerdict.FAILED, ("longhorn",))
    assert clock.sleeps == 0


def test_a_failing_dependent_unchanged_since_last_good_stays_excused():
    expected = vp.expected_set(
        outage(metallb="b", cluster_base="b"), outage(metallb="b"), OUTAGE_PROD
    )
    states = {**EXPECTED_ELSEWHERE, **ok("metallb"), "flux/longhorn": "failure"}
    verdict = vp.verify(
        reads({T: states}), T, PRIOR, expected, recorded={"longhorn": "failure"}
    )
    assert verdict == vp.Verdict(vp.VerifyVerdict.GOOD, excused=("longhorn",))


TWO_DOCUMENTS = bundle_files(
    digests(bento_pdf="b", sonarr="s"),
    **{
        "bento-pdf": ks("bento-pdf") + "---\n" + ks("bento-pdf-deferred", "bento-pdf"),
        "sonarr": ks("sonarr"),
    },
)


def test_a_tag_file_holding_two_documents_expects_both_and_passes_when_both_succeed():
    expected = vp.expected_set(TWO_DOCUMENTS, PROD)
    assert expected.names == {"homelab", "bento-pdf", "bento-pdf-deferred"}
    states = ok("homelab", "bento-pdf", "bento-pdf-deferred")
    assert vp.verify(reads({T: states}), T, PRIOR, expected) == vp.Verdict(
        vp.VerifyVerdict.GOOD
    )


def test_verify_without_a_handoff_exits_1_with_no_verdict(tmp_path, capsys):
    args = argparse.Namespace(
        target=T, prior=PRIOR, bundle_dir=tmp_path, moved_at="2026-10-15T01:00:00Z"
    )
    output = tmp_path / "out"
    assert vp.run(forge.connect({"GITHUB_TOKEN": "job-token"}), args, str(output)) == 1
    assert not output.exists(), "settle reads no verdict, and holds as unverified"
    assert "holds no target/" in capsys.readouterr().err


def test_a_good_verdict_exits_0_and_writes_the_outputs(tmp_path):
    output = tmp_path / "out"
    assert vp.report(T, vp.Verdict(vp.VerifyVerdict.GOOD), str(output)) == 0
    assert output.read_text() == "verdict=good\nfailed=\n"


def test_a_failed_verdict_exits_1_after_writing_the_outputs(tmp_path):
    output = tmp_path / "out"
    assert (
        vp.report(T, vp.Verdict(vp.VerifyVerdict.FAILED, ("a", "b")), str(output)) == 1
    )
    assert output.read_text() == "verdict=failed\nfailed=a,b\n"
