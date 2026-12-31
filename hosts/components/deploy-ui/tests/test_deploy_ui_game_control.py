"""The Games panel's reads and writes, over a fake of the app's subprocess edge."""

import json
import threading
from pathlib import Path

import pytest

from deploy_ui_lib import deploy_ui_game_control as game_control
from deploy_ui_lib.deploy_ui_games import Game
from deploy_ui_lib.deploy_ui_reads import Unavailable
from test_deploy_ui_states import make_config

GAMES = (
    Game("valheim", ("valheim", "valheim-stats")),
    Game("terraria", ("terraria",), start_refused="issue #822"),
)
TOKEN = "games-token-value"
VIEW = ("kubectl", "config", "view", "--raw", "--minify", "-o")
APISERVER = {
    (*VIEW, "jsonpath={.clusters[0].cluster.server}"): ("https://127.0.0.1:6443", 0),
    (*VIEW, "jsonpath={.clusters[0].cluster.certificate-authority-data}"): (
        "Q0EK",
        0,
    ),
    ("curl",): ("{}", 0),
}
PODS = ("kubectl", "-n", "homelab", "get", "pods")


class FakeOut:
    """Answers each argv prefix with canned stdout, or raises for a nonzero rc."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, argv, timeout, ok_rcs=(0,), merge_stderr=False, stdin=None):
        self.calls.append((argv, stdin))
        for prefix, (out, rc) in self.table.items():
            if tuple(argv[: len(prefix)]) == prefix:
                if rc:
                    raise Unavailable(f"{argv[0]} exited {rc}: ")
                return out
        return ""


def _control(
    tmp_path: Path,
    table,
    restart_wait_s=300,
):
    creds = tmp_path / "creds"
    creds.mkdir(exist_ok=True)
    (creds / game_control.GAMES_TOKEN).write_text(TOKEN + "\n")
    config = make_config(
        tmp_path, games=GAMES, credentials_dir=creds, restart_wait_s=restart_wait_s
    )
    control = game_control.GameControl(config, FakeOut(table), sleep=lambda s: None)
    audited: list[str] = []
    control.audit = audited.append
    return control, audited


def _scale_calls(control):
    return [(argv, stdin) for argv, stdin in control._out.calls if argv[0] == "curl"]


def _act(control, game, action):
    return control.game_action({"game": game, "action": action})


def _finish_restart(control):
    """The half of a valheim restart that runs on its own thread, on this one."""
    restart = control._restarts["valheim"] = object()
    control.finish_restart(GAMES[0], restart)


@pytest.mark.parametrize(("action", "replicas"), [("start", 1), ("stop", 0)])
def test_start_and_stop_scale_every_deployment_of_the_game_is_clean(
    tmp_path, action, replicas
):
    # fact: docs/deploy/landing/deploy-page.md#Starting and stopping a game
    control, audited = _control(tmp_path, APISERVER)
    assert _act(control, "valheim", action)[0] == 200
    calls = _scale_calls(control)
    assert [argv[-1] for argv, _ in calls] == [
        f"https://127.0.0.1:6443/apis/apps/v1/namespaces/homelab/deployments/{d}"
        f"/scale?fieldManager={game_control.GAMES_FIELD_MANAGER}"
        for d in ("valheim", "valheim-stats")
    ]
    for argv, stdin in calls:
        assert argv[argv.index("--data") + 1] == json.dumps(
            {"spec": {"replicas": replicas}}
        )
        assert stdin == f"Authorization: Bearer {TOKEN}\n"
        assert not any(TOKEN in arg for arg in argv)
    assert audited == [f"action=game-{action} game=valheim"]


@pytest.mark.parametrize("action", ["start", "restart"])
def test_a_refused_start_scales_nothing_is_flagged(tmp_path, action):
    # fact: docs/deploy/landing/deploy-page.md#Starting and stopping a game
    control, audited = _control(tmp_path, APISERVER)
    status, text = _act(control, "terraria", action)
    assert (status, "issue #822" in text) == (409, True)
    assert _scale_calls(control) == [] and audited == []


def test_a_restart_starts_the_game_once_its_pods_are_gone_is_clean(tmp_path):
    # fact: docs/deploy/landing/deploy-page.md#Starting and stopping a game
    table = {**APISERVER, PODS: ("pod/valheim-abc\n", 0)}
    control, audited = _control(tmp_path, table)
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            table[PODS] = ("", 0)

    control.sleep = wait
    _finish_restart(control)
    out = control._out
    assert isinstance(out, FakeOut)
    calls = [argv for argv, _ in out.calls if argv[1] != "config"]
    assert [argv[0] for argv in calls] == ["kubectl"] * 3 + ["curl"] * 2
    for look in calls[:3]:
        assert look[look.index("-l") + 1] == "app in (valheim,valheim-stats)"
    assert [argv[argv.index("--data") + 1] for argv, _ in _scale_calls(control)] == [
        json.dumps({"spec": {"replicas": 1}})
    ] * 2
    assert audited == ["action=game-restart game=valheim result=started"]


def test_a_restart_whose_pods_never_go_leaves_the_game_stopped_is_flagged(tmp_path):
    # fact: docs/deploy/landing/deploy-page.md#Starting and stopping a game
    control, audited = _control(
        tmp_path, {**APISERVER, PODS: ("pod/valheim-abc\n", 0)}, restart_wait_s=0
    )
    _finish_restart(control)
    assert _scale_calls(control) == []
    assert "result=left-stopped" in audited[0]


def test_a_restart_stops_the_game_then_starts_it_again_is_clean(tmp_path):
    # fact: docs/deploy/landing/deploy-page.md#Starting and stopping a game
    control, audited = _control(tmp_path, {**APISERVER, PODS: ("", 0)})
    restarted = threading.Event()

    def audit(line: str) -> None:
        audited.append(line)
        if "result=" in line:
            restarted.set()

    control.audit = audit
    status, text = _act(control, "valheim", "restart")
    # The restart's thread can end before this line, so wait on its last effect, not on it.
    assert restarted.wait(timeout=5)
    assert (status, "starts again" in text) == (200, True)
    replicas = [
        json.loads(argv[argv.index("--data") + 1])["spec"]["replicas"]
        for argv, _ in _scale_calls(control)
    ]
    assert replicas == [0, 0, 1, 1]
    assert audited == [
        "action=game-restart game=valheim",
        "action=game-restart game=valheim result=started",
    ]


@pytest.mark.parametrize("action", ["start", "stop"])
def test_a_press_during_a_restarts_wait_decides_what_runs(tmp_path, action):
    # fact: docs/deploy/landing/deploy-page.md#Starting and stopping a game
    control, audited = _control(tmp_path, {**APISERVER, PODS: ("pod/valheim-abc\n", 0)})

    def press(_seconds: float) -> None:
        _act(control, "valheim", action)

    control.sleep = press
    _finish_restart(control)
    assert len(_scale_calls(control)) == 2
    assert audited == [
        f"action=game-{action} game=valheim",
        "action=game-restart game=valheim result=superseded",
    ]
