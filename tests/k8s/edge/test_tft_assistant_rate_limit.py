"""The TFT page's routes, live and dev, carry a limiter whose burst covers a first visit to every tab.

A browser with no icon yet fetches each as it comes near the view, up to the 580 of Set 19. The
edge's default burst of 150 answered part of that with 429.

Run: uv run pytest tests/k8s/edge/test_tft_assistant_rate_limit.py
"""

from _k8s_render import rendered_role_docs, rendered_docs

SET_ICONS = 580


def test_every_route_to_the_tft_page_names_a_limiter_whose_burst_covers_every_icon():
    bursts = {
        doc["metadata"]["name"]: doc["spec"]["rateLimit"]["burst"]
        for _role, _tpl, doc in rendered_docs()
        if doc.get("kind") == "Middleware" and "rateLimit" in doc.get("spec", {})
    }
    limiters = {
        doc["metadata"]["name"]: [
            m["name"]
            for route in doc["spec"]["routes"]
            for m in route["middlewares"]
            if m["name"].startswith("rate-limit")
        ]
        for role in ("tft-assistant", "tft-dev")
        for _role, _tpl, doc in rendered_role_docs(role)
        if doc.get("kind") == "IngressRoute"
    }

    assert set(limiters) == {"tft-assistant", "tft-assistant-public", "tft-dev"}
    for route, names in limiters.items():
        assert len(names) == 1, (route, names)
        assert bursts[names[0]] >= 2 * SET_ICONS, (route, names[0])
