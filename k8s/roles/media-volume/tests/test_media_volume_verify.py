"""media-volume's verify Job: its script fails a split volume.

The script tests run the Job's entry point against a temporary volume. The render tests read
the Job as Flux receives it. ADR-0020 records the decision.

Run: uv run pytest k8s/roles/media-volume/tests/test_media_volume_verify.py
"""

import functools
import os
import shutil

import flux_job_verify
import media_volume_verify
from _role_copy import manifest_docs, only_job, render_role
from lib.estate import shared_vars
from lib.tag_kinds import VERIFY

TAG = "media-volume"


def _env(data) -> dict[str, str]:
    return {"VERIFY_DATA": str(data), "HOSTNAME": "media-volume-verify-abc"}


def _main(env: dict[str, str], link=os.link) -> int:
    """Run the Job's entry point as its `__main__` block does, with `link` as the link call."""
    run = functools.partial(media_volume_verify.run, link=link)
    return flux_job_verify.main(
        "media-volume-verify", media_volume_verify.__doc__, run, [], env
    )


def _volume(tmp_path):
    data = tmp_path / "data"
    (data / "media" / "tv").mkdir(parents=True)
    (data / "torrents").mkdir()
    return data


def test_one_filesystem_passes_and_leaves_the_volume_as_found(tmp_path, capsys):
    data = _volume(tmp_path)
    os.utime(data / "media", ns=(1_000_000_000, 1_000_000_000))
    assert _main(_env(data)) == 0
    assert "are one filesystem" in capsys.readouterr().out
    assert sorted(p.name for p in (data / "media").iterdir()) == ["tv"]
    assert list((data / "torrents").iterdir()) == []
    assert os.stat(data / "media").st_mtime_ns == 1_000_000_000


def test_two_filesystems_fail_the_job(tmp_path, capsys):
    def cross_device(src, dst):
        raise OSError(media_volume_verify.EXDEV, "Invalid cross-device link")

    data = _volume(tmp_path)
    assert _main(_env(data), cross_device) == 1
    assert "are two filesystems" in capsys.readouterr().err
    assert list((data / "torrents").iterdir()) == []


def _copy(src, dst):
    shutil.copyfile(src, dst)


def test_a_wrong_link_count_fails_the_job(tmp_path, capsys):
    # fact: k8s/roles/media-volume/CLAUDE.md#Notable
    """A copy instead of a link leaves each file with one link."""
    assert _main(_env(_volume(tmp_path)), _copy) == 1
    assert "link count is 1, expected 2" in capsys.readouterr().err


def _job(overrides: dict | None = None) -> dict:
    return only_job(manifest_docs(render_role(TAG, overrides).kinds[VERIFY]))


def test_the_flipped_job_mounts_the_claim_as_the_media_stack():
    pod = _job()["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert pod["securityContext"]["runAsUser"] == 1000
    assert pod["securityContext"]["runAsGroup"] == 1000
    assert "fsGroup" not in pod["securityContext"]
    media = next(v for v in pod["volumes"] if v["name"] == "media")
    assert media["persistentVolumeClaim"]["claimName"] == "media-data"
    mount = next(m for m in container["volumeMounts"] if m["name"] == "media")
    assert (mount["mountPath"], mount.get("subPath")) == ("/data", None)
    assert pod["automountServiceAccountToken"] is False
    assert container["image"] == shared_vars()["k8s_python_image"]


def test_a_pv_change_renames_the_job():
    """A moved host path changes the PV, so Flux runs the renamed Job again."""
    names = {
        _job({"media_volume_host_path": path})["metadata"]["name"]
        for path in ("/srv/media", "/srv/media2")
    }
    assert len(names) == 2
