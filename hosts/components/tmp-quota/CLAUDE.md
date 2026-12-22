# `hosts/components/tmp-quota`

`component.yml` says how each cap is set and why a regular user needs a systemd user record.

## Autonomous-role contract (the quota check runs hourly with no human in the loop)

- **Scope / exclusions:** `homelab-tmp-quota-check` reads each passwd user's quota on `/tmp` and
  `/dev/shm` from the kernel. Each run first starts `homelab-dev-shm-quota`, which also runs at
  boot. That unit sets the `/dev/shm` cap for a user who has no limit there, and changes no limit
  that is already set. Neither unit covers root or a `DynamicUser=` uid.
- **Mode (explicit and reversible):** the enable links of the timer and of
  `homelab-dev-shm-quota.service` arm them. Dropping the component stops both on the install that
  drops it. The limits already set last until the next boot.
- **Authoritative source:** `quotactl_fd(2)` with `Q_GETQUOTA`. `findmnt` prints only the limit a
  uid starts with.
- **Abort valves:** the check skips its run while `/run/homelab/reboot-pending` exists, because
  the drop-in and the user record take effect at a boot.
- **Required evidence, every run:** each unit's result. A failed run pages as
  `SystemdUnitsFailed`. `journalctl -t tmp-quota-check` names each user over a cap, and
  `journalctl -t dev-shm-quota` holds the error of a limit the kernel refused to set.
- **Next-run review:** a user over the cap means systemd overwrote the limit. A regular user with
  no record under `/usr/lib/userdb` needs one. A user that has one means this systemd version no
  longer reads `tmpLimit` or `devShmLimit` from it.

ENFORCED: hosts/components/tmp-quota/tests/test_tmp_quota.py.
