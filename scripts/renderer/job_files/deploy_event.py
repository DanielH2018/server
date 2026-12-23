"""The `event=deploy` line, as `promote` and the soak Job both write it."""


def deploy_event(
    services: str,
    sha: str,
    result: str = "ok",
    *,
    duration_s: float | None = None,
    source: str,
) -> str:
    """The `event=deploy` logfmt line Grafana draws as a deploy annotation.

    `observability_deploy_annotation_expr` and `observability_flux_deploy_annotation_expr` read
    these lines from Loki. No value may hold whitespace, because none is quoted.

    Args:
        services: The services' names, joined by commas.
        sha: The deployed commit. The line carries its first 8 characters.
        result: `ok` or `fail`.
        duration_s: How long a failure took. An `ok` line carries none.
        source: What wrote the line.
    """
    took = "" if duration_s is None else f" duration_s={int(duration_s)}"
    return f"event=deploy services={services} sha={sha[:8]} result={result}{took} source={source}"
