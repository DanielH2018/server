# `hosts/components/tmp-quota`

`component.yml` says how the cap is set and why a regular user needs a systemd user record.

## Autonomous-role contract (the quota check runs hourly with no human in the loop)

- **Scope / exclusions:** `homelab-tmp-quota-check` reads each user's quota on `/tmp` from the
  kernel. It changes no quota, and it does not read `/dev/shm`.
- **Mode (explicit and reversible):** the timer's enable link arms it. Dropping the component
  stops it on the install that drops it.
- **Authoritative source:** `quotactl_fd(2)` with `Q_GETQUOTA`. `findmnt /tmp` prints only the
  limit a uid starts with.
- **Abort valves:** the unit skips its run while `/run/homelab/reboot-pending` exists, because
  the quota files take effect at a boot.
- **Required evidence, every run:** the unit's result. A failed run pages as
  `SystemdUnitsFailed`, and `journalctl -t tmp-quota-check` names each user over the cap.
- **Next-run review:** a user over the cap means systemd overwrote the mount's limit. A regular
  user with no record under `/usr/lib/userdb` needs one. A user that has one means this systemd
  version no longer reads `tmpLimit` from it.

ENFORCED: hosts/components/tmp-quota/tests/test_tmp_quota_check.py.
