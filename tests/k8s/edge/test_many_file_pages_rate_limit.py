"""The routes of Home Assistant and TeXBrain carry a limiter that fits their many small files.

One Home Assistant page load asks for more files than the edge's default burst of 150. TeXBrain
fetches its TeX files for offline use at about 28 a second, over the default's 300 a minute. A
Grafana board asks for up to 270 files in its first seconds, and every check on a host shares the
Prometheus door. The deploy page, the docs and the start page have the larger limit on their home
name alone.

Run: uv run pytest tests/k8s/edge/test_many_file_pages_rate_limit.py
"""

import pytest
from _k8s_render import rendered_docs, rendered_role_docs

# role -> the least burst and the least average per minute its page needs.
NEEDS = {"home-assistant": (600, 600), "texbrain": (600, 28 * 60)}


@pytest.mark.parametrize("role", sorted(NEEDS))
def test_every_route_names_a_limiter_that_fits_the_pages_files(role):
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
        for _role, _tpl, doc in rendered_role_docs(role)
        if doc.get("kind") == "IngressRoute"
    }

    burst, average = NEEDS[role]
    assert role in limiters
    for route, names in limiters.items():
        assert len(names) == 1, (route, names)
        assert limits[names[0]]["burst"] >= burst, (route, names[0])
        assert limits[names[0]]["average"] >= average, (route, names[0])


HOME_ONLY = {"deploy-ui", "docs", "grafana", "homepage"}


def test_the_larger_limit_stays_off_the_public_names_that_do_not_need_it():
    limiters = {
        doc["metadata"]["name"]: doc["spec"]["routes"][0]["middlewares"][0]["name"]
        for _role, _tpl, doc in rendered_docs()
        if doc.get("kind") == "IngressRoute"
        and doc["spec"]["routes"][0].get("middlewares")
    }

    home = HOME_ONLY | {"prometheus-monitoring"}
    assert {limiters[name] for name in home} == {"rate-limit-many-files"}
    assert {limiters[f"{name}-public"] for name in HOME_ONLY} == {"rate-limit"}
