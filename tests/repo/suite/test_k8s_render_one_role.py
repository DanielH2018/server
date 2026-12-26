"""`_k8s_render.rendered_role_texts` and `rendered_role_docs`: one role's part of the render.

The routing case runs in a child process, because this process holds the shared render and a
fresh one is the only place a role renders alone, as it does under the affected-test recorder.
"""

import _k8s_render
from _k8s_render import rendered_docs, rendered_role_docs, rendered_texts


def test_a_role_rendered_alone_matches_its_part_of_the_shared_render():
    texts = tuple(rendered_texts())
    docs = list(rendered_docs())
    roles = sorted({role for role, _, _ in texts})
    assert {"homepage", "loki-homelab", "tft-assistant"} <= set(roles)
    for role in roles:
        assert _k8s_render._one_role_texts(role) == tuple(
            entry for entry in texts if entry[0] == role
        ), role
        assert list(rendered_role_docs(role)) == [e for e in docs if e[0] == role]
