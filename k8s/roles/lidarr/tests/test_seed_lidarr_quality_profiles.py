"""Lidarr's quality profiles and its release profile must be declared, not left as UI state.

The decision tests drive `find_profile` / `declared_body` / `needs_update` and
`find_release_profile` / `declared_release_profile`, the functions that choose create, rewrite
or no-op. Each rule is an accept/reject pair, so a check that
stopped matching fails its own test rather than passing on both halves.
`test_seed_lidarr_job.py` checks the rendered Job and runs its script.

Run: uv run pytest k8s/roles/lidarr/tests
"""

import pytest

import seed_lidarr_quality_profiles as seed
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES

DEFAULTS: dict = as_object(
    yaml_fast.safe_load((K8S_ROLES / "lidarr/defaults/main.yml").read_text()),
    "lidarr defaults/main.yml",
)
PROFILES = DEFAULTS["lidarr_quality_profiles"]
TERMS = DEFAULTS["lidarr_release_ignored_terms"]

QUALITIES = [
    (0, "Unknown"),
    (1, "MP3-192"),
    (2, "MP3-VBR-V0"),
    (3, "MP3-256"),
    (10, "AAC-256"),
    (12, "AAC-VBR"),
    (4, "MP3-320"),
    (11, "AAC-320"),
    (16, "OGG Vorbis Q8"),
    (15, "OGG Vorbis Q9"),
    (14, "OGG Vorbis Q10"),
    (6, "FLAC"),
    (21, "FLAC 24bit"),
    (7, "ALAC"),
]


def _leaf(quality_id: int, name: str, allowed: bool = False) -> dict:
    return {
        "id": 0,
        "name": None,
        "quality": {"id": quality_id, "name": name},
        "items": [],
        "allowed": allowed,
    }


def _grouped(allowed: set[str]) -> list[dict]:
    """Items as Lidarr ships them: the lossy qualities from MP3-VBR-V0 up in one group."""
    leaves = [_leaf(i, n, n in allowed) for i, n in QUALITIES]
    grouped = [
        leaf
        for leaf in leaves
        if leaf["quality"]["name"] in {n for _, n in QUALITIES[1:11]}
    ]
    group = {
        "id": 1006,
        "name": "High Quality Lossy",
        "quality": None,
        "items": grouped,
        "allowed": any(leaf["allowed"] for leaf in grouped),
    }
    return [leaves[0], group, *leaves[11:]]


def _profile(name: str, profile_id: int = 0, allowed: set[str] | None = None) -> dict:
    return {
        "id": profile_id,
        "name": name,
        "upgradeAllowed": False,
        "cutoff": 0,
        "items": _grouped(allowed or set()),
        "minFormatScore": 0,
        "cutoffFormatScore": 0,
        "formatItems": [{"format": 5, "name": "a format", "score": 7}],
    }


def declare(existing: dict, spec: dict) -> dict:
    return seed.declared_body(
        existing,
        name=spec["name"],
        allowed=spec["allowed"],
        cutoff=spec["cutoff"],
        upgrade_allowed=spec["upgrade_allowed"],
        fallback=spec.get("fallback"),
    )


STANDARD, LOSSLESS = PROFILES


def allowed_names(body: dict) -> set[str]:
    return {i["quality"]["name"] for i in body["items"] if i["allowed"]}


def test_a_profile_is_found_by_its_name() -> None:
    shipped = _profile("Standard", 3)
    assert seed.find_profile([_profile("Any", 1), shipped], "Standard") is shipped


def test_a_name_that_matches_nothing_is_not_adopted() -> None:
    # The reject half: Standard must not be mistaken for a similarly named profile.
    assert seed.find_profile([_profile("Standard (old)", 3)], "Standard") is None


def test_the_lossy_profile_allows_exactly_the_decided_qualities() -> None:
    body = declare(_profile("Standard", 3), STANDARD)
    assert allowed_names(body) == {*STANDARD["allowed"], "FLAC"}
    assert "AAC-256" in allowed_names(body)
    assert "MP3-256" not in allowed_names(body)
    assert not {n for n in allowed_names(body) if "Vorbis" in n}
    assert body["cutoff"] == 6
    assert body["upgradeAllowed"] is False


def test_the_lossless_profile_allows_16_bit_flac_and_nothing_else() -> None:
    body = declare(_profile("Lossless", 2, {"FLAC", "FLAC 24bit", "ALAC"}), LOSSLESS)
    assert allowed_names(body) == {"FLAC"}
    assert body["cutoff"] == 6


def test_a_group_is_split_so_one_member_can_be_allowed_alone() -> None:
    # MP3-320 and AAC-320 share Lidarr's group; allowing the first must not allow the second.
    body = declare(
        _profile("X"),
        {**STANDARD, "allowed": ["MP3-320"], "cutoff": "MP3-320", "fallback": []},
    )
    assert all(not i["items"] and i["quality"] for i in body["items"])
    assert allowed_names(body) == {"MP3-320"}


def test_every_quality_survives_the_flattening_in_order() -> None:
    body = declare(_profile("X"), LOSSLESS)
    assert [i["quality"]["name"] for i in body["items"]] == [n for _, n in QUALITIES]


def test_fields_the_app_holds_survive_the_rewrite() -> None:
    body = declare(_profile("Standard", 3), STANDARD)
    assert body["formatItems"] == [{"format": 5, "name": "a format", "score": 7}]
    assert body["id"] == 3


def test_a_fallback_quality_ranks_below_every_allowed_quality() -> None:
    # fact: k8s/roles/lidarr/CLAUDE.md#The seed Job owns the quality and release profiles, and Lidarr has no Opus tier by the operator's ruling
    body = declare(_profile("Standard", 3), STANDARD)
    ranked = [i["quality"]["name"] for i in body["items"] if i["allowed"]]
    assert ranked[0] == "FLAC"
    assert set(ranked[1:]) == set(STANDARD["allowed"])


def test_a_quality_both_allowed_and_a_fallback_fails_the_run() -> None:
    with pytest.raises(seed.SeedError, match="both allowed and a fallback"):
        declare(_profile("Standard", 3), {**STANDARD, "fallback": ["MP3-320"]})


def test_a_quality_name_the_app_does_not_carry_fails_the_run() -> None:
    with pytest.raises(seed.SeedError, match="Opus 192"):
        declare(_profile("Standard", 3), {**STANDARD, "allowed": ["Opus 192"]})


def test_a_cutoff_outside_the_allowed_set_fails_the_run() -> None:
    with pytest.raises(seed.SeedError, match="cutoff"):
        declare(_profile("Standard", 3), {**STANDARD, "cutoff": "MP3-256"})


def test_a_profile_already_declared_is_not_rewritten() -> None:
    declared = declare(_profile("Standard", 3), STANDARD)
    assert not seed.needs_update(declared, declare(declared, STANDARD))


def _index(body: dict, name: str) -> int:
    return next(n for n, i in enumerate(body["items"]) if i["quality"]["name"] == name)


def _item(body: dict, name: str) -> dict:
    return body["items"][_index(body, name)]


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda b: b.update(upgradeAllowed=True), id="upgrades switched on"
        ),
        pytest.param(lambda b: b.update(cutoff=2), id="a moved cutoff"),
        pytest.param(
            lambda b: _item(b, "MP3-320").update(allowed=False),
            id="a declared quality unallowed",
        ),
        pytest.param(
            lambda b: _item(b, "MP3-256").update(allowed=True),
            id="an extra quality allowed",
        ),
        pytest.param(
            lambda b: b["items"].append(b["items"].pop(_index(b, "FLAC"))),
            id="the fallback ranked first",
        ),
    ],
)
def test_drift_from_the_declaration_is_rewritten(mutate) -> None:
    drifted = declare(_profile("Standard", 3), STANDARD)
    mutate(drifted)
    assert seed.needs_update(drifted, declare(drifted, STANDARD))


def _release(profile_id: int, ignored: list[str], **fields) -> dict:
    return {
        "id": profile_id,
        "enabled": True,
        "required": [],
        "ignored": ignored,
        "indexerId": 0,
        "tags": [],
        **fields,
    }


OWNED = [*TERMS, seed.OWNER_TERM]


def test_the_release_profile_carrying_the_owner_term_is_adopted_whatever_its_terms() -> (
    None
):
    ours = _release(4, ["/an old regex/i", seed.OWNER_TERM])
    found = seed.find_release_profile([_release(3, ["live"]), ours])
    assert found is ours


def test_a_release_profile_without_the_owner_term_is_not_adopted() -> None:
    assert seed.find_release_profile([_release(3, TERMS)]) is None


def test_two_release_profiles_carrying_the_owner_term_fail_the_run() -> None:
    profiles = [_release(3, OWNED), _release(4, [seed.OWNER_TERM])]
    with pytest.raises(seed.SeedError, match=r"\[3, 4\]"):
        seed.find_release_profile(profiles)


def test_an_adopted_release_profile_keeps_its_tags_and_required_terms() -> None:
    existing = _release(
        4, ["karaoke"], enabled=False, tags=[2], required=["WEB"], indexerId=5
    )
    body = seed.declared_release_profile(existing, TERMS)
    assert body == {**existing, "enabled": True, "ignored": OWNED}


def test_a_created_release_profile_applies_to_every_artist_and_indexer() -> None:
    body = seed.declared_release_profile(None, TERMS)
    assert body == {
        "required": [],
        "indexerId": 0,
        "tags": [],
        "enabled": True,
        "ignored": OWNED,
    }


def test_an_empty_term_list_fails_the_run() -> None:
    with pytest.raises(seed.SeedError, match="no ignored term"):
        seed.declared_release_profile(None, [])
