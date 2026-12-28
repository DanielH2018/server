"""Each host package's tmpfiles.d lines hold on a fresh host, where bootstrap step 5 runs them.

Step 5 of `hosts/bootstrap-host.sh` runs `systemd-sysusers`, then `systemd-tmpfiles --create`,
straight after the install; `test_bootstrap_host.py` holds that order. These tests hold what the
packages declare. A line naming a user no package declares fails at step 5, and a missing parent
under the operator's home is created root-owned, which tmpfiles then refuses as an unsafe path
transition.

Run: uv run pytest hosts/lib/tests/package_builder/test_host_package_tmpfiles_users.py
"""

import json
import re
from pathlib import PurePosixPath

import pytest

from _k8s_render import pod_spec, rendered_docs
from lib.estate import REPO_INVENTORY
from lib.render_context import render_context
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.host_manifest import MANIFEST

HOSTS = ("daniel-box", "daniel-server", "daniel-pi0")
SYS_USER = "ubuntu"
# The Ubuntu image's users and groups; the installer creates the operator's.
BASE = {"root", "adm", SYS_USER}
HOME = PurePosixPath("/home") / SYS_USER
SYSUSERS = "/usr/lib/sysusers.d/homelab.conf"
HOMELAB_UIDS = range(900, 950)
TMPFILES_DIRS = ("/usr/lib/tmpfiles.d/", "/etc/tmpfiles.d/")
# Groups whose members manage the host's guests, containers or disks.
HOST_MANAGEMENT_GROUPS = {"libvirt", "kvm", "docker", "disk", "lxd"}
# A command that adds a user to a group, or a sysusers.d `m` line.
MEMBERSHIP = re.compile(r"\b(?:usermod|gpasswd|adduser|groupmems)\b|^m\s")

Files = dict[str, tuple[bytes, int]]


def tmpfiles_lines(files: Files) -> list[list[str]]:
    return [
        line.split()
        for dst, (body, _mode) in files.items()
        if dst.startswith(TMPFILES_DIRS)
        for line in body.decode().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def undeclared_users(files: Files) -> set[str]:
    """The users and groups tmpfiles lines name that neither the image nor sysusers.d creates."""
    sysusers = files.get(SYSUSERS, (b"", 0))[0].decode()
    declared = {
        line.split()[1]
        for line in sysusers.splitlines()
        if line.startswith(("u ", "g "))
    }
    named = {
        owner.lstrip(":")
        for fields in tmpfiles_lines(files)
        for owner in fields[3:5]
        if owner != "-" and not owner.lstrip(":").isdigit()
    }
    return named - BASE - declared


@pytest.fixture(scope="module")
def packages() -> dict[str, Files]:
    return {host: host_mode.render_host(host).files for host in HOSTS}


def test_every_user_a_tmpfiles_line_names_is_declared_in_sysusers_d(packages):
    assert {host: undeclared_users(files) for host, files in packages.items()} == {
        host: set() for host in HOSTS
    }


def test_a_tmpfiles_line_naming_an_undeclared_user_is_reported(packages):
    planted = b"d /var/lib/planted 0700 planted root -\n"
    files = {
        **packages["daniel-box"],
        "/usr/lib/tmpfiles.d/planted.conf": (planted, 0o644),
    }

    assert undeclared_users(files) == {"planted"}


def media_subpaths() -> set[str]:
    """Every `media-data` subPath a pod mounts, with each folder above it."""
    found = set()
    for _role, _tpl, doc in rendered_docs():
        spec = pod_spec(doc)
        volumes = {
            volume["name"]
            for volume in spec.get("volumes") or []
            if volume.get("persistentVolumeClaim", {}).get("claimName") == "media-data"
        }
        for container in [
            *(spec.get("initContainers") or []),
            *(spec.get("containers") or []),
        ]:
            for mount in container.get("volumeMounts") or []:
                if mount["name"] in volumes and "subPath" in mount:
                    path = PurePosixPath(mount["subPath"])
                    found |= {str(p) for p in (path, *path.parents) if str(p) != "."}
    return found


def folders_the_kubelet_would_create(files: Files) -> set[str]:
    """The mounted `media-data` folders no tmpfiles line creates for a user other than root."""
    root = render_context(None, "daniel-box", inventory=REPO_INVENTORY)[
        "media_volume_host_path"
    ]
    made = {
        fields[1]
        for fields in tmpfiles_lines(files)
        if fields[0] == "d" and fields[3] not in {"-", "root"}
    }
    return {folder for folder in media_subpaths() if f"{root}/{folder}" not in made}


def test_a_tmpfiles_line_creates_every_media_folder_a_pod_mounts(packages):
    """The kubelet creates a missing subPath as root, and the media apps run as another user."""
    assert {"artwork/jellyfin-people", "media/music"} <= media_subpaths()
    assert folders_the_kubelet_would_create(packages["daniel-box"]) == set()


def test_a_media_folder_with_no_tmpfiles_line_is_reported(packages):
    conf = "/usr/lib/tmpfiles.d/homelab-media-volume.conf"
    body, mode = packages["daniel-box"][conf]
    kept = b"".join(
        line for line in body.splitlines(keepends=True) if b"media/music" not in line
    )
    files = {**packages["daniel-box"], conf: (kept, mode)}

    assert folders_the_kubelet_would_create(files) == {"media/music"}


def test_every_tmpfiles_d_file_a_package_ships_is_applied_by_reconcile_on_install(
    packages,
):
    unapplied = {}
    for host, files in packages.items():
        activations = json.loads(files[MANIFEST][0]).get("activations", {})
        shipped = {dst for dst in files if dst.startswith(TMPFILES_DIRS)}
        unapplied[host] = {d for d in shipped if activations.get(d) != "tmpfiles"}

    assert "/usr/lib/tmpfiles.d/homelab-media-volume.conf" in packages["daniel-box"]
    assert unapplied == {host: set() for host in HOSTS}


def declared_uids(files: Files) -> dict[str, int]:
    sysusers = files.get(SYSUSERS, (b"", 0))[0].decode()
    return {
        fields[1]: int(fields[2].split(":")[0])
        for fields in (line.split() for line in sysusers.splitlines())
        if fields[0] == "u"
    }


def test_every_declared_uid_sits_below_the_range_ubuntu_allocates_from_999_down(
    packages,
):
    # The base install and step 4's LXD snap take uids from 999 down before step 5 runs.
    declared = {host: declared_uids(files) for host, files in packages.items()}

    assert {"claude", "renovate-agent", "homelab-builder"} <= set(
        declared["daniel-box"]
    )
    assert {"node_exporter"} <= set(declared["daniel-pi0"])
    assert {
        (host, name, uid)
        for host, users in declared.items()
        for name, uid in users.items()
        if uid not in HOMELAB_UIDS
    } == set()


def gids_off_their_uid(files: Files) -> set[str]:
    """The `u` lines of sysusers.d whose gid differs from the uid, each as `name uid:gid`."""
    sysusers = files.get(SYSUSERS, (b"", 0))[0].decode()
    return {
        f"{fields[1]} {fields[2]}"
        for fields in (line.split() for line in sysusers.splitlines())
        if fields[0] == "u" and len(set(fields[2].split(":"))) != 1
    }


def test_every_declared_gid_is_its_users_uid(packages):
    # A gid outside the band is one a Depends' own group can take before step 5 runs.
    assert {host: gids_off_their_uid(files) for host, files in packages.items()} == {
        host: set() for host in HOSTS
    }


def test_a_declared_gid_that_differs_from_the_uid_is_reported(packages):
    planted = b'g planted 985\nu planted 910:985 "Planted" /nonexistent /bin/false\n'
    files = {**packages["daniel-pi0"], SYSUSERS: (planted, 0o644)}

    assert gids_off_their_uid(files) == {"planted 910:985"}


def test_every_parent_under_the_operators_home_is_declared_and_owned_by_the_operator(
    packages,
):
    nested, undeclared = set(), set()
    for host, files in packages.items():
        owners = {
            PurePosixPath(fields[1]): fields[3].lstrip(":")
            for fields in tmpfiles_lines(files)
            if len(fields) > 3
        }
        for path in owners:
            for parent in path.parents:
                if HOME in parent.parents:
                    nested.add((host, str(parent)))
                    if owners.get(parent) != SYS_USER:
                        undeclared.add((host, str(parent)))

    assert ("daniel-box", str(HOME / ".claude")) in nested
    assert undeclared == set()


def test_a_fresh_daniel_box_gets_the_folders_the_media_apps_start_on(packages):
    # jellyfin-verify requires `tv` and `movies`; they are Sonarr's and Radarr's root folders.
    created = {f[1] for f in tmpfiles_lines(packages["daniel-box"]) if f[0] == "d"}

    assert {"/srv/media/media/tv", "/srv/media/media/movies"} <= created


def operator_groups(files: Files) -> set[str]:
    """The management groups a package adds the operator to, and any group a variable names."""
    words = {
        word
        for body, _mode in files.values()
        for line in body.decode(errors="replace").splitlines()
        if MEMBERSHIP.search(line)
        and SYS_USER in (named := re.split(r"[\s,\"']+", line))
        for word in named
    }
    return {w for w in words if w in HOST_MANAGEMENT_GROUPS or w.startswith("$")}


def test_no_package_joins_the_operator_to_a_host_management_group(packages):
    socket = packages["daniel-box"]["/usr/lib/systemd/system/worktree-holders.socket"]
    assert b"usermod -aG worktree-holders ubuntu" in socket[0]
    every = {**packages, "daniel-pi5": host_mode.render_host("daniel-pi5").files}
    assert {
        host: groups for host in every if (groups := operator_groups(every[host]))
    } == {}


@pytest.mark.parametrize(
    ("line", "group"),
    [
        ('usermod -aG "$group" ubuntu', "$group"),
        ("gpasswd -a ubuntu docker", "docker"),
        ("m ubuntu libvirt", "libvirt"),
    ],
)
def test_a_line_that_joins_the_operator_to_one_is_reported(line, group):
    assert operator_groups({"/usr/lib/planted": (line.encode(), 0o755)}) == {group}


def test_the_libvirt_socket_belongs_to_root(packages):
    dropin = packages["daniel-server"][
        "/usr/lib/systemd/system/libvirtd.socket.d/50-homelab.conf"
    ]
    assert "SocketGroup=root" in dropin[0].decode().splitlines()
