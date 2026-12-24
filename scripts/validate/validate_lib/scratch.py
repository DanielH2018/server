"""Where a validator puts its scratch files."""

# On disk, because /tmp is a tmpfs with a per-user quota on daniel-server and daniel-box that
# other sessions' files can fill.
SCRATCH_ROOT = "/var/tmp"
