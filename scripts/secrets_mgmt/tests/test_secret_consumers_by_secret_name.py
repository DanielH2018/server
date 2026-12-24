"""`consumers` names a role that reads a secret through another role's Secret (#5416).

pihole-exporter never writes `pihole_password`: it reads the value from the `pihole-env`
Secret by name, so a grep for the variable misses it.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_consumers_by_secret_name.py
"""

from secrets_mgmt import secret_rotation as sr


def test_consumers_of_pihole_password_names_pihole_exporter(capsys):
    assert sr.main(["consumers", "pihole_password"]) == 0
    head, _, _ = capsys.readouterr().out.partition("To make a rotation take effect:")
    roles = {line.split()[0] for line in head.splitlines() if line.startswith("  ")}
    assert {"pihole", "pihole-exporter"} <= roles, roles
