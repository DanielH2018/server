"""Properties of the release profile's ignored terms (`lidarr_release_ignored_terms`).

`ignored_by` decides a title as Lidarr's `TermMatcherService` does: a `/pattern/flags` term is
a regex, and any other term is a case-insensitive substring. Titles are built from words around
a marker, so the marker's neighbours vary while the marker stays a word of its own.

Run: uv run pytest k8s/roles/lidarr/tests/test_release_terms_properties.py
"""

import re

from hypothesis import example, given
from hypothesis import strategies as st

from lib import yaml_fast
import seed_lidarr_quality_profiles as seed
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES

_DEFAULTS: dict = as_object(
    yaml_fast.safe_load((K8S_ROLES / "lidarr/defaults/main.yml").read_text()),
    "lidarr defaults/main.yml",
)
TERMS = _DEFAULTS["lidarr_release_ignored_terms"]
PERL_REGEX = re.compile(r"/(?P<pattern>.*)/(?P<modifiers>[a-z]*)")
FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "x": re.VERBOSE}


def ignored_by(term: str, title: str) -> bool:
    match = PERL_REGEX.search(term)
    if match is None:
        return term.lower() in title.lower()
    flags = 0
    for modifier in match["modifiers"]:
        flags |= FLAGS[modifier]
    return re.search(match["pattern"], title, flags) is not None


def ignored(title: str) -> bool:
    return any(ignored_by(term, title) for term in TERMS)


WORDS = st.sampled_from(
    [
        "Fleetwood",
        "Mac",
        "Rumours",
        "Atmosphere",
        "Atmospheric",
        "Atmospherics",
        "Peace",
        "Dolby",
        "Mix",
        "(1977)",
        "[WEB]",
        "[FLAC]",
        "MP3-320",
        "AAC",
        "48kHz",
        "24bit",
        "Revolver",
        "Instrumentalist",
    ]
)
SEPARATORS = st.sampled_from([" ", " - ", " [", "] [", " (", ") ", ".", "_"])
MARKERS = st.sampled_from(
    [
        "Atmos",
        "ATMOS",
        "atmos",
        "E AC3",
        "EAC3",
        "E-AC3",
        "E.AC3",
        "E_AC3",
        "E-AC-3",
        "eac3",
        "Instrumentals",
        "INSTRUMENTAL",
        "instrumental",
    ]
)


def _join(words: list[str], seps: list[str]) -> str:
    return "".join(w + s for w, s in zip(words, seps, strict=True))


@st.composite
def plain_titles(draw) -> str:
    words = draw(st.lists(WORDS, min_size=1, max_size=8))
    seps = draw(st.lists(SEPARATORS, min_size=len(words), max_size=len(words)))
    return _join(words, seps)


@st.composite
def surround_titles(draw) -> str:
    before = draw(plain_titles())
    after = draw(plain_titles())
    sep = draw(SEPARATORS)
    return f"{before}{sep}{draw(MARKERS)}{sep}{after}"


@given(surround_titles())
@example("Fleetwood Mac Rumours (Atmos Mix) (1977) [WEB] [E AC3 Atmos 48kHz]")
@example("The Beatles - Beatles For Sale (Instrumentals) (1964) [FLAC 16-44]")
def test_a_title_carrying_atmos_e_ac3_or_instrumental_as_a_word_is_ignored(
    title: str,
) -> None:
    assert ignored(title)


@given(plain_titles())
@example("Atmosphere - Fishing Blues (2016) [WEB] [MP3-320]")
def test_a_title_without_those_words_is_not_ignored(title: str) -> None:
    assert not ignored(title)


@given(st.one_of(surround_titles(), st.text()))
@example("homelab-seed")
def test_the_owner_term_ignores_no_title(title: str) -> None:
    assert not ignored_by(seed.OWNER_TERM, title)
