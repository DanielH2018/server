"""mkdocs.yml navigation must point only at documents that exist.

A nav entry naming a missing file makes `mkdocs build --strict` fail, but that
failure arrives late and reads as a build error rather than a broken link. This
asserts the same property directly against the tree.
"""

import re
from urllib.parse import urlparse

import pytest
import yaml

from lib.repo_paths import REPO

MKDOCS = REPO / "mkdocs.yml"


def _nav_paths(nav: object) -> list[str]:
    """Every document path in a mkdocs `nav:` tree, at any nesting depth."""
    found: list[str] = []
    if isinstance(nav, str):
        found.append(nav)
    elif isinstance(nav, list):
        for entry in nav:
            found.extend(_nav_paths(entry))
    elif isinstance(nav, dict):
        for value in nav.values():
            found.extend(_nav_paths(value))
    return found


def _load_config() -> dict:
    # MkDocs uses `!!python/name:` tags for extensions, which safe_load rejects; unknown tags are
    # read as plain scalars.
    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_multi_constructor(
        "tag:yaml.org,2002:python/name:", lambda loader, suffix, node: suffix
    )
    _Loader.add_multi_constructor("!", lambda loader, suffix, node: suffix)
    return yaml.load(MKDOCS.read_text(), Loader=_Loader)


def _is_external(value: str) -> bool:
    """A nav entry that is a link off the site rather than a document in the tree.

    MkDocs passes an absolute URL through as a nav heading that is only a link. The
    artifacts browser is one, and its host is a sentinel resolved in the browser --
    see mkdocs.yml and docs/assets/fqdn-links.js.
    """
    return value.startswith(("http://", "https://"))


def test_every_nav_entry_resolves_to_a_file():
    config = _load_config()
    docs_dir = REPO / config.get("docs_dir", "docs")
    missing = [
        p
        for p in _nav_paths(config["nav"])
        if not _is_external(p) and not (docs_dir / p).is_file()
    ]
    assert not missing, f"nav entries with no file: {missing}"


def test_nav_covers_every_toplevel_doc():
    """Every docs/*.md is reachable from the nav.

    A document absent from the nav is still built and still served, but nothing
    links to it — which is indistinguishable from it not existing.
    """
    config = _load_config()
    docs_dir = REPO / config.get("docs_dir", "docs")
    listed = set(_nav_paths(config["nav"]))
    on_disk = {p.name for p in docs_dir.glob("*.md")}
    assert not (on_disk - listed), (
        f"docs/*.md missing from nav: {sorted(on_disk - listed)}"
    )


def _patterns(config, key):
    raw = config.get(key) or ""
    return [line.strip() for line in raw.splitlines() if line.strip()]


def _exclude_patterns(config):
    """Both ways a page can be accounted for without a nav entry.

    `exclude_docs` means "do not build it"; `not_in_nav` means "build and serve it, but do
    not link it". They are different decisions and mkdocs treats them differently — what
    matters to this test is only that SOMEONE made one of them.
    """
    return _patterns(config, "exclude_docs") + _patterns(config, "not_in_nav")


def _excluded(rel: str, patterns) -> bool:
    return any(
        rel == pat or rel.startswith(pat) if pat.endswith("/") else rel == pat
        for pat in patterns
    )


def test_every_doc_is_either_in_the_nav_or_explicitly_excluded():
    """The whole tree, not just the top level.

    `test_nav_covers_every_toplevel_doc` globs `*.md` — one directory deep — which is the
    scope of the change it shipped with. Everything in a SUBDIRECTORY is outside it, and
    mkdocs builds and serves those pages regardless of the nav, logging an unlinked page at
    INFO so `--strict` does not fail either.

    A page must therefore be one of two things on purpose: linked, or named in
    `exclude_docs`. Silence is not an option.

    Note what this can and cannot bind. It walks the CHECKOUT, so the 11 gitignored
    `superpowers/` pages are absent in CI and this passes over them vacuously -- their
    protection is the `exclude_docs` entry itself, which applies wherever the site is built
    from, including the host working tree the cron uses. This test keeps that entry honest
    for everything tracked.
    """
    config = _load_config()
    docs_dir = REPO / config.get("docs_dir", "docs")
    listed = set(_nav_paths(config["nav"]))
    patterns = _exclude_patterns(config)

    unreachable = sorted(
        rel
        for p in docs_dir.rglob("*.md")
        if (rel := p.relative_to(docs_dir).as_posix()) not in listed
        and not _excluded(rel, patterns)
    )
    assert not unreachable, (
        "these pages are built and served but neither linked from the nav nor named in "
        "exclude_docs, so nothing points at them and nothing decided they should exist: "
        f"{unreachable}"
    )


def test_the_untracked_plans_directory_is_excluded():
    """Untracked is not unpublished.

    The docs cron builds from the host's working tree, so the gitignored `docs/superpowers/` plans
    were served from an internet-facing site. Pinned by name because the directory does not exist in
    a fresh checkout, which is exactly why the test above cannot see it.
    """
    assert "superpowers/" in _patterns(_load_config(), "exclude_docs"), (
        "docs/superpowers/ is gitignored but still built from the host's working tree"
    )


def test_an_external_nav_entry_uses_the_sentinel_host():
    """A real domain typed into the nav would work on one tier and break on the other.

    A static nav cannot know which name the reader is on, the LAN one or the public one.
    Every off-site entry carries `<service>.local.invalid` and is resolved in the browser.
    """
    external = [p for p in _nav_paths(_load_config()["nav"]) if _is_external(p)]
    baked = [
        u
        for u in external
        if (urlparse(u).hostname or "").split(".")[-2:] != ["local", "invalid"]
    ]
    assert not baked, f"external nav entries with a baked-in domain: {baked}"


# Lowercase inside a title. The first word of a title is capitalised whatever it is.
SMALL_WORDS = frozenset(
    "a an and as at but by for from in into of on or over per the to with".split()
)
# Names their owner spells with a lowercase first letter. Add a name here only when the product or
# the host spells it that way.
LOWERCASE_NAMES = frozenset(
    "code-server daniel-box daniel-pi daniel-pi5 daniel-server k3s n8n qBittorrent zot".split()
)
# "Pi-hole" is one name, so its second half is not a word of the title.
HYPHENATED_NAMES = frozenset({"Pi-hole"})


def _nav_titles(nav: object) -> list[tuple[str, str | None]]:
    """Every title in a `nav:` tree with the page it opens, or None for a section."""
    found: list[tuple[str, str | None]] = []
    if isinstance(nav, list):
        for entry in nav:
            found.extend(_nav_titles(entry))
    elif isinstance(nav, dict):
        for title, value in nav.items():
            found.append((title, value if isinstance(value, str) else None))
            found.extend(_nav_titles(value))
    return found


def title_problems(title: str) -> list[str]:
    """What keeps `title` from being a plain title-case heading a reader would search for."""
    problems = []
    if re.search(r"\bADR\b", title):
        problems.append("names a decision number; say what was decided")
    if re.search(r"[`_]|\.(?:md|py|sh|ya?ml)\b", title):
        problems.append("holds code or a file name")
    if re.search(r"\d{4}-\d{2}-\d{2}", title):
        problems.append("holds a date")
    if "—" in title:
        problems.append("carries a subtitle; put it in the page's first sentence")
    for index, word in enumerate(title.split()):
        word = word.strip(",:()")
        if word in LOWERCASE_NAMES or word in HYPHENATED_NAMES:
            continue
        if word.lower() in SMALL_WORDS and index:
            if word != word.lower():
                problems.append(f"{word!r} is lowercase inside a title")
        elif any(part[:1].islower() for part in word.split("-")):
            problems.append(f"{word!r} is not capitalised")
    return problems


def test_every_sidebar_title_is_plain_title_case():
    titles = [title for title, _ in _nav_titles(_load_config()["nav"])]
    assert {"Hosts", "Break Glass", "Flux Deploys the Cluster"} <= set(titles)
    broken = {t: problems for t in titles if (problems := title_problems(t))}
    assert not broken, f"sidebar titles in mkdocs.yml out of style: {broken}"


@pytest.mark.parametrize(
    "title",
    [
        "Upgrading k3s",
        "k3s Runs the Cluster",
        "Pi-hole DNS",
        "Claiming Issues and Fan-Out",
    ],
)
def test_a_plain_title_is_clean(title):
    assert title_problems(title) == []


@pytest.mark.parametrize(
    "title",
    [
        "ADR-0009 NetworkPolicy Default-Deny",
        "Longhorn Backup Tiers (ADR-0007)",
        "fact_status.py",
        "Opus 5.6 Article (2026-12-21)",
        "Host baseline record",
        "Claude as Its Own User — on daniel-box",
        "Setting Up A New Host",
        "Claiming Issues and Fan-out",
    ],
)
def test_a_title_out_of_style_is_flagged(title):
    assert title_problems(title)


def test_every_page_heading_is_its_sidebar_title():
    """The home page is exempt: its sidebar entry says Home and its heading names the site."""
    config = _load_config()
    docs_dir = REPO / config.get("docs_dir", "docs")
    differ = {}
    for title, page in _nav_titles(config["nav"]):
        if page is None or _is_external(page) or page == "index.md":
            continue
        heading = re.search(r"^# (.+)$", (docs_dir / page).read_text(), re.MULTILINE)
        if heading is None or heading.group(1) != title:
            differ[page] = (title, heading and heading.group(1))
    assert not differ, f"page: (sidebar title, page heading) that differ: {differ}"
