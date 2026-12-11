"""tft-assistant's routes carry a limiter whose burst covers the page's cold load.

The page fetches every icon its views use at once, 630 for Set 19, and a new image renames
them all, so every release puts each reader through one cold load. The edge's default burst
of 150 answered part of that load with 429.

Run: uv run pytest tests/k8s/edge/test_tft_assistant_rate_limit.py
"""

from _k8s_render import rendered_role_docs, rendered_docs

COLD_LOAD_ICONS = 630


def test_both_tft_assistant_routes_name_a_limiter_whose_burst_covers_a_cold_load():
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
        for _role, _tpl, doc in rendered_role_docs("tft-assistant")
        if doc.get("kind") == "IngressRoute"
    }

    assert set(limiters) == {"tft-assistant", "tft-assistant-public"}
    for route, names in limiters.items():
        assert len(names) == 1, (route, names)
        assert bursts[names[0]] >= 2 * COLD_LOAD_ICONS, (route, names[0])
