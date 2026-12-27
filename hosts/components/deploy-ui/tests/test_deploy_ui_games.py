"""Readers behind the Games panel."""

import json

import pytest

from deploy_ui_lib import deploy_ui_games as games

GAMES = (games.Game("valheim", ("valheim", "valheim-stats")),)


def _deployment(name, replicas, ready=0):
    return {
        "metadata": {"name": name},
        "spec": {"replicas": replicas},
        "status": {"readyReplicas": ready} if ready else {},
    }


def _pod(app, phase="Running", ready=True):
    return {
        "metadata": {"name": f"{app}-abc", "labels": {"app": app}},
        "status": {
            "phase": phase,
            "startTime": "2026-11-14T10:00:00Z",
            "containerStatuses": [{"ready": ready, "restartCount": 2}],
        },
    }


def _rows(deployments, pods):
    return games.game_rows(
        GAMES, json.dumps({"items": deployments}), json.dumps({"items": pods})
    )


def test_load_games_reads_each_game_its_server_and_refusal_is_clean():
    loaded = games.load_games(
        json.dumps(
            [
                {
                    "name": "terraria",
                    "deployments": ["terraria", "terraria-stats"],
                    "start_refused": "issue #822",
                },
                {"name": "valheim", "deployments": ["valheim", "valheim-stats"]},
            ]
        )
    )
    assert [g.name for g in loaded] == ["terraria", "valheim"]
    assert loaded[1].server == "valheim"
    assert loaded[1].deployments == ("valheim", "valheim-stats")
    assert (loaded[0].start_refused, loaded[1].start_refused) == ("issue #822", "")


@pytest.mark.parametrize(
    ("deployments", "pods", "state"),
    [
        (
            [_deployment("valheim", 1, 1), _deployment("valheim-stats", 1, 1)],
            [_pod("valheim"), _pod("valheim-stats")],
            "running",
        ),
        (
            [_deployment("valheim", 1), _deployment("valheim-stats", 1, 1)],
            [_pod("valheim", "Pending", ready=False), _pod("valheim-stats")],
            "starting",
        ),
        (
            [_deployment("valheim", 0), _deployment("valheim-stats", 0)],
            [_pod("valheim")],
            "stopping",
        ),
        (
            [_deployment("valheim", 1, 1), _deployment("valheim-stats", 0)],
            [_pod("valheim")],
            "partial",
        ),
        ([_deployment("valheim", 0)], [], "missing"),
    ],
    ids=["running", "starting", "stopping", "partial", "missing"],
)
def test_a_games_state_follows_its_replicas_and_pods(deployments, pods, state):
    assert _rows(deployments, pods)[0]["state"] == state
