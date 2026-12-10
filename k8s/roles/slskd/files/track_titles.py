"""How track-fetch reads a song title: folded for comparison, and found in a file's name.

`title_key` folds a title so the same song compares equal across case, punctuation, Latin
accents and featured-artist notes, while a note naming another version keeps it apart.
`filename_titles` lists the titles a Soulseek file's name could carry.

Shipped beside `track_fetch.py` in the `slskd-track-fetch` ConfigMap, which mounts both at /app.

Tests: uv run pytest k8s/roles/slskd/tests/test_track_fetch_properties.py
"""

import re
import unicodedata


def normalise(text: str) -> str:
    """`text` folded to lowercase letters and digits, Latin accents dropped.

    "Café" folds to "cafe". Kana voicing marks are not Latin accents, so "バ" stays apart
    from "ハ".
    """
    s = re.sub("[\u0300-\u036f]", "", unicodedata.normalize("NFD", text or ""))
    return "".join(c for c in unicodedata.normalize("NFC", s).casefold() if c.isalnum())


BRACKETED = re.compile(r"[(\[（【][^)\]）】]*[)\]）】]")
# Words that make a bracketed note name another recording of the song.
VERSION_WORDS = re.compile(
    r"mix|version|\bver\b|\blive\b|acoustic|instrumental|\binst\b|karaoke|cappella"
    r"|\bedit\b|extended|\bdemo\b|re[-‐]?record|\bcover\b|off vocal|orchestra|english"
    r"|ヴァージョン|バージョン|ライブ|ライヴ|カラオケ|ミックス|インスト",
    re.IGNORECASE,
)
# Notes that keep VERSION_WORDS yet name the recording the album itself carries.
SAME_RECORDING = re.compile(
    r"album version|original version|remaster(ed)? version", re.IGNORECASE
)
OTHER_RECORDING_FOLDER = re.compile(
    r"\blive\b|concert|\bcovers?\b|ライブ|ライヴ|コンサート|カバー", re.IGNORECASE
)
FILENAME_SEPARATOR = re.compile(r"\s+[-–—]\s+|_")
BARE_FILENAME_SEPARATOR = re.compile(r"_-_|-|_")
TRACK_NUMBER = re.compile(r"^[\s.]*\d{1,3}(?:[-.]\d{1,3})?(?:\s*[.):]\s*|\s+|$)")


def title_key(text: str) -> str:
    """`text` as `normalise` folds it, keeping only the bracketed notes that name a version.

    "Gas Gas Gas (a cappella)" and "Gas Gas Gas" stay apart; "Gorgeous [feat. Kid Cudi]" and
    "Gorgeous" do not.
    """

    def keep(note: re.Match[str]) -> str:
        words = SAME_RECORDING.sub("", note.group(0))
        return note.group(0) if VERSION_WORDS.search(words) else ""

    return normalise(BRACKETED.sub(keep, text or ""))


def filename_titles(filename: str) -> set[str]:
    """The `title_key` of every title a file's name could carry.

    The name splits at its separators (" - ", "_", or "-" in a name with no spaces), and every
    run of neighbouring pieces is a candidate, with and without a leading track number. A title
    must equal a whole run, so "Honey" is not a title of "02 - Milk n' Honey.mp3".
    """
    stem = filename.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    separator = FILENAME_SEPARATOR if " " in stem else BARE_FILENAME_SEPARATOR
    cuts = [m.span() for m in separator.finditer(stem)]
    starts = [0] + [end for _, end in cuts]
    ends = [start for start, _ in cuts] + [len(stem)]
    titles = set()
    for i, start in enumerate(starts):
        for end in ends[i:]:
            run = stem[start:end]
            titles.add(title_key(run))
            titles.add(title_key(TRACK_NUMBER.sub("", run, count=1)))
    titles.discard("")
    return titles


def is_other_recording_folder(filename: str, title: str) -> bool:
    """Whether the file sits in a live or covers album's folder and the track is not live or a cover."""
    parts = filename.replace("\\", "/").rsplit("/", 2)
    folder = parts[-2] if len(parts) > 1 else ""
    return bool(
        OTHER_RECORDING_FOLDER.search(folder)
    ) and not OTHER_RECORDING_FOLDER.search(title)
