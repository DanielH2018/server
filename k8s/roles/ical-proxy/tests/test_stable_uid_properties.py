"""Properties of `ical_proxy.stable_uid` over the vault name in a task's note link."""

from hypothesis import example, given
from hypothesis import strategies as st

import ical_proxy as app

NOTE = "obsidian://open?vault={vault}&file=10%20Tasks%20%26%20Habits%2FHabits.md"
VAULTS = st.text(
    alphabet=st.characters(blacklist_characters="&", blacklist_categories=("Cc", "Z")),
    max_size=40,
)


@given(VAULTS, VAULTS)
@example("My_Vault", "My%20Vault")
def test_the_vault_name_never_moves_the_uid(one, other):
    def uid(vault):
        return app.stable_uid(
            {"SUMMARY": "🔲 Take Medicine", "DESCRIPTION": NOTE.format(vault=vault)}
        )

    assert uid(one) == uid(other)


@given(VAULTS)
def test_the_note_path_still_moves_the_uid(vault):
    habits = NOTE.format(vault=vault)
    source = habits.replace("Habits.md", "Source.md")
    summary = "🔲 Take Medicine"
    assert app.stable_uid(
        {"SUMMARY": summary, "DESCRIPTION": habits}
    ) != app.stable_uid({"SUMMARY": summary, "DESCRIPTION": source})
