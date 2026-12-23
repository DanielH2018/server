"""Properties of `obsidian_links.WIKILINK`, the pattern that reads a wikilink's target."""

from hypothesis import given
from hypothesis import strategies as st
from obsidian_links import WIKILINK

# A target ending in a backslash is left out: `[[a\|x]]` cannot be told from an escaped pipe.
_target = st.text(st.sampled_from("ab/ .\\"), min_size=1, max_size=8).filter(
    lambda target: not target.endswith("\\")
)
_anchor = st.sampled_from(["", "#Tea", "^block"])
_alias = st.text(st.sampled_from("ab |\\#^["), max_size=8)


@given(target=_target, anchor=_anchor, alias=_alias)
def test_an_escaped_and_a_plain_pipe_capture_the_same_target(target, anchor, alias):
    for pipe in ("|", "\\|"):
        link = f"[[{target}{anchor}{pipe}{alias}]]"
        match = WIKILINK.fullmatch(link)
        assert match is not None, link
        assert match.group(1) == target
