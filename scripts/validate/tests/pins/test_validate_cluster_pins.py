"""The cluster pin checks, one refusal of H1.1f at a time.

Most tests judge synthetic pins through `problems`. The key-move case, the overrides and the exit
codes run `check` against a scratch git repository, so the `git grep` that finds each pin is
exercised too, and one test reads the real tree's two pins.

Run: uv run pytest scripts/validate/tests/pins/test_validate_cluster_pins.py
"""

from pathlib import Path

import pytest
from lib import cluster_pin
from lib.git_testing import commit, init_repo

from validate import cluster_pins

K3S = "k8s/roles/system-upgrade/defaults/main.yml"
LONGHORN = "k8s/roles/longhorn/defaults/main.yml"
METALLB = cluster_pin.Pin(K3S, "v0.16.0")


def pins(longhorn: str, metallb: cluster_pin.Pin = METALLB) -> dict:
    return {
        "k3s_longhorn_version": cluster_pin.Pin(K3S, longhorn),
        "k3s_metallb_version": metallb,
    }


def judge(old: str, new: str, paths=(K3S,)) -> list[str]:
    return cluster_pins.problems(pins(old), pins(new), paths)


@pytest.mark.parametrize(
    ("key", "old", "new", "reason"),
    [
        pytest.param(
            "k3s_longhorn_version", "v1.12.1", "v1.14.0", "skips a minor", id="minor"
        ),
        pytest.param(
            "k3s_longhorn_version", "v1.13.0", "v2.0.0", "skips a minor", id="major"
        ),
        pytest.param(
            "k3s_metallb_version", "v0.16.0", "v0.15.3", "decreases", id="metallb-back"
        ),
    ],
)
def test_a_pin_that_skips_a_minor_or_decreases_is_flagged(key, old, new, reason):
    base, head = (
        pins("v1.12.1") | {key: cluster_pin.Pin(K3S, value)} for value in (old, new)
    )
    [flagged] = cluster_pins.problems(base, head, [K3S])
    assert f"{key} " in flagged and reason in flagged


def test_a_longhorn_bump_to_the_next_minor_is_clean():
    assert judge("v1.12.1", "v1.13.0") == []


def test_a_bump_beside_its_role_files_and_docs_is_clean():
    paths = [
        K3S,
        "k8s/roles/system-upgrade/files/upstream/longhorn.yaml",
        "docs/x.md",
    ]
    assert judge("v1.12.1", "v1.12.2", paths) == []


def test_a_bump_that_also_edits_another_role_is_flagged():
    paths = [K3S, "k8s/roles/authelia/defaults/main.yml"]
    flagged = judge("v1.12.1", "v1.12.2", paths)
    assert len(flagged) == 1
    assert flagged[0].startswith("k8s/roles/authelia/defaults/main.yml: ")


def test_two_pins_bumped_in_one_pr_is_flagged():
    old = pins("v1.12.1")
    new = pins("v1.12.2", metallb=cluster_pin.Pin(K3S, "v0.16.1"))
    flagged = cluster_pins.problems(old, new, [K3S])
    assert len(flagged) == 1
    assert "both move in one PR" in flagged[0]


def test_a_pin_removed_at_the_head_is_flagged():
    new = {"k3s_longhorn_version": None, "k3s_metallb_version": METALLB}
    assert len(cluster_pins.problems(pins("v1.12.1"), new, [K3S])) == 1


def test_a_value_that_is_not_a_version_is_unjudged():
    with pytest.raises(cluster_pin.Unjudged):
        judge("v1.12.1", "latest")


def test_the_real_tree_holds_both_pins_in_one_role_file_each():
    found = cluster_pin.pins_at("HEAD")
    assert set(found) == {"k3s_longhorn_version", "k3s_metallb_version"}
    for key, pin in found.items():
        assert pin is not None, f"no role YAML under k8s/roles sets {key}"
        cluster_pin.version(pin)


def _commit(repo: Path, files: dict[str, str | None]) -> str:
    return commit(repo, "step", **files)


@pytest.fixture
def repo(tmp_path) -> Path:
    return init_repo(tmp_path)


def test_a_key_moved_across_roles_in_git_is_clean(repo, capsys):
    base = _commit(
        repo,
        {
            K3S: "k3s_longhorn_version: v1.12.1\nk3s_metallb_version: v0.16.0\n",
            "k8s/roles/system-upgrade/tasks/longhorn.yml": "- name: apply\n",
        },
    )
    head = _commit(
        repo,
        {
            K3S: "k3s_metallb_version: v0.16.0\n",
            LONGHORN: 'k3s_longhorn_version: "v1.12.1"\n',
            "k8s/roles/system-upgrade/tasks/longhorn.yml": None,
        },
    )
    assert cluster_pins.check(base, head, repo) == cluster_pins.CLEAN
    assert "moves no pin the wrong way" in capsys.readouterr().out


def test_a_decrease_in_git_is_flagged(repo, capsys):
    base = _commit(repo, {K3S: "k3s_longhorn_version: v1.12.1\n"})
    head = _commit(repo, {K3S: "k3s_longhorn_version: v1.12.0\n"})
    assert cluster_pins.check(base, head, repo) == cluster_pins.REFUSED
    assert f"[FAIL] {K3S}: k3s_longhorn_version decreases" in capsys.readouterr().err


def test_a_key_set_in_two_role_files_is_unjudged(repo):
    base = _commit(repo, {K3S: "k3s_longhorn_version: v1.12.1\n"})
    head = _commit(repo, {LONGHORN: "k3s_longhorn_version: v1.12.1\n"})
    assert cluster_pins.check(base, head, repo) == cluster_pins.UNJUDGED


@pytest.mark.parametrize(
    ("path", "text"),
    [
        (
            "k8s/k3s-bringup.yml",
            "- hosts: k3s\n  vars:\n    k3s_longhorn_version: v1.11.0\n",
        ),
        (
            "k8s/roles/system-upgrade/tasks/main.yml",
            "- include_role:\n    name: x\n  vars:\n    k3s_longhorn_version: v1.11.0\n",
        ),
        (
            "k8s/roles/system-upgrade/tasks/x.yml",
            "- set_fact:\n    k3s_longhorn_version: v1.11.0\n",
        ),
        ("k8s/site.yml", "- hosts: all\n  vars: {k3s_longhorn_version: v1.11.0}\n"),
        ("estate/vars.yml", "k3s_longhorn_version: v1.11.0\n"),
        ("hosts/vars.yml", "k3s_longhorn_version: v1.11.0\n"),
        ("hosts/daniel-box/vars.yml", "k3s_longhorn_version: v1.11.0\n"),
    ],
    ids=[
        "play-vars",
        "include-role-vars",
        "set-fact",
        "flow",
        "estate-vars",
        "all-hosts-vars",
        "one-hosts-vars",
    ],
)
def test_a_pin_set_outside_its_role_file_is_flagged(repo, capsys, path, text):
    base = _commit(repo, {K3S: "k3s_longhorn_version: v1.12.1\n"})
    head = _commit(repo, {path: text})
    assert cluster_pins.check(base, head, repo) == cluster_pins.REFUSED
    assert (
        f"[FAIL] {path}: k3s_longhorn_version is set outside" in capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("# k3s_longhorn_version: v1.11.0\na: b\n", cluster_pins.CLEAN),
        ("a: 'k3s_longhorn_version: v1.11.0'\n", cluster_pins.CLEAN),
        ("a: 1\n---\nb: 'x # y'\nk3s_longhorn_version: v1\n", cluster_pins.REFUSED),
        ("a: !custom x  # k3s_longhorn_version\n", cluster_pins.UNJUDGED),
    ],
    ids=["comment", "quoted-text", "second-document", "unparsable"],
)
def test_a_file_mentioning_a_pin_is_judged_by_what_it_parses_to(repo, text, verdict):
    base = _commit(repo, {K3S: "k3s_longhorn_version: v1.12.1\n"})
    head = _commit(repo, {"k8s/vars.yml": text})
    assert cluster_pins.check(base, head, repo) == verdict


OLD_K3S, LOWER_K3S = "v1.37.1+k3s1", "v1.37.0+k3s1"
SUM_A, SUM_B = "a" * 64, "b" * 64


def _k3s(version: str | None, ack: str | None = None, digest: str | None = SUM_B):
    return cluster_pins.K3sPin(
        version, ack, dict.fromkeys(cluster_pins.K3S_SUMS, digest)
    )


def _k3s_file(version: str, amd64: str = SUM_A, arm64: str | None = None) -> str:
    return (
        f"k3s_version: {version}\nk3s_binary_sha256_amd64: {amd64}\n"
        f"k3s_binary_sha256_arm64: {arm64 or amd64}\n"
    )


OLD = _k3s(OLD_K3S, digest=SUM_A)


def test_a_k3s_decrease_without_the_acknowledgement_is_flagged(repo, capsys):
    base = _commit(repo, {K3S: _k3s_file(OLD_K3S)})
    head = _commit(repo, {K3S: _k3s_file(LOWER_K3S, SUM_B)})
    assert cluster_pins.check(base, head, repo) == cluster_pins.REFUSED
    err = capsys.readouterr().err
    assert "k3s_version decreases from v1.37.1+k3s1 to v1.37.0+k3s1" in err


def test_a_k3s_decrease_acknowledged_at_the_new_pin_is_clean():
    assert cluster_pins.k3s_problems(OLD, _k3s(LOWER_K3S, LOWER_K3S)) == []


def test_a_k3s_decrease_acknowledged_at_another_version_is_flagged():
    assert len(cluster_pins.k3s_problems(OLD, _k3s(LOWER_K3S, "v1.36.0+k3s1"))) == 1


def test_a_k3s_suffix_decrease_is_a_decrease():
    assert (
        len(
            cluster_pins.k3s_problems(_k3s("v1.37.1+k3s2", digest=SUM_A), _k3s(OLD_K3S))
        )
        == 1
    )


def test_a_k3s_raise_that_leaves_the_key_set_is_flagged():
    flagged = cluster_pins.k3s_problems(OLD, _k3s("v1.37.2+k3s1", OLD_K3S))
    assert len(flagged) == 1
    assert "Remove the key" in flagged[0]


def test_a_k3s_pin_that_is_not_a_version_is_unjudged():
    with pytest.raises(cluster_pin.Unjudged):
        cluster_pins.k3s_problems(OLD, _k3s("latest"))


def test_the_real_tree_holds_a_k3s_pin_the_check_can_read():
    """The subject the check reads exists at HEAD, so a moved file cannot silently skip it."""
    pin = cluster_pins.k3s_values_at("HEAD")
    assert cluster_pins.K3S_VERSION.fullmatch(pin.version or "")
    assert set(pin.sums) == {"k3s_binary_sha256_amd64", "k3s_binary_sha256_arm64"}
    assert all(cluster_pins.K3S_SUM.fullmatch(s or "") for s in pin.sums.values())
    assert pin.ack is None or pin.ack == pin.version


def test_a_k3s_pin_present_at_the_base_and_gone_at_the_head_is_flagged():
    flagged = cluster_pins.k3s_problems(OLD, _k3s(None, digest=None))
    assert len(flagged) == 1
    assert "is gone at the head" in flagged[0]


@pytest.mark.parametrize(
    ("version", "amd64", "arm64", "verdict", "said"),
    [
        pytest.param(
            "v1.37.2+k3s1", SUM_B, SUM_B, cluster_pins.CLEAN, "", id="all-moved"
        ),
        pytest.param(OLD_K3S, SUM_B, SUM_A, cluster_pins.CLEAN, "", id="sum-alone"),
        pytest.param(
            "v1.37.2+k3s1",
            SUM_A,
            SUM_B,
            cluster_pins.REFUSED,
            "k3s_binary_sha256_amd64 did not",
            id="version-without-amd64-sum",
        ),
        pytest.param(
            "v1.37.2+k3s1",
            SUM_B,
            SUM_A,
            cluster_pins.REFUSED,
            "k3s_binary_sha256_arm64 did not",
            id="version-without-arm64-sum",
        ),
        pytest.param(
            OLD_K3S,
            SUM_A,
            "abc123",
            cluster_pins.REFUSED,
            "not 64 lowercase hex digits",
            id="malformed-sum-alone",
        ),
    ],
)
def test_the_k3s_version_and_binary_sums_move_together(
    repo, capsys, version, amd64, arm64, verdict, said
):
    base = _commit(repo, {K3S: _k3s_file(OLD_K3S)})
    head = _commit(repo, {K3S: _k3s_file(version, amd64, arm64)})
    assert cluster_pins.check(base, head, repo) == verdict
    assert said in capsys.readouterr().err


def test_a_k3s_sum_missing_at_the_head_is_unjudged(repo, capsys):
    base = _commit(repo, {K3S: _k3s_file(OLD_K3S)})
    head = _commit(repo, {K3S: f"k3s_version: {OLD_K3S}\n"})
    assert cluster_pins.check(base, head, repo) == cluster_pins.UNJUDGED
    assert "cannot judge" in capsys.readouterr().err
