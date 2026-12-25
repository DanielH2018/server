# `hosts/components/sops` — the `sops` command on every host

The component ships `/usr/bin/sops`, which execs the pinned binary
`hosts/packages/homelab-tools/package.yml` installs at `/usr/lib/homelab/bin/sops`. It makes the
package depend on `age`. All three host packages list it. `homelab-reconcile` removes any
`/usr/local/bin/sops`, because `/usr/local/bin` comes first on `PATH`.
`hosts/bootstrap-host.sh` creates the host's own age key, `/etc/homelab/age.key`, which
`homelab-secrets` decrypts the host's secrets with.

## Rules the files do not state

- **DR:** the user-home age keys are in no automated backup, because nothing outside a
  Longhorn volume is. `secrets/.sops.yaml` lists an off-box recovery key, whose private half is only in
  the operator's password manager, so the secrets survive losing every host key.
  `docs/recovery/break-glass.md` records which hosts keep a user-home key.
- **`secrets/.sops.yaml` is a list of public keys, one per machine.** It has no creation rules, and
  SOPS treats a config without them as absent. `secret.py set` reads the list and passes the
  keys to `sops`, so a bare `sops encrypt` needs `--age`.
- **To add, replace or remove a key,** follow *Changing the keys every file is encrypted to* in
  `docs/deploy/secret-rotation.md`.
