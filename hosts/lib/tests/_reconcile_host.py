"""A fake daniel-pi0 for `hosts/lib/homelab-reconcile`: stub state, a manifest, and a runner.

`_reconcile_stub.py` documents the stub's state. Reconcile runs under this interpreter.
"""

import io
import json
import marshal
import subprocess
import sys
import time
from pathlib import Path

from lib.proc_testing import run, write_exec
from lib.repo_paths import REPO

RECONCILE = REPO / "hosts" / "lib" / "homelab-reconcile"
STUB = Path(__file__).with_name("_reconcile_stub.py")
COMMANDS = (
    "hostname",
    "dpkg-query",
    "dpkg",
    "crontab",
    "systemctl",
    "sysctl",
    "systemd-tmpfiles",
    "locale-gen",
    "sshd",
    "squid",
    "rsyslogd",
    "ufw",
    "iptables",
    "getent",
    "usermod",
    "systemd-sysusers",
    "virsh",
    "udevadm",
)
# The verbs that change a unit, as opposed to the reads reconcile asks before acting.
ACTIONS = frozenset({"start", "stop", "restart", "try-restart"})

# Every systemctl verb that changes a unit or its failed state, `reset-failed` included.
WRITES = ACTIONS | {"reset-failed"}
SECRETS_UNIT = "homelab-secrets.service"

V1 = "0.100+gaaaaaaaaaaaa"
UNIT_DIR = "usr/lib/systemd/system"
# A real host manifest makes ~800 stub calls of ~10 ms each; a loaded host stretches that past 60 s.
RECONCILE_TIMEOUT = 300


def _wrapper(command: str) -> str:
    """The `PATH` entry for `command`: a Python script that hands its argv to the stub.

    The kernel runs it directly, with no shell between. `-S` skips `site`, which the stub's
    standard-library imports do not need. Importing the stub, rather than running it as a
    script, lets Python cache its bytecode instead of compiling it on every call.
    """
    return (
        f"#!{sys.executable} -S\n"
        "import sys\n"
        f"sys.path.insert(0, {str(STUB.parent)!r})\n"
        f"import {STUB.stem}\n"
        f"sys.exit({STUB.stem}.main({command!r}, sys.argv[1:]))\n"
    )


class Node:
    """A fake daniel-pi0: the stub's state, the files reconcile reads, and a way to run it."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "root"
        self.stub = tmp_path / "stub"
        self.bin = tmp_path / "bin"
        # A test drops /usr/bin from this to make a host binary absent, not merely stubbed.
        self.path = f"{self.bin}:/usr/bin:/bin"
        for directory in (self.root, self.stub, self.bin):
            directory.mkdir()
        for command in COMMANDS:
            write_exec(self.bin / command, _wrapper(command))
        self.lock = self.root / "var/lib/dpkg/lock-frontend"
        self.lock.parent.mkdir(parents=True)
        self.lock.touch()
        self.applied_path = self.root / "var/lib/homelab-reconcile/applied.json"
        self.manifest_path = self.root / "usr/lib/homelab/manifest.json"
        self.state: dict = {
            "host": "daniel-pi0",
            "installed": {
                "homelab-updater": ["ii ", V1],
                "homelab-daniel-pi0": ["ii ", V1],
            },
            "units": {},
            "fail": [],
            "owned": [],
            "crontabs": {},
            "commands": {},
            "ufw": {"active": True, "rules": [], "fail": []},
        }
        self.manifest: dict = {
            "units": {},
            "enable_links": [],
            "legacy": [],
            "reconcilers": [],
        }

    def unit(
        self,
        name: str,
        text: str = "[Unit]\n",
        *,
        active: str = "inactive",
        load: str = "loaded",
        enabled: str = "disabled",
        linked: bool = False,
        policy: str | None = None,
    ) -> None:
        """Ship unit `name`: its file, its manifest entry, its enable link and its live state."""
        self.write_unit(name, text)
        self.manifest["units"][name] = {"policy": policy} if policy else {}
        if linked:
            self.manifest["enable_links"].append(name)
        self.state["units"][name] = {"load": load, "active": active, "enabled": enabled}

    def write_unit(self, name: str, text: str) -> None:
        path = self.root / UNIT_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def write_dropin(self, name: str, text: str) -> None:
        path = self.root / UNIT_DIR / f"{name}.d" / "50-homelab.conf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def drop(self, name: str) -> None:
        """Remove unit `name` from the package, as an upgrade that drops it would."""
        del self.manifest["units"][name]
        if name in self.manifest["enable_links"]:
            self.manifest["enable_links"].remove(name)
        (self.root / UNIT_DIR / name).unlink()

    def unlink(self, name: str) -> None:
        self.manifest["enable_links"].remove(name)

    def _prepare(self) -> dict[str, str]:
        # The JSON round trip gives the stub the same lists and string keys json.loads would.
        shaped = json.loads(json.dumps(self.state))
        (self.stub / "state.marshal").write_bytes(marshal.dumps(shaped))
        (self.stub / "calls.marshal").write_bytes(b"")
        self.write_manifest()
        return {
            "PATH": self.path,
            "HOMELAB_ROOT": str(self.root),
            "STUB_STATE": str(self.stub),
        }

    def write_manifest(self) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(self.manifest))

    def run(self, *args: str) -> subprocess.CompletedProcess:
        result = run(
            [sys.executable, str(RECONCILE), *args],
            env=self._prepare(),
            timeout=RECONCILE_TIMEOUT,
        )
        self.load_state()
        return result

    def load_state(self) -> None:
        """Read back into `state` what the stub's calls left it."""
        self.state = marshal.loads((self.stub / "state.marshal").read_bytes())

    def command(self) -> tuple[list[str], dict[str, str]]:
        """The argv and environment that run reconcile on the current state, for a caller that starts it."""
        return [sys.executable, str(RECONCILE)], self._prepare()

    def start(self) -> subprocess.Popen:
        """Start reconcile without waiting for it; `finish` collects it."""
        return subprocess.Popen(
            [sys.executable, str(RECONCILE)],
            env=self._prepare(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def wait_until_blocked(self, process: subprocess.Popen) -> None:
        """Return once `process` waits for the dpkg lock, which the caller holds."""
        waiter = f":{self.lock.stat().st_ino} "
        deadline = time.monotonic() + 30
        while not any(
            "->" in line and waiter in line
            for line in Path("/proc/locks").read_text().splitlines()
        ):
            assert process.poll() is None, process.communicate()
            assert time.monotonic() < deadline, "reconcile never waited on the lock"
            time.sleep(0.01)

    def finish(self, process: subprocess.Popen) -> int:
        try:
            process.communicate(timeout=RECONCILE_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        self.load_state()
        return process.returncode

    def calls(self, command: str | None = None) -> list[dict]:
        records = io.BytesIO((self.stub / "calls.marshal").read_bytes())
        calls = []
        while records.tell() < len(records.getbuffer()):
            calls.append(marshal.load(records))
        return [call for call in calls if command is None or call["argv"][0] == command]

    def actions(self) -> list[list[str]]:
        """Each systemctl call that changes a unit, as [verb, unit]."""
        return [
            call["argv"][1:]
            for call in self.calls("systemctl")
            if call["argv"][1] in ACTIONS
        ]

    def writes(self) -> list[list[str]]:
        """Each systemctl call that changes a unit or clears its failure, as [verb, unit]."""
        return [
            call["argv"][1:]
            for call in self.calls("systemctl")
            if call["argv"][1] in WRITES
        ]

    def rule(self, name: str, text: str = 'ACTION=="add"\n') -> None:
        """Ship (or rewrite) the udev rule file `name` under /usr/lib/udev/rules.d."""
        path = self.root / "usr/lib/udev/rules.d" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def drop_rule(self, name: str) -> None:
        (self.root / "usr/lib/udev/rules.d" / name).unlink()

    def udevadm(self) -> list[list[str]]:
        """Each udevadm call, as its arguments."""
        return [call["argv"][1:] for call in self.calls("udevadm")]

    def secrets(
        self,
        outputs: list[dict] | None = None,
        credentials: list[str] | None = None,
        digest: str = "a" * 64,
    ) -> None:
        """Make this a package that ships `secrets-unit`: the digest, secrets.json and the unit."""
        self.manifest["secrets_inputs_sha256"] = digest
        self.unit(SECRETS_UNIT, "[Service]\nType=oneshot\n", active="active")
        path = self.root / "usr/lib/homelab/secrets.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"credentials": credentials or [], "outputs": outputs or []})
        )

    def output_file(self, destination: str, *, persist: bool = False) -> None:
        """Write the rendered output `homelab-secrets` would have left at `destination`."""
        top = "var/lib/homelab-secrets" if persist else "run/homelab-secrets"
        path = self.root / top / destination
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("rendered\n")

    def credential(self, key: str) -> None:
        path = self.root / "run/credstore" / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("value\n")

    @property
    def pending_path(self) -> Path:
        return self.root / "run/homelab-secrets/pending.json"

    def queue(self, *units: str) -> None:
        self.pending_path.parent.mkdir(parents=True, exist_ok=True)
        self.pending_path.write_text(json.dumps(sorted(units)))

    def pending(self) -> list[str]:
        return json.loads(self.pending_path.read_text())

    def applied(self) -> dict:
        return json.loads(self.applied_path.read_text())
