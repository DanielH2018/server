"""No host shell script ranges a label map in kubectl jsonpath.

Reading ownership with `-o jsonpath='{range .metadata.labels}{@}{" "}{end}'` does not iterate
key/value pairs: it emits the whole label object as one JSON blob, so a prefix match over it never
fires. A reaper that read its ownership map that way took a hand-triggered backup as proof that the
volume's tier was producing backups, and its floor against deleting the last recovery point stood
down. `scripts/backup/longhorn_reap_lib/logic.py` reads `kubectl -o json` instead.

Run: uv run pytest tests/longhorn/test_longhorn_reap_guard.py
"""

import re

from _shell_render import rendered_shell_texts


# Ranging `.items[*]` is a list and fine; ranging into a map-valued field is the defect.
MAP_RANGE = re.compile(r"\{range\s+\.(metadata|status)\.(labels|annotations)\}")


GUARDED_TEMPLATES = frozenset({"longhorn-backup-health.sh.j2"})


def _k3s_shell_scripts() -> dict[str, str]:
    """Every k3s-host-checks shell script as the host runs it, by template name.

    Rendered rather than read: a jsonpath expression assembled from a role default would reach
    bash whole and read as `{{ ... }}` in the source, which is a guard over nothing.
    """
    found = {
        name: text
        for plane, role, name, text in rendered_shell_texts()
        if (plane, role) == ("components", "k3s-host-checks")
    }
    missing = GUARDED_TEMPLATES - set(found)
    assert not missing, f"the k3s-host-checks render no longer holds: {sorted(missing)}"
    return found


def _code(text: str) -> str:
    """A script minus its comments.

    The reaper documents the broken idiom verbatim so the next reader knows why it is not used;
    scanning comments too would make that explanation fail the guard that exists because of it.
    """
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def test_no_shell_template_ranges_a_label_map_in_jsonpath():
    """The working form is a label selector, or `-o json` read through jq or json.loads."""
    assert MAP_RANGE.search("-o jsonpath='{range .metadata.labels}{@}{end}'")
    offenders = [
        name
        for name, text in _k3s_shell_scripts().items()
        if MAP_RANGE.search(_code(text))
    ]
    assert not offenders, (
        "kubectl jsonpath cannot iterate a label map — it emits the whole object as one "
        f"token, so a prefix match over it silently matches nothing: {offenders}"
    )
