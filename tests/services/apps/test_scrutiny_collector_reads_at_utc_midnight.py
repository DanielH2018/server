"""Two consecutive Scrutiny readings span one UTC day.

The Homelab history board's "Disk data written per day" panel subtracts a day's reading from the
next one and dates the result by UTC day. A collector on the homelab's timezone reads hours
into the UTC day, so each point would mix two days' writes.
"""

from _k8s_render import pod_spec, rendered_role_docs


def test_the_collector_runs_at_midnight_on_a_utc_clock():
    [collector] = [
        doc for *_, doc in rendered_role_docs("scrutiny") if doc["kind"] == "DaemonSet"
    ]
    [container] = pod_spec(collector)["containers"]
    env = {item["name"]: item.get("value") for item in container["env"]}

    assert (env["COLLECTOR_CRON_SCHEDULE"], env["TZ"]) == ("0 0 * * *", "UTC")
