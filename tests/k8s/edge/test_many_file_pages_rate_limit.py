"""Home Assistant's routes carry a limiter that fits its many small files.

One page load asks for more files than the edge's default burst of 150.

Run: uv run pytest tests/k8s/edge/test_many_file_pages_rate_limit.py
"""

from _k8s_render import rendered_docs, rendered_role_docs

# The least burst its page load needs.
BURST = 600


def test_every_home_assistant_route_names_a_limiter_that_fits_the_pages_files():
    limits = {
        doc["metadata"]["name"]: doc["spec"]["rateLimit"]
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
        for _role, _tpl, doc in rendered_role_docs("home-assistant")
        if doc.get("kind") == "IngressRoute"
    }

    assert limiters
    for route, names in limiters.items():
        assert len(names) == 1, (route, names)
        assert limits[names[0]]["burst"] >= BURST, (route, names[0])
