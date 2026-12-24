"""A throwaway repository for the `secret.py` tests: four age keys made in `tmp_path`.

The fixture `.sops.yaml` has the real file's kinds of rule: the cluster file, daniel-server's
and daniel-box's host files, and the generic rule. Every key is generated per test by
`age-keygen`, never a real one, and every sops call runs with `SOPS_AGE_KEY_FILE` on the
fixture's daniel-box key and `XDG_CONFIG_HOME` on an empty directory, as
`_cluster_vars_fixture.py` does and for its reasons.
"""

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import yaml

from _cluster_vars_fixture import TIMEOUT, real_binary
from lib import secret_store
from lib.git_testing import commit, git, init_repo
from lib.proc_testing import path_with
from renderer.renderer_lib.environment import RenderError
from secrets_mgmt.cluster_vars_check import Expected, Tree
from secrets_mgmt.rotation_tools import RotationTools

# Who reads each: the render names the two cluster ones, and the host packages the rest.
VALUES = {
    "cluster_token": "fixture-cluster-4kq",
    "shared_token": "fixture-shared-9zp",
    "host_token": "fixture-host-2mv",
    "box_token": "fixture-box-7wd",
    "number_pin": 7364519,
}
CLUSTER_KEYS = ("cluster_token", "shared_token")
HOST_KEYS = {
    "daniel-server": ("host_token", "shared_token"),
    "daniel-box": ("box_token",),
}
KEYS = ("recovery", "daniel-box", "cluster", "daniel-server")


@dataclass
class SecretTree:
    """A fixture repository, its keys' public halves and the environment sops runs in.

    Attributes:
        tree: The fixture repository's paths.
        public: Each key's public half, by the names in `KEYS`.
        keys: Where each key's private file is, by the same names.
        sops: The real sops binary.
        referenced: The secrets the fixture's cluster render names in a placeholder.
        whole: The secrets a `render_sops_manifests` entry of it names.
    """

    tree: Tree
    public: dict[str, str]
    keys: dict[str, Path]
    sops: Path
    run: partial
    referenced: set[str]
    whole: set[str] = field(default_factory=set)

    def render(self) -> Expected:
        """The cluster render: it fails on a name it references that no secret holds."""
        names = set(secret_store.names(self.tree.secrets_dir))
        if missing := sorted((self.referenced | self.whole) - names):
            raise RenderError(f"'{missing[0]}' is undefined")
        return Expected(
            frozenset(self.referenced), frozenset(), (), whole=frozenset(self.whole)
        )

    def tools(self) -> RotationTools:
        return RotationTools(git=lambda *a: git(self.tree.root, *a).stdout)

    def decrypt(self, path: Path) -> str:
        return self.run(
            ["sops", "decrypt", str(path)], capture_output=True, text=True, check=True
        ).stdout

    def held(self, path: Path) -> set[str]:
        """The names a SOPS file holds, read without a key."""
        lines = path.read_text().splitlines()
        sep = "=" if path.name.endswith(".env") else ":"
        return {
            line.partition(sep)[0]
            for line in lines
            if sep in line and "ENC[" in line and not line.startswith(("sops", " "))
        }

    def snapshot(self) -> dict[str, bytes]:
        """Every file under `secrets/`, by relative path."""
        root = self.tree.secrets_dir
        return {
            p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    def commit(self, message: str) -> None:
        commit(self.tree.root, message)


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


def make_secret_tree(base: Path, values: dict = VALUES) -> SecretTree:
    """A committed fixture repository under `base/repo`, holding `values` in `secrets.yml`."""
    sops, keygen = real_binary("sops"), shutil.which("age-keygen")
    assert sops and keygen, "the secret.py tests need sops and age-keygen"
    empty, bin_dir = base / "empty-config", base / "bin"
    for directory in (base / "keys", empty, bin_dir):
        directory.mkdir(parents=True)
    (bin_dir / "sops").symlink_to(sops)
    keys, public = {}, {}
    for name in KEYS:
        keys[name] = base / "keys" / f"{name}.txt"
        subprocess.run(
            [keygen, "-o", str(keys[name])],
            capture_output=True,
            check=True,
            timeout=TIMEOUT,
        )
        public[name] = subprocess.run(
            [keygen, "-y", str(keys[name])],
            capture_output=True,
            text=True,
            check=True,
            timeout=TIMEOUT,
        ).stdout.strip()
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
    run = partial(subprocess.run, env=env, timeout=TIMEOUT)

    root = init_repo(base / "repo")
    tree = Tree(root)
    (tree.secrets_dir / "hosts").mkdir(parents=True)
    tree.sops_config.write_text(_sops_yaml(public))

    def encrypt(path: Path, plaintext: str) -> None:
        kind = "dotenv" if path.name.endswith(".env") else "yaml"
        path.write_text(
            run(
                [
                    "sops",
                    "--config",
                    str(tree.sops_config),
                    "encrypt",
                    "--filename-override",
                    str(path),
                    "--input-type",
                    kind,
                    "--output-type",
                    kind,
                    "/dev/stdin",
                ],
                input=plaintext,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        )

    encrypt(tree.secrets, yaml.safe_dump(values))
    encrypt(tree.cluster_file, "".join(f"{k}={values[k]}\n" for k in CLUSTER_KEYS))
    stored = secret_store.parse(tree.secrets.read_text())
    tree.source.write_text(
        "".join(f"{k} {secret_store.digest(stored[k])}\n" for k in CLUSTER_KEYS)
    )
    for host, names in HOST_KEYS.items():
        encrypt(
            tree.secrets_dir / "hosts" / f"{host}.sops.yaml",
            yaml.safe_dump({k: values[k] for k in names}),
        )
        package = root / "hosts" / host / "package.yml"
        package.parent.mkdir(parents=True)
        package.write_text(yaml.safe_dump({"credentials": list(names)}))
    rows = {name: {"tier": "external", "last_rotated": "2000-01-01"} for name in values}
    (tree.secrets_dir / "secret_rotation.yml").write_text(
        yaml.safe_dump({"entries": rows})
    )
    commit(root, "the fixture")
    return SecretTree(tree, public, keys, sops, run, set(CLUSTER_KEYS))
