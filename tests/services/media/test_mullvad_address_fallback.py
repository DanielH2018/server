"""The wireguard sidecar starts its tunnel although Mullvad's API answers with an error.

The Mullvad mod writes the API's answer into `wg0.conf` as the address, whatever the answer is.
`files/mullvad-address.sh` runs between the mod and wg-quick. Each test writes a config as the mod
does and runs the script over it, with its absolute paths moved under a sandbox root and a stub
`wg`.
"""

import pytest

from _helpers import K8S_ROLES
from _k8s_render import rendered_role_docs
from lib.proc_testing import fake_bin, run

SCRIPT = K8S_ROLES / "qbittorrent/files/mullvad-address.sh"
HOOK = "/custom-cont-init.d/mullvad-address.sh"
GOOD = "10.64.20.230/32"
THROTTLED = '{"detail":"Request was throttled. Expected available in 200 seconds."}'
HTML = "<html>\n<head><title>502 Bad Gateway</title></head>\n</html>"
# wg-quick's config as the mod writes it, the kill-switch in PostUp included.
CONF = """[Interface]
PrivateKey = {key}
Address = {address}
DNS = 10.64.0.1
PostUp = iptables -A OUTPUT ! -o %i -m mark ! --mark $(wg show %i fwmark) -j REJECT;
PreDown = iptables -D OUTPUT ! -o %i -m mark ! --mark $(wg show %i fwmark) -j REJECT;

[Peer]
PublicKey = relay
Endpoint = 192.0.2.1:51820
AllowedIPs = 0.0.0.0/0
"""


class Sidecar:
    """The two volumes the script reads, and the container-local config the mod writes."""

    def __init__(self, tmp_path):
        self.mod_dir = tmp_path / "opt"
        self.link = tmp_path / "config/wg_confs/wg0.conf"
        self.saved = tmp_path / "modcache/mullvad-address"
        for directory in (self.mod_dir, self.link.parent, self.saved.parent):
            directory.mkdir(parents=True)
        self.link.symlink_to(self.mod_dir / "us-qas-wg-302.conf")
        self.script = tmp_path / "mullvad-address.sh"
        text = SCRIPT.read_text()
        for path in ("/config/", "/modcache/"):
            assert f"={path}" in text
            text = text.replace(f"={path}", f"={tmp_path}{path}")
        self.script.write_text(text)
        self.stubs = fake_bin(tmp_path / "bin", wg="#!/bin/sh\nsed 's/^/pub-/'\n")

    def start(self, answer: str, key: str = "key-one") -> tuple[int, str, str]:
        """One start: the exit code, the config wg-quick reads, and the script's output."""
        self.link.write_text(CONF.format(key=key, address=answer))
        done = run(["bash", str(self.script)], stub_bin=self.stubs)
        return done.returncode, self.link.read_text(), done.stdout + done.stderr


@pytest.fixture
def sidecar(tmp_path):
    return Sidecar(tmp_path)


@pytest.mark.parametrize(
    "answer", [THROTTLED, HTML, ""], ids=["json-error", "html-error", "empty"]
)
def test_a_bad_answer_gets_the_address_of_the_last_good_start(sidecar, answer):
    # The whole config is compared, so the kill-switch lines come through unchanged.
    # fact: k8s/roles/qbittorrent/CLAUDE.md#The sidecar resets the netns on every start: the gate goes up before the tunnel comes down
    good = CONF.format(key="key-one", address=GOOD)
    assert sidecar.start(GOOD)[:2] == (0, good)
    rc, conf, out = sidecar.start(answer)
    assert (rc, conf) == (0, good)
    assert sidecar.link.is_symlink(), "the config must stay out of the /config volume"
    assert "key-one" not in out


def test_a_bad_answer_leaves_the_saved_address_in_place(sidecar):
    sidecar.start(GOOD)
    before = sidecar.saved.read_text()
    sidecar.start(THROTTLED)
    assert sidecar.saved.read_text() == before


def test_a_rotated_key_never_gets_the_old_keys_address(sidecar):
    sidecar.start(GOOD)
    rc, conf, _out = sidecar.start(THROTTLED, key="key-two")
    assert (rc, conf) == (1, CONF.format(key="key-two", address=THROTTLED))


def test_a_first_start_with_a_bad_answer_leaves_the_config_to_fail(sidecar):
    rc, conf, _out = sidecar.start(THROTTLED)
    assert (rc, conf) == (1, CONF.format(key="key-one", address=THROTTLED))


@pytest.mark.parametrize("role", ["qbittorrent", "slskd"])
def test_the_image_runs_the_script_and_only_it_after_the_mod(role):
    docs = [doc for _role, _tpl, doc in rendered_role_docs(role)]
    spec = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"][
        "spec"
    ]
    wg = next(c for c in spec["initContainers"] if c["name"] == "wireguard")
    (mount,) = [
        m
        for m in wg["volumeMounts"]
        if m["mountPath"].startswith("/custom-cont-init.d")
    ]
    assert mount["mountPath"] == HOOK
    volume = next(v for v in spec["volumes"] if v["name"] == mount["name"])
    # The image skips a file there that is not executable.
    assert volume["configMap"]["defaultMode"] == 0o555
    carried = next(
        d
        for d in docs
        if d["kind"] == "ConfigMap"
        and d["metadata"]["name"] == volume["configMap"]["name"]
    )
    assert carried["data"][mount["subPath"]].strip() == SCRIPT.read_text().strip()
