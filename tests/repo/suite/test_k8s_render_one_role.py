"""`_k8s_render.rendered_role_texts` and `rendered_role_docs`: one role's part of the render."""

import _k8s_render
from _k8s_render import rendered_docs, rendered_role_docs, rendered_texts


def test_a_role_rendered_alone_matches_its_part_of_the_shared_render():
    texts = tuple(rendered_texts())
    docs = list(rendered_docs())
    # A plain role, one built by a shared builder, and one with files of its own.
    for role in ("homepage", "loki-homelab", "tft-assistant"):
        assert any(entry[0] == role for entry in texts), role
        assert _k8s_render._one_role_texts(role) == tuple(
            entry for entry in texts if entry[0] == role
        ), role
        assert list(rendered_role_docs(role)) == [e for e in docs if e[0] == role]
