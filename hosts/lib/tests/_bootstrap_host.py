"""A fake host for `hosts/bootstrap-host.sh`: stub commands, a HOMELAB_ROOT and an offline kit.

The script runs under stub `hostname`, `apt-get`, `dpkg`, `dpkg-deb`, `dpkg-query`, `systemctl`,
`systemd-sysusers`, `systemd-tmpfiles`, `fallocate`, `mkswap`, `swapon`, `id`, `getent`,
`groupadd`, `usermod`, `snap`, `rkhunter`, `aideinit` and `curl`, and the real `gpg`,
`age-keygen`, `git`, `tar` and coreutils. Its pins name production digests, so `pin` rewrites a
digest in the scratch COPY of the script to the fixture's own. A case that wants the production pin to refuse leaves it alone.
"""

import hashlib
import io
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

from lib.proc_testing import write_exec
from lib.repo_paths import REPO
from validate import bootstrap_kit
from validate.validate_lib.bootstrap_plan import kit_pins

SCRIPT = REPO / "hosts" / "bootstrap-host.sh"
KEYRING = REPO / "hosts" / "keys" / "homelab-archive-keyring.gpg"
INSTALLED_KEYRING = "usr/share/keyrings/homelab-archive-keyring.gpg"
SOURCES = "etc/apt/sources.list.d/homelab.sources"
AGE_KEY = "etc/homelab/age.key"
NFPM_ARCHIVE = next(
    name for name in kit_pins(SCRIPT.read_text(), "amd64") if name.startswith("nfpm_")
)
UV_ARCHIVE = "uv-x86_64-unknown-linux-gnu.tar.gz"
HOST_PYTHON = "3.14.6"
UV_LOCK = "version = 1\n"
# A tools block between a top-level comment and the end, as homelab-tools' package.yml has it.
TOOLS_SPEC = (
    "name: homelab-tools\n# the tools each architecture ships\ntools_on:\n  arm64: [sops]\n"
    "tools:\n  sops:\n    amd64:\n      # renovate: depName=getsops/sops\n      version: v1\n"
)

AGENT_ENV = {
    "K3S_URL": "https://server.invalid:6443",
    "K3S_TOKEN": "secret-token-value",
}

# WRONG_UNIT=1 creates the other mode's unit, FAIL_RUNS=n fails the first n runs, HANG_RUNS=n makes
# the first n runs wait on a child process that does not return.
INSTALLER = """#!/bin/sh
echo run >> "$HOMELAB_ROOT/installer.runs"
if [ "$(wc -l < "$HOMELAB_ROOT/installer.runs")" -le "${HANG_RUNS:-0}" ]; then
    /bin/sleep 3600
fi
if [ "$(wc -l < "$HOMELAB_ROOT/installer.runs")" -le "${FAIL_RUNS:-0}" ]; then
    echo '[ERROR]  Download failed' >&2
    exit 1
fi
echo "$INSTALL_K3S_EXEC $INSTALL_K3S_VERSION skipenable=$INSTALL_K3S_SKIP_ENABLE \
skipstart=$INSTALL_K3S_SKIP_START skipdownload=$INSTALL_K3S_SKIP_DOWNLOAD \
url=${K3S_URL:-unset} token=${K3S_TOKEN:+set}" \
> "$HOMELAB_ROOT/installer.args"
mkdir -p "$HOMELAB_ROOT/etc/systemd/system"
mode=$INSTALL_K3S_EXEC
if [ -n "${WRONG_UNIT:-}" ]; then
    case "$mode" in server) mode=agent ;; *) mode=server ;; esac
fi
case "$mode" in
    server) : > "$HOMELAB_ROOT/etc/systemd/system/k3s.service" ;;
    agent) : > "$HOMELAB_ROOT/etc/systemd/system/k3s-agent.service" ;;
esac
"""
K3S_VERSION = re.findall(r"^K3S_VERSION=(\S+)$", SCRIPT.read_text(), re.MULTILINE)[0]
K3S_BINARY = f"#!/bin/sh\necho 'k3s version {K3S_VERSION}'\n"
# ANCHOR_EXIT is the anchor call's exit; the first VENV_FAILURES `python --version` calls fail;
# `fetch-tools` lists its cache in tools-cache.listing.
UV_STUB = """#!/bin/sh
echo "$PWD: $*" >> "$HOMELAB_ROOT/uv.calls"
case "$*" in
    *bootstrap_anchor*) exit "${ANCHOR_EXIT:-0}" ;;
    *"python --version")
        [ "$(grep -c 'python --version' "$HOMELAB_ROOT/uv.calls")" -gt "${VENV_FAILURES:-0}" ] ;;
    *" render "*)
        for arg; do [ "$prev" = --out ] && out=$arg; prev=$arg; done
        for dir in packages/homelab-tools/amd64 packages/homelab-updater hosts/daniel-box; do
            mkdir -p "$out/$dir"; : > "$out/$dir/nfpm.yaml"
        done ;;
    *" fetch-tools "*)
        for arg; do [ "$prev" = --cache ] && cache=$arg; prev=$arg; done
        ls "$cache" > "$HOMELAB_ROOT/tools-cache.listing" ;;
esac
"""
# As sysusers does, a held uid or gid is replaced by the first free one down from 999.
SYSUSERS_STUB = """echo "sysusers $*" >> {log}
[ -n "$1" ] || exit 0
while read -r kind name ids _; do
    if [ "$kind" = g ]; then
        grep -q "^$name:" {group} && continue
        gid=$ids
        if cut -d: -f3 {group} | grep -qx "$gid"; then
            gid=999
            while cut -d: -f3 {group} | grep -qx "$gid"; do gid=$((gid - 1)); done
        fi
        echo "$name:x:$gid:" >> {group}
        continue
    fi
    [ "$kind" = u ] || continue
    grep -q "^$name:" {passwd} && continue
    uid=${{ids%%:*}} gid=${{ids#*:}}
    if cut -d: -f3 {passwd} | grep -qx "$uid"; then
        uid=999
        while cut -d: -f3 {passwd} | grep -qx "$uid"; do uid=$((uid - 1)); done
    fi
    echo "$name:x:$uid:$gid::/:/usr/sbin/nologin" >> {passwd}
done < "$1"
"""
NFPM_STUB = """#!/bin/sh
for arg; do [ "$prev" = --target ] && target=$arg; prev=$arg; done
echo "$HOMELAB_VERSION" >> "$HOMELAB_ROOT/nfpm.versions"
: > "${target}$(basename "$PWD")_0_amd64.deb"
"""


def group(pattern: str, text: str, flags: int = 0) -> str:
    """The first group of `pattern` in `text`; a pattern that finds nothing fails the test."""
    match = re.search(pattern, text, flags)
    assert match, f"{pattern!r} matches nothing"
    return match[1]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tarball(member: str, body: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = body.encode()
        info = tarfile.TarInfo(member)
        info.size, info.mode = len(data), 0o755
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeHost:
    """A scratch directory holding the script, its keyring, stub commands and a HOMELAB_ROOT."""

    def __init__(self, tmp_path: Path, hostname: str = "daniel-pi") -> None:
        self.dir = tmp_path / "copy"
        self.dir.mkdir()
        shutil.copy(SCRIPT, self.dir / SCRIPT.name)
        self.keyring = self.dir / KEYRING.name
        shutil.copy(KEYRING, self.keyring)
        self.root = tmp_path / "root"
        self.root.mkdir()
        self.calls = tmp_path / "apt-get.calls"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        # The real age-keygen, wherever this machine keeps it: `run` pins PATH to system paths.
        self.tools = tmp_path / "tools"
        self.tools.mkdir()
        if keygen := shutil.which("age-keygen"):
            (self.tools / "age-keygen").symlink_to(keygen)
        self.kit = tmp_path / "kit"
        self.kit.mkdir()
        self.log = tmp_path / "commands.log"
        self.deb_tree = tmp_path / "deb-tree"
        self.deb_tree.mkdir()
        self._stub("hostname", f"echo {hostname}")
        self.apt_stub()
        self._stub("dpkg", "echo amd64")
        # Every .deb unpacks to deb_tree, whatever its name.
        self._stub(
            "dpkg-deb",
            f'echo "dpkg-deb $*" >> {self.log}; cp -R {self.deb_tree}/. "$3"',
        )
        self._stub("dpkg-query", "exit 1")
        self._stub("systemctl", f'echo "systemctl $*" >> {self.log}')
        self.passwd = tmp_path / "passwd"
        self.passwd.touch()
        self.group = tmp_path / "group"
        self.group.touch()
        self._stub(
            "systemd-sysusers",
            SYSUSERS_STUB.format(log=self.log, passwd=self.passwd, group=self.group),
        )
        self._stub("systemd-tmpfiles", f'echo "tmpfiles $*" >> {self.log}')
        self._stub("fallocate", f'echo "fallocate $*" >> {self.log}; : > "$3"')
        self._stub("mkswap", f'echo "mkswap $*" >> {self.log}')
        self._stub(
            "swapon", f'[ "$1" = --show=NAME ] || echo "swapon $*" >> {self.log}'
        )
        self._stub("id", "echo ubuntu")
        self._stub(
            "getent",
            f'[ "$1" = passwd ] && grep "^$2:" {self.passwd} && exit 0\n'
            f'[ "$1" = group ] && grep "^$2:" {self.group} || exit 2',
        )
        self._stub("groupadd", f'echo "groupadd $*" >> {self.log}')
        self._stub("usermod", f'echo "usermod $*" >> {self.log}')
        self._stub("dig", "echo 192.0.2.1")
        self._stub(
            "snap",
            f'if [ "$1" = list ]; then exit 1; else echo "snap $*" >> {self.log}; fi',
        )
        self._stub("rkhunter", f'echo "rkhunter $*" >> {self.log}')
        self._stub("aideinit", f'echo "aideinit $*" >> {self.log}')
        self._stub(
            "curl",
            'for arg; do [ "$prev" = -o ] && dest=$arg; prev=$arg; url=$arg; done\n'
            f'cp "{self.kit}/${{url##*/}}" "$dest"',
        )

    def _stub(self, name: str, body: str) -> None:
        write_exec(self.bin / name, f"{body}\n")

    def apt_stub(self, extra: str = "") -> None:
        """Stub `apt-get` to log its call and write the .deb a download names, then run `extra`."""
        self._stub(
            "apt-get",
            f'echo "$*" >> {self.calls}; echo "apt-get $*" >> {self.log}\n'
            'if [ "$1" = download ]; then : > "$2_0_amd64.deb"; fi\n'
            f"{extra}",
        )

    def declare_users(self, conf: str) -> None:
        """Make every .deb carry `conf` as its sysusers.d file."""
        path = self.deb_tree / "usr/lib/sysusers.d/homelab.conf"
        path.parent.mkdir(parents=True)
        path.write_text(conf)

    def add_user(self, name: str, uid: int) -> None:
        """Give the fake passwd and group files a user and its group, at gid `uid`, before the run."""
        with self.passwd.open("a") as passwd:
            passwd.write(f"{name}:x:{uid}:{uid}::/:/usr/sbin/nologin\n")
        with self.group.open("a") as group:
            group.write(f"{name}:x:{uid}:\n")

    def pin(self, old: str, new: str) -> None:
        """Replace the production digest `old` with `new` in the scratch copy of the script."""
        script = self.dir / SCRIPT.name
        text = script.read_text()
        assert old in text, f"the script no longer carries {old}"
        script.write_text(text.replace(old, new))

    def stock_kit(self) -> None:
        """Fill the kit with a fixture installer, k3s binary, nfpm and uv, and pin their digests."""
        script = (self.dir / SCRIPT.name).read_text()
        installer = INSTALLER.encode()
        (self.kit / "install.sh").write_bytes(installer)
        self.pin(group(r"K3S_INSTALL_SHA256=(\w+)", script), sha256(installer))
        (self.kit / "k3s").write_text(K3S_BINARY)
        (self.kit / "sha256sum-amd64.txt").write_text(
            f"{sha256(K3S_BINARY.encode())}  k3s\n{'0' * 64}  k3s-arm64\n"
        )
        for tool, archive, member, body in (
            ("nfpm", NFPM_ARCHIVE, "nfpm", NFPM_STUB),
            ("uv", UV_ARCHIVE, "uv-x86_64-unknown-linux-gnu/uv", UV_STUB),
        ):
            data = tarball(member, body)
            (self.kit / archive).write_bytes(data)
            # The first sha256 after the tool's amd64 key in the PINS block is amd64's.
            old = group(rf"  {tool}:\n    amd64:\n.*?sha256: (\w+)", script, re.DOTALL)
            self.pin(old, sha256(data))
        self.stamp_kit()

    def stamp_kit(self, lock: str = UV_LOCK, tools: str = TOOLS_SPEC) -> None:
        """Write the kit's stamp as `bootstrap_kit.py` does, for a clone holding `lock` and `tools`."""
        entries = bootstrap_kit.stamp(
            (self.dir / SCRIPT.name).read_text(),
            lock.encode(),
            HOST_PYTHON,
            tools,
            ["amd64"],
        )
        (self.kit / bootstrap_kit.KIT_STAMP).write_text(
            bootstrap_kit.stamp_text(entries, "f" * 40)
        )

    def clone(self, tmp_path: Path, pin_file: str = "estate/vars.yml") -> Path:
        """A one-commit git clone holding uv.lock, homelab-tools' package.yml and `pin_file`."""
        clone = tmp_path / "clone"
        variables = clone / pin_file
        variables.parent.mkdir(parents=True)
        variables.write_text(f'host_python_version: "{HOST_PYTHON}"\n')
        (clone / "uv.lock").write_text(UV_LOCK)
        tools = clone / bootstrap_kit.TOOLS_SPEC
        tools.parent.mkdir(parents=True, exist_ok=True)
        tools.write_text(TOOLS_SPEC)
        git = [
            "git",
            "-C",
            str(clone),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
        ]
        subprocess.run(
            [*git, "init", "-q"], check=True, capture_output=True, timeout=60
        )
        subprocess.run([*git, "add", "."], check=True, capture_output=True, timeout=60)
        subprocess.run(
            [*git, "commit", "-q", "-m", "x"],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return clone

    def run(self, *argv: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", str(self.dir / SCRIPT.name), *argv],
            env={
                "PATH": f"{self.bin}:/usr/bin:/bin:{self.tools}",
                "HOMELAB_ROOT": str(self.root),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def apt_calls(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def commands(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def written(self) -> list[Path]:
        return [path for path in self.root.rglob("*") if path.is_file()]


def stocked_server(tmp_path: Path) -> FakeHost:
    """A fake daniel-server with a stocked offline kit."""
    host = FakeHost(tmp_path, hostname="daniel-server")
    host.stock_kit()
    return host
