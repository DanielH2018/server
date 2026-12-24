"""A throwaway `secrets/` tree for the `secret.py` tests: four age keys made in `tmp_path`.

The fixture `.sops.yaml` has the real file's kinds of rule: the cluster's, daniel-server's and
daniel-box's, and the generic one. Every key is generated per test by `age-keygen`, never a
real one. Every sops call runs with `SOPS_AGE_KEY_FILE` on the fixture's daniel-box key and
`XDG_CONFIG_HOME` on an empty directory, so sops cannot also load this machine's own
`~/.config/sops/age/keys.txt`, and `SOPS_AGE_KEY` and `SOPS_AGE_KEY_CMD` are unset.

`sops` and `age-keygen` must be installed. Without them the fixture fails rather than skips:
CI's `pytest` job installs both, and a skip there would read as a pass.

`tests/leakguard.py` puts an exit-127 shim for `sops` first on PATH, because a test that
reached the real binary could decrypt a real secret. These tests need the real binary and reach
nothing but `tmp_path`, so the fixture links it into a directory of its own and puts that first
on the PATH it hands every sops call, the way leakguard lets a test that brings its own binary
win.
"""

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import yaml

from lib import secret_store
from lib.proc_testing import path_with
from renderer.renderer_lib.environment import RenderError
from secrets_mgmt.cluster_use import ClusterUse
from secrets_mgmt.secret import Tree, encrypt_value

# A sops or age-keygen call on a fixture this small takes well under a second.
TIMEOUT = 30

# Who reads each: the render names the two cluster ones, and the host packages the rest.
VALUES = {
    "cluster_token": "fixture-cluster-4kq",
    "shared_token": "fixture-shared-9zp",
    "host_token": "fixture-host-2mv",
    "box_token": "fixture-box-7wd",
}
CLUSTER_KEYS = ("cluster_token", "shared_token")
HOST_KEYS = {
    "daniel-server": ("host_token", "shared_token"),
    "daniel-box": ("box_token",),
}
KEYS = ("recovery", "daniel-box", "cluster", "daniel-server")
# Spelled out rather than worked out, so `recipients` is judged against it.
OWNERS = {
    "cluster_token": ("recovery", "daniel-box", "cluster"),
    "shared_token": ("recovery", "daniel-box", "cluster", "daniel-server"),
    "host_token": ("recovery", "daniel-box", "daniel-server"),
    "box_token": ("recovery", "daniel-box"),
}


@dataclass
class SecretTree:
    """A fixture repository, its keys' public halves and the environment sops runs in.

    Attributes:
        tree: The fixture repository's paths.
        public: Each key's public half, by the names in `KEYS`.
        keys: Where each key's private file is, by the same names.
        sops: The real sops binary.
        run: `subprocess.run` bound to the isolated sops environment.
        referenced: The secrets the fixture's cluster render names in a placeholder.
        whole: The secrets a `render_sops_manifests` entry of it names.
    """

    tree: Tree
    public: dict[str, str]
    keys: dict[str, Path]
    sops: Path
    run: partial
    referenced: set[str] = field(default_factory=lambda: set(CLUSTER_KEYS))
    whole: set[str] = field(default_factory=set)

    def render(self) -> ClusterUse:
        """The cluster render: it fails on a name it references that no secret holds."""
        names = set(secret_store.names(self.tree.secrets_dir))
        if missing := sorted((self.referenced | self.whole) - names):
            raise RenderError(f"'{missing[0]}' is undefined")
        return ClusterUse(keys=frozenset(self.referenced), whole=frozenset(self.whole))

    def file(self, name: str) -> Path:
        return secret_store.value_file(name, self.tree.secrets_dir)

    def snapshot(self) -> dict[str, bytes]:
        """Every file under `secrets/`, by relative path."""
        root = self.tree.secrets_dir
        return {
            p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }


def _sops_yaml(public: dict[str, str]) -> str:
    def rule(regex: str, *names: str) -> dict:
        return {"path_regex": regex, "age": ",".join(public[n] for n in names)}

    rules = [
        rule(r"^cluster-vars\.sops\.env$", "cluster", "recovery", "daniel-box"),
        rule(
            r"^hosts/daniel-server\.sops\.yaml$",
            "daniel-server",
            "daniel-box",
            "recovery",
        ),
        rule(r"^hosts/daniel-box\.sops\.yaml$", "daniel-box", "recovery"),
        rule(r"^(cluster-manifests/)?[^/]+\.ya?ml$", "recovery", "daniel-box"),
    ]
    return yaml.safe_dump({"creation_rules": rules})


def _real_sops() -> Path | None:
    """`sops` on PATH, passing over leakguard's shim, or None when it is not installed."""
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(directory) / "sops"
        if not (candidate.is_file() and os.access(candidate, os.X_OK)):
            continue
        if b"LEAKGUARD" not in candidate.read_bytes()[:4096]:
            return candidate
    return None


def _keypair(keygen: str, path: Path) -> str:
    """The public half of a key written to `path`."""
    call = partial(
        subprocess.run, capture_output=True, text=True, check=True, timeout=TIMEOUT
    )
    call([keygen, "-o", str(path)])
    return call([keygen, "-y", str(path)]).stdout.strip()


def make_secret_tree(base: Path) -> SecretTree:
    """A fixture repository under `base/repo` holding `VALUES`, its keys under `base/keys`."""
    sops, keygen = _real_sops(), shutil.which("age-keygen")
    assert sops and keygen, "the secret.py tests need sops and age-keygen"
    empty, bin_dir = base / "empty-config", base / "bin"
    for directory in (base / "keys", empty, bin_dir):
        directory.mkdir(parents=True)
    (bin_dir / "sops").symlink_to(sops)
    keys = {name: base / "keys" / f"{name}.txt" for name in KEYS}
    public = {name: _keypair(keygen, path) for name, path in keys.items()}
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("SOPS_AGE_KEY", "SOPS_AGE_KEY_CMD")
    }
    env |= {
        "SOPS_AGE_KEY_FILE": str(keys["daniel-box"]),
        "XDG_CONFIG_HOME": str(empty),
        "PATH": path_with(bin_dir),
    }
    # A call that passes its own `timeout`, as every production sops call does, overrides this.
    run = partial(subprocess.run, env=env, timeout=TIMEOUT)

    root = base / "repo"
    fixture = SecretTree(Tree(root), public, keys, sops, run)
    secrets_dir = fixture.tree.secrets_dir
    (secrets_dir / secret_store.VALUES_NAME).mkdir(parents=True)
    fixture.tree.sops_config.write_text(_sops_yaml(public))
    for name, value in VALUES.items():
        owners = {public[owner] for owner in OWNERS[name]}
        fixture.file(name).write_text(encrypt_value(name, value, False, owners, run))
    for host, names in HOST_KEYS.items():
        package = root / "hosts" / host / "package.yml"
        package.parent.mkdir(parents=True)
        package.write_text(yaml.safe_dump({"credentials": list(names)}))
    rows = {name: {"tier": "external", "last_rotated": "2000-01-01"} for name in VALUES}
    (secrets_dir / "secret_rotation.yml").write_text(yaml.safe_dump({"entries": rows}))
    return fixture
