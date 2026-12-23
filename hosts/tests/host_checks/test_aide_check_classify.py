"""Guards on how the weekly AIDE check judges a difference.

A completed check pushes DOWN on a difference no package explains and keeps the baseline, and
pushes UP and advances the baseline when every difference is a package's, a trigger's or
outside the paged trees. Each judgement is a clean/flagged pair over one report entry, run
against the fake dpkg database `_aide_check_run._fake_host` writes.

Run: uv run pytest hosts/tests/host_checks/test_aide_check_classify.py
"""

import pytest
from _aide_check_run import (
    ADDED,
    CHANGED_ACL,
    CHANGED_CAPS,
    CHANGED_CONTENT,
    CHANGED_MODE,
    CLEAN_REPORT,
    DIR_CHANGED_MODE,
    GAINED_CAPS_LETTER,
    LINK_ADDED,
    LINK_CHANGED,
    LINK_REMOVED,
    REMOVED,
    _report,
    _run_check,
)


# Differences a package, a package trigger or the paged trees' bounds account for.
EXPLAINED = {
    "a package file upgraded in place": f"{CHANGED_CONTENT}: /usr/bin/tool",
    "a /usr/lib file dpkg lists under /lib": (
        f"{CHANGED_CONTENT}: /usr/lib/x86_64-linux-gnu/libtool.so"
    ),
    "a conffile as the package shipped it": f"{CHANGED_CONTENT}: /etc/tool.conf",
    "a third-party package file as shipped": f"{CHANGED_CONTENT}: /usr/bin/vendor",
    "an alternatives link to a package file": f"{LINK_ADDED}: /etc/alternatives/tool",
    "a package symlink still pointing into its package": (
        f"{LINK_CHANGED}: /usr/bin/tool-link"
    ),
    "a diverted file as its package shipped it": (
        f"{ADDED}: /usr/share/doc/tool/README.distrib"
    ),
    "a unit a maintainer script masked": (
        f"{LINK_ADDED}: /usr/lib/systemd/system/tool-cleanup.service"
    ),
    "a mode change on an unpackaged /etc file": (
        f"{CHANGED_MODE}: /etc/homelab/deployed.env"
    ),
    "a file an upgrade dropped": f"{REMOVED}: /usr/bin/old-tool",
    "the package's copy of a conffile that ucf left beside it": (
        f"{REMOVED}: /etc/ssh/sshd_config.ucf-dist"
    ),
    "the enable link of a snap revision snapd removed": (
        f"{LINK_REMOVED}: /etc/systemd/system/snapd.mounts.target.wants/snap-snapd-27738.mount"
    ),
    "an ACL change on an unpackaged /etc file": (
        f"{CHANGED_ACL}: /etc/homelab/deployed.env"
    ),
    "an unpackaged /etc file Ansible wrote": f"{ADDED}: /etc/homelab/deployed.env",
    "a file in a home directory": f"{CHANGED_CONTENT}: /home/ubuntu/.zsh_history",
    "a script under /usr/local": f"{ADDED}: /usr/local/bin/helper.sh",
    "a role-installed script under /usr/local/bin": (
        f"{CHANGED_CONTENT}: /usr/local/bin/aide-check.sh"
    ),
    "a mode change on a script under /usr/local/bin": (
        f"{CHANGED_MODE}: /usr/local/bin/aide-check.sh"
    ),
    "a command removed from /usr/local/bin": f"{REMOVED}: /usr/local/bin/tool",
    "the enable link of a unit the k3s installer wrote": (
        f"{LINK_ADDED}: /etc/systemd/system/multi-user.target.wants/k3s.service"
    ),
    "the enable link of a packaged unit": (
        f"{LINK_ADDED}: /etc/systemd/system/multi-user.target.wants/tool.service"
    ),
    "a unit the k3s installer wrote": f"{CHANGED_CONTENT}: /etc/systemd/system/k3s.service",
    "a mount unit snapd wrote": f"{ADDED}: /etc/systemd/system/snap-snapd-27738.mount",
    "the usr-merge links as a merged host has them": f"{LINK_CHANGED}: /bin",
}
KERNEL_PACKAGE = "linux-image-7.0.0-42-generic"
REGENERATED = {
    "an initrd a kernel package built": (
        f"{ADDED}: /boot/initrd.img-7.0.0-42-generic",
        (KERNEL_PACKAGE,),
    ),
    "the initrd link a kernel package moved": (
        f"{LINK_CHANGED}: /boot/initrd.img",
        (KERNEL_PACKAGE,),
    ),
    "the kernel link a kernel package moved": (
        f"{LINK_CHANGED}: /boot/vmlinuz",
        (KERNEL_PACKAGE,),
    ),
    "a module index depmod wrote": (
        f"{CHANGED_CONTENT}: /usr/lib/modules/7.0.0-42-generic/modules.dep",
        ("kmod",),
    ),
    "grub.cfg after update-grub ran from GRUB's package": (
        f"{CHANGED_CONTENT}: /boot/grub/grub.cfg",
        ("grub-common",),
    ),
    "grub.cfg after a kernel package ran": (
        f"{CHANGED_CONTENT}: /boot/grub/grub.cfg",
        (KERNEL_PACKAGE,),
    ),
    "a compiled module of an upgraded package": (
        f"{CHANGED_CONTENT}: /usr/lib/python3/dist-packages/toolpkg/__pycache__/mod.cpython-312.pyc",
        ("tool",),
    ),
    "a compiled module after an interpreter upgrade": (
        f"{CHANGED_CONTENT}: /usr/lib/python3/dist-packages/toolpkg/__pycache__/mod.cpython-312.pyc",
        ("python3.12-minimal",),
    ),
    "a mode change on a compiled module that only root can write": (
        f"{CHANGED_MODE}: /usr/lib/python3/dist-packages/toolpkg/__pycache__/mod.cpython-312.pyc",
        ("tool",),
    ),
    "a trigger cache after any package run": (
        f"{CHANGED_CONTENT}: /usr/share/mime/mime.cache",
        ("tool",),
    ),
    "GRUB's boot variables, which every boot rewrites, in a week no package ran": (
        f"{CHANGED_CONTENT}: /boot/grub/grubenv",
        (),
    ),
}
NOT_EXPLAINED = (
    "regenerated by package triggers, but dpkg.log holds no package change since the "
    "baseline that explains it"
)
UNPACKAGED_STARTUP = "no package owns this login, privilege or startup file"
GONE = "a login, privilege or startup file no package owns is gone"
ACCESS = "ACL or file capabilities changed"
PYC = "/usr/lib/python3/dist-packages/toolpkg/__pycache__/mod.cpython-312.pyc"
SHADOWS = "named like a packaged command, so root runs it first"
# (entry, the `_run_check` setup before the run, the reason the journal and the tile give).
FLAGGED = {
    "a package binary that differs from the package": (
        f"{CHANGED_CONTENT}: /usr/bin/tool",
        {"rewrite": {"/usr/bin/tool": "trojan\n"}},
        "differs from its package copy",
    ),
    "a third-party package file edited": (
        f"{CHANGED_CONTENT}: /usr/bin/vendor",
        {"rewrite": {"/usr/bin/vendor": "trojan\n"}},
        "differs from its package copy",
    ),
    "a conffile edited outside the package": (
        f"{CHANGED_CONTENT}: /etc/tool.conf",
        {"rewrite": {"/etc/tool.conf": "PermitRootLogin yes\n"}},
        "differs from its package copy",
    ),
    "an unpackaged binary in /usr/sbin": (
        f"{ADDED}: /usr/sbin/implant",
        {},
        "no package owns it",
    ),
    "an unpackaged sudoers drop-in": (
        f"{ADDED}: /etc/sudoers.d/extra",
        {},
        "no package owns this login, privilege or startup file",
    ),
    "a changed authorized_keys": (
        f"{CHANGED_CONTENT}: /root/.ssh/authorized_keys",
        {},
        "no package owns this login, privilege or startup file",
    ),
    "a package file that is gone": (
        f"{REMOVED}: /usr/bin/tool",
        {},
        "removed, but a package still owns it",
    ),
    "a package binary whose mode changed": (
        f"{CHANGED_MODE}: /usr/bin/tool",
        {},
        "owner, group or permissions changed",
    ),
    "a package conffile whose mode changed": (
        f"{CHANGED_MODE}: /etc/tool.conf",
        {},
        "owner, group or permissions changed",
    ),
    "a mode change alone on a sudoers drop-in": (
        f"{CHANGED_MODE}: /etc/sudoers.d/extra",
        {},
        "owner, group or permissions changed",
    ),
    "a package binary that gained file capabilities": (
        f"{CHANGED_CAPS}: /usr/bin/tool",
        {},
        ACCESS,
    ),
    "a package binary whose file capabilities changed": (
        f"{GAINED_CAPS_LETTER}: /usr/bin/tool",
        {},
        ACCESS,
    ),
    "a package binary whose ACL changed": (
        f"{CHANGED_ACL}: /usr/bin/tool",
        {},
        ACCESS,
    ),
    "a mode change on /etc itself in a week its package upgraded": (
        f"{DIR_CHANGED_MODE}: /etc",
        {"packages_upgraded": ("tool", "homelab-host")},
        "owner, group or permissions changed",
    ),
    "an edited apt source list": (
        f"{CHANGED_CONTENT}: /etc/apt/sources.list",
        {"rewrite": {"/etc/apt/sources.list": "deb http://example.test ./\n"}},
        UNPACKAGED_STARTUP,
    ),
    "a removed PAM file no package owns": (
        f"{REMOVED}: /etc/pam.d/common-auth",
        {},
        GONE,
    ),
    "a removed enable link": (
        f"{LINK_REMOVED}: /etc/systemd/system/timers.target.wants/tool.timer",
        {},
        GONE,
    ),
    "a package symlink replaced by a file": (
        f"{CHANGED_CONTENT}: /usr/bin/tool-link",
        {"rewrite": {"/usr/bin/tool-link": "trojan\n"}},
        "a package owns it, but it is not the link the package installed",
    ),
    "a package symlink pointed outside any package": (
        f"{LINK_CHANGED}: /usr/bin/tool-link",
        {"relink": {"/usr/bin/tool-link": "/tmp/trojan"}},
        "a package owns it, but it is not the link the package installed",
    ),
    "a diverted file that matches neither package": (
        f"{CHANGED_CONTENT}: /usr/share/doc/tool/README.distrib",
        {"rewrite": {"/usr/share/doc/tool/README.distrib": "trojan\n"}},
        "differs from its package copy",
    ),
    "trigger output in a week no package ran": (
        f"{CHANGED_CONTENT}: /boot/initrd.img-7.0.0-42-generic",
        {"packages_ran": ()},
        NOT_EXPLAINED,
    ),
    "an initrd in a week only unrelated packages ran": (
        f"{CHANGED_CONTENT}: /boot/initrd.img-7.0.0-42-generic",
        {"packages_ran": ("tool",)},
        NOT_EXPLAINED,
    ),
    "an initrd whose kernel package ran before the window": (
        f"{CHANGED_CONTENT}: /boot/initrd.img-7.0.0-42-generic",
        {"packages_ran": (), "packages_ran_before": (KERNEL_PACKAGE,)},
        NOT_EXPLAINED,
    ),
    "grub.cfg in a week only unrelated packages ran": (
        f"{CHANGED_CONTENT}: /boot/grub/grub.cfg",
        {"packages_ran": ("tool",)},
        NOT_EXPLAINED,
    ),
    "a compiled module when only another package ran": (
        f"{CHANGED_CONTENT}: /usr/lib/python3/dist-packages/toolpkg/__pycache__/mod.cpython-312.pyc",
        {"packages_ran": ("other",)},
        NOT_EXPLAINED,
    ),
    "a compiled module when only a Python library package ran": (
        f"{CHANGED_CONTENT}: /usr/lib/python3/dist-packages/toolpkg/__pycache__/mod.cpython-312.pyc",
        {"packages_ran": ("python3-other",)},
        NOT_EXPLAINED,
    ),
    "a profile script link to a unit the k3s installer writes": (
        f"{LINK_ADDED}: /etc/profile.d/extra.sh",
        {"relink": {"/etc/profile.d/extra.sh": "/etc/systemd/system/k3s.service"}},
        UNPACKAGED_STARTUP,
    ),
    "a package symlink pointed at a unit the k3s installer writes": (
        f"{LINK_CHANGED}: /usr/bin/tool-link",
        {"relink": {"/usr/bin/tool-link": "/etc/systemd/system/k3s.service"}},
        "a package owns it, but it is not the link the package installed",
    ),
    "a boot link pointed outside /boot in a kernel week": (
        f"{LINK_CHANGED}: /boot/initrd.img",
        {
            "packages_ran": (KERNEL_PACKAGE,),
            "relink": {"/boot/initrd.img": "/elsewhere/initrd.img"},
        },
        "a boot link that does not point at a kernel file in /boot",
    ),
    "GRUB's boot variables file replaced by a link": (
        f"{CHANGED_CONTENT}: /boot/grub/grubenv",
        {"packages_ran": (), "relink": {"/boot/grub/grubenv": "/elsewhere/env"}},
        "expected a regular file, found a link",
    ),
    "a top-level link that points elsewhere": (
        f"{LINK_CHANGED}: /bin",
        {"relink": {"/bin": "/elsewhere/bin"}},
        "a top-level link that does not point at its usr counterpart",
    ),
    "a top-level link that points at another top-level link": (
        f"{LINK_CHANGED}: /sbin",
        {"relink": {"/sbin": "usr/bin"}},
        "a top-level link that does not point at its usr counterpart",
    ),
    "a top-level link replaced by a file": (
        f"{CHANGED_CONTENT}: /lib",
        {"rewrite": {"/lib": "not a link\n"}},
        "a top-level link that does not point at its usr counterpart",
    ),
    "a top-level link that is gone": (
        f"{REMOVED}: /bin",
        {},
        "a top-level link is gone",
    ),
    "an unpackaged systemd unit": (
        f"{ADDED}: /etc/systemd/system/extra.service",
        {},
        UNPACKAGED_STARTUP,
    ),
    "the enable link of an unpackaged unit": (
        f"{LINK_ADDED}: /etc/systemd/system/multi-user.target.wants/extra.service",
        {
            "rewrite": {"/etc/systemd/system/extra.service": "[Service]\n"},
            "relink": {
                "/etc/systemd/system/multi-user.target.wants/extra.service": (
                    "../extra.service"
                )
            },
        },
        UNPACKAGED_STARTUP,
    ),
    "a drop-in for a packaged unit": (
        f"{ADDED}: /etc/systemd/system/tool.service.d/override.conf",
        {},
        UNPACKAGED_STARTUP,
    ),
    "a drop-in for a unit the k3s installer writes": (
        f"{ADDED}: /etc/systemd/system/k3s.service.d/override.conf",
        {},
        UNPACKAGED_STARTUP,
    ),
    "an unpackaged apt source": (
        f"{ADDED}: /etc/apt/sources.list.d/extra.list",
        {},
        UNPACKAGED_STARTUP,
    ),
    "an unpackaged apt signing key": (
        f"{ADDED}: /etc/apt/trusted.gpg.d/extra.gpg",
        {},
        UNPACKAGED_STARTUP,
    ),
    "an unpackaged apt keyring": (
        f"{ADDED}: /etc/apt/keyrings/extra.asc",
        {},
        UNPACKAGED_STARTUP,
    ),
    "an entry in /usr/local/sbin": (
        f"{ADDED}: /usr/local/sbin/helper",
        {},
        UNPACKAGED_STARTUP,
    ),
    "a MOTD script": (
        f"{ADDED}: /etc/update-motd.d/99-extra",
        {},
        UNPACKAGED_STARTUP,
    ),
    "an rc.local": (f"{ADDED}: /etc/rc.local", {}, UNPACKAGED_STARTUP),
    "an init script": (
        f"{ADDED}: /etc/init.d/extra",
        {},
        UNPACKAGED_STARTUP,
    ),
    "a /usr/local/bin entry named like a packaged command": (
        f"{ADDED}: /usr/local/bin/tool",
        {},
        SHADOWS,
    ),
    "a /usr/local/bin link named like a packaged command": (
        f"{LINK_CHANGED}: /usr/local/bin/tool",
        {"relink": {"/usr/local/bin/tool": "/elsewhere/tool"}},
        SHADOWS,
    ),
    "a persist path a trigger pattern also matches": (
        f"{ADDED}: /etc/cron.d/__pycache__/job.pyc",
        {},
        "no package owns this login, privilege or startup file",
    ),
    "an apt hook no package installed": (
        f"{ADDED}: /etc/apt/apt.conf.d/99hook",
        {},
        "no package owns this login, privilege or startup file",
    ),
}


@pytest.mark.parametrize("entry", EXPLAINED.values(), ids=EXPLAINED.keys())
def test_a_difference_a_package_explains_is_clean(tmp_path, entry):
    code, pushed, _, _ = _run_check(tmp_path, _report(entry), rc=4)
    assert pushed[0] == "up", pushed
    assert code == 0
    assert (tmp_path / "aide-db" / "aide.db").read_text() == "this week\n", (
        "an UP run must advance the baseline, so next week's report covers one week"
    )


@pytest.mark.parametrize(
    ("entry", "packages"), REGENERATED.values(), ids=REGENERATED.keys()
)
def test_a_regenerated_file_a_package_run_explains_is_clean(tmp_path, entry, packages):
    code, pushed, _, _ = _run_check(
        tmp_path, _report(entry), rc=4, packages_ran=packages
    )
    assert pushed[0] == "up", pushed
    assert code == 0


@pytest.mark.parametrize(
    ("entry", "setup", "reason"), FLAGGED.values(), ids=FLAGGED.keys()
)
def test_a_difference_no_package_explains_is_flagged(tmp_path, entry, setup, reason):
    code, pushed, logged, _ = _run_check(tmp_path, _report(entry), rc=4, **setup)
    path = entry.split(": ", 1)[1]
    assert pushed[0] == "down", pushed
    assert f"{path} ({reason})" in pushed[1], pushed[1]
    assert "aide-check --accept" in pushed[1], pushed[1]
    assert f"unexplained: {path} ({reason})" in logged, logged
    assert code == 0
    assert (tmp_path / "aide-db" / "aide.db").read_text() == "last week\n", (
        "a DOWN must keep the baseline, so the change stays in every report until accepted"
    )


@pytest.mark.parametrize("mode", [0o646, 0o664])
def test_a_regenerated_file_others_can_write_is_flagged_whatever_packages_ran(
    tmp_path, mode
):
    _, pushed, _, _ = _run_check(
        tmp_path,
        _report(f"{CHANGED_MODE}: {PYC}"),
        rc=4,
        packages_upgraded=("tool",),
        chmod={PYC: mode},
    )
    assert pushed[0] == "down", pushed
    assert "a user other than root owns it or can write it" in pushed[1], pushed[1]


# Every file on the fake host is the test user's, so the stub names another owner for one.
OTHER_OWNER_STAT = """\
#!/bin/sh
case "$*" in *mod.cpython-312.pyc) echo '4242 644'; exit 0 ;; esac
exec /usr/bin/stat "$@"
"""


def test_a_regenerated_file_another_user_owns_is_flagged(tmp_path):
    _, pushed, _, _ = _run_check(
        tmp_path,
        _report(f"{CHANGED_MODE}: {PYC}"),
        rc=4,
        stubs={"stat": OTHER_OWNER_STAT},
    )
    assert pushed[0] == "down", pushed
    assert "a user other than root owns it or can write it" in pushed[1], pushed[1]


FAILING_JOIN_AWK = """\
#!/bin/sh
case "$*" in *'ARGV[1]'*) echo 'awk: fatal: out of memory' >&2; exit 2 ;; esac
exec /usr/bin/awk "$@"
"""


def test_a_classifier_that_fails_pushes_down(tmp_path):
    """A failed classifier has judged nothing, so it must not read as all explained."""
    entry = f"{CHANGED_CONTENT}: /usr/bin/tool"
    code, pushed, _, _ = _run_check(
        tmp_path,
        _report(entry),
        rc=4,
        stubs={"awk": FAILING_JOIN_AWK},
    )
    assert pushed[0] == "down", pushed
    assert "classifying its differences failed" in pushed[1], pushed[1]
    assert code == 0
    assert (tmp_path / "aide-db" / "aide.db").read_text() == "last week\n"


def test_accept_moves_the_reviewed_database_into_place(tmp_path):
    code, pushed, logged, ran = _run_check(
        tmp_path, CLEAN_REPORT, rc=0, args=("--accept",), pending=True
    )
    assert code == 0 and not ran and pushed == []
    assert (tmp_path / "aide-db" / "aide.db").read_text() == "reviewed\n"
    assert any(
        line.startswith("logger ")
        and "-t aide-check" in line
        and "baseline accepted by hand" in line
        for line in logged
    ), logged


def test_accept_refuses_while_a_scan_holds_the_lock(tmp_path):
    """A running scan is writing aide.db.new, so accepting it then would install half a file."""
    code, pushed, _, _ = _run_check(
        tmp_path, CLEAN_REPORT, rc=0, args=("--accept",), pending=True, lock_held=True
    )
    assert code == 1 and pushed == []
    assert (tmp_path / "aide-db" / "aide.db").read_text() == "last week\n"
    assert "holds" in (tmp_path / "stderr").read_text()


def test_a_missing_baseline_is_never_created(tmp_path):
    """A deleted aide.db must stay an error, not become a fresh, trusted baseline."""
    accept, scan = tmp_path / "accept", tmp_path / "scan"
    accept.mkdir()
    scan.mkdir()
    code, _, _, _ = _run_check(
        accept, CLEAN_REPORT, rc=0, args=("--accept",), baseline=False, pending=True
    )
    assert code == 1
    assert not (accept / "aide-db" / "aide.db").exists()
    _, pushed, _, _ = _run_check(scan, CLEAN_REPORT, rc=0, baseline=False)
    assert not (scan / "aide-db" / "aide.db").exists()
    assert "baseline not advanced" in pushed[1], pushed[1]
