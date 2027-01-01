"""`changed_set`: which Kustomizations a bundle changes, from two `digests.json` files.

Each fixture is a `digests.json` in contract C1's format: a name to its `own` and `footprint`
digests, plus `_unclassified`.

Run: uv run pytest scripts/deploy_tools/tests/release/test_changed_set.py
"""

from deploy_tools.changed_set import UNCLASSIFIED, changed_set

GRAPH = {"homelab": [], "headlamp": [], "sonarr": [], "cluster-vars": []}


def digests(**footprints: str) -> dict:
    """A `digests.json` holding each name's footprint, `own` beside it as C1 writes it."""
    return {
        name.replace("_", "-") if name != UNCLASSIFIED else name: {
            "own": f"own-{value}",
            "footprint": value,
        }
        for name, value in footprints.items()
    }


OLD = digests(headlamp="a", sonarr="s", cluster_vars="v", _unclassified="u")


def test_a_footprint_that_differs_for_one_tag_changes_that_tag_alone():
    new = digests(headlamp="b", sonarr="s", cluster_vars="v", _unclassified="u")
    result = changed_set(new, OLD, GRAPH)
    assert result.names == {"headlamp"} and not result.widened


def test_an_unclassified_change_counts_as_every_name():
    new = digests(headlamp="a", sonarr="s", cluster_vars="v", _unclassified="u2")
    result = changed_set(new, OLD, GRAPH)
    assert result.names == {"headlamp", "sonarr", "cluster-vars"}
    assert "_unclassified" in result.widened


def test_no_newer_digests_json_counts_as_every_listed_kustomization():
    result = changed_set(None, OLD, {**GRAPH, "radarr": []})
    assert result.names == {"headlamp", "sonarr", "cluster-vars", "radarr"}
    assert result.widened


def test_a_malformed_file_counts_as_every_name():
    result = changed_set(OLD, {"sonarr": {"own": "x"}}, GRAPH)
    assert result.names == {"headlamp", "sonarr", "cluster-vars"}
    assert result.widened == "the older digests.json is malformed"


def test_a_dependent_of_a_changed_name_is_in_the_set():
    graph = {**GRAPH, "headlamp": ["cluster-vars"], "sonarr": ["headlamp"]}
    new = digests(headlamp="a", sonarr="s", cluster_vars="v2", _unclassified="u")
    assert changed_set(new, OLD, graph).names == {"cluster-vars", "headlamp", "sonarr"}


def test_an_added_name_is_in_the_set_and_a_removed_one_is_not():
    new = digests(headlamp="a", radarr="r", cluster_vars="v", _unclassified="u")
    assert changed_set(new, OLD, GRAPH).names == {"radarr"}


def test_a_suspended_kustomization_is_left_out():
    new = digests(headlamp="b", sonarr="s2", cluster_vars="v", _unclassified="u")
    assert changed_set(new, OLD, GRAPH, suspended={"sonarr"}).names == {"headlamp"}


def test_a_deferred_dependent_no_digests_json_keys_is_in_the_set_and_not_direct():
    """D4's `<tag>-deferred` is a Kustomization, never a key of `digests.json`."""
    graph = {**GRAPH, "headlamp-deferred": ["headlamp"]}
    new = digests(headlamp="b", sonarr="s", cluster_vars="v", _unclassified="u")
    result = changed_set(new, OLD, graph)
    assert result.names == {"headlamp", "headlamp-deferred"}
    assert result.direct == {"headlamp"}


def test_a_dependent_the_newer_file_removes_is_not_in_the_set():
    graph = {**GRAPH, "sonarr": ["headlamp"]}
    new = digests(headlamp="b", cluster_vars="v", _unclassified="u")
    assert changed_set(new, OLD, graph).names == {"headlamp"}


def test_a_widened_set_takes_in_every_unkeyed_kustomization_and_is_all_direct():
    graph = {**GRAPH, "headlamp-deferred": ["headlamp"]}
    result = changed_set(OLD, None, graph)
    assert result.names == {"headlamp", "sonarr", "cluster-vars", "headlamp-deferred"}
    assert result.direct == result.names


def _with_soak(**footprints: str) -> dict:
    """`digests` with `soak` beside the tags, each tag carrying `suspended` as D5.1a2 writes it."""
    found = digests(**footprints)
    for name in ("headlamp", "sonarr"):
        found[name]["suspended"] = False
    return found


SOAK_GRAPH = {**GRAPH, "soak": []}
SOAK_OLD = _with_soak(
    headlamp="a", sonarr="s", cluster_vars="v", soak="k", _unclassified="u"
)


def test_soak_joins_a_set_that_holds_a_tag_as_a_direct_member():
    new = _with_soak(
        headlamp="b", sonarr="s", cluster_vars="v", soak="k", _unclassified="u"
    )
    result = changed_set(new, SOAK_OLD, SOAK_GRAPH)
    assert result.names == result.direct == {"headlamp", "soak"}


def test_soak_stays_out_of_a_set_that_holds_no_tag():
    new = _with_soak(
        headlamp="a", sonarr="s", cluster_vars="v2", soak="k", _unclassified="u"
    )
    assert changed_set(new, SOAK_OLD, SOAK_GRAPH).names == {"cluster-vars"}


def test_soak_stays_out_when_its_only_changed_tag_is_suspended():
    new = _with_soak(
        headlamp="b", sonarr="s", cluster_vars="v", soak="k", _unclassified="u"
    )
    assert changed_set(new, SOAK_OLD, SOAK_GRAPH, {"headlamp"}).names == frozenset()


def test_a_moved_tags_own_predecessor_kinds_join_the_set_as_direct_members():
    """`<tag>-precheck` sits above `<tag>` in the chain, so only the tag's footprint brings it in.

    Only `<tag>-` names are the tag's own predecessors; `sonarr-deferred` is sonarr's.
    """
    graph = {
        **GRAPH,
        "headlamp": ["headlamp-precheck", "headlamp-prepull", "sonarr-deferred"],
        "sonarr-deferred": [],
        "headlamp-precheck": [],
        "headlamp-prepull": [],
        "sonarr": ["sonarr-precheck", "headlamp"],
        "sonarr-precheck": [],
    }
    new = digests(headlamp="b", sonarr="s", cluster_vars="v", _unclassified="u")
    result = changed_set(new, OLD, graph)
    # sonarr joins as a dependent, and its own precheck, whose files did not move, stays out.
    assert result.names == {
        "headlamp",
        "headlamp-precheck",
        "headlamp-prepull",
        "sonarr",
    }
    assert result.direct == {"headlamp", "headlamp-precheck", "headlamp-prepull"}
