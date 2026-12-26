"""Every page under docs/ is linked from the mkdocs.yml nav or excluded on purpose."""

from urllib.parse import urlparse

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
    """mkdocs serves an unlinked page and logs it at INFO, so `--strict` does not fail.

    This walks the checkout, so the gitignored `superpowers/` pages are absent in CI; the next
    test holds their `exclude_docs` entry.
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
