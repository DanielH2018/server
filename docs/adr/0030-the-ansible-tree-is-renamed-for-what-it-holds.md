---
id: "0030"
title: The Ansible Folder Is Renamed
status: Accepted
date: 2026-11-13
governs: []
---

# The Ansible Folder Is Renamed

The `ansible/` folder, which no longer held Ansible, is split into `k8s/`, `secrets/`, `tests/` and
an inventory folder, and no alias keeps an old path. The rename is done. The inventory folder was
later replaced, as [Variables Live with What They
Describe](0042-each-variable-lives-with-what-it-describes.md) records.

## Status

Accepted on 2026-11-13. The record named above and [Each Secret Has Its Own
File](0053-each-secret-has-one-file-encrypted-to-its-readers.md) changed part of it.

## Context

`ansible/` held no Ansible. No playbook existed, no role had `tasks/`, ansible-core was absent from
the lock, and `ansible/roles/` held only `k8s/` ([Each Host Has Its Own
Package](0029-each-host-is-configured-by-its-own-package-not-ansible.md)). All five reviewers of an
audit named the directory name as the root cause of the drift they found.

Most readers of these paths run from a checkout, so they change in the same commit as the tree. Four
readers are installed from a host package instead, and a host package installs after the merge, not
with it:

- The approval list of the agent's landing unit, `/etc/claude-land/approval-paths`, from
  `hosts/components/claude-code/templates/claude-land-approval-paths.j2`. Its entries for the
  secrets and the cluster-base role are literal paths.
- The Renovate agent's lander, `land_renovate_pr.py`. It refuses a PR that changes the inventory or
  a denylisted role, and it matches both by path prefix.
- The host-package builder's `builder_python.py`. It reads the commit's `host_python_version` from
  the inventory.
- The SUC rehearsal helper, `suc_rehearsal.py`. It globs the k8s roles' defaults in a checkout.

A rename that merged first would leave each of these reading a path that no longer exists. The
approval list and the Renovate lander would fail open: a change to the secrets or to the inventory
would land without the refusal that guards it.

## Decision

The `ansible/` tree is renamed to these directories. The installed readers name the first four rows,
so a change to one of them costs another install cycle:

| Before | After | Fixed by |
|---|---|---|
| `ansible/roles/k8s/<role>/` | `k8s/roles/<role>/` | installed readers |
| `ansible/inventory/` | `inventory/` | installed readers |
| `ansible/vars/` | `secrets/` | installed readers |
| `ansible/.sops.yaml` | `secrets/.sops.yaml` | installed readers |
| `ansible/roles/conftest.py` | `k8s/conftest.py` | checkout readers |
| `ansible/templates/` | `k8s/templates/` | checkout readers |
| `ansible/secret_rotation.yml` | `secrets/secret_rotation.yml` | checkout readers |
| `ansible/tests/` | `tests/` | checkout readers |
| `ansible/README.md` | deleted; this record replaces it | checkout readers |
| `scripts/lib/ansible_inventory.py` | `scripts/lib/inventory_lists.py` | checkout readers |
| `scripts/lib/ansible_jinja_env.py` | `scripts/lib/guard_jinja_env.py` | checkout readers |

No alias or symlink keeps an old path.

The rename lands in two steps, so that no installed reader fails open:

1. Each installed reader accepts both the old and the new path. That change ships in the host
   packages, and the packages are installed on their hosts.
1. The tree moves, together with every reader that runs from a checkout. The installed readers drop
   their `ansible/` paths afterwards.

## Consequences

- Between the two steps, the approval list carried entries that matched nothing, which costs
  nothing.
- The second step moved every path consumer at once: `.gitignore`'s allow lines, `.gitattributes`,
  the SOPS rules, `pyproject.toml`'s `testpaths`, rule globs, prek regexes, CI workflows, docs
  generators, skills and agent briefs.
- The rotation register, `secrets/secret_rotation.yml`, holds no secret. A check that expects every
  YAML file under `secrets/` to be encrypted has to leave it out.
- Copies of `ansible/` paths outside the repository do not move with it. The dotfiles repo's
  auto-mode classifier text names these paths and deploys through `chezmoi apply`, so it has to name
  a new path before the tree moves.

## What the move settled

- The roles' conftest sits at `k8s/conftest.py`, not inside `k8s/roles/`. Every walk over the roles
  directory reads each entry as a role.
- `lib.repo_paths` names the new trees as `K8S`, `K8S_ROLES`, `SHARED_TPL`, `INVENTORY`, `SECRETS`
  and `TESTS`.
- The homelab-mcp pod mounts checkout directories from its node. It requires `k8s_primary_node`,
  daniel-box, whose checkout `checkout-sync` keeps current.
- Comments inside shipped `templates/` and `files/` kept their `ansible/` paths, because rewriting
  them would change the render.

## Governs

The tests that hold the installed readers to the new paths are `hosts/tests/claude_code/test_claude_lander.py`,
`hosts/components/renovate-agent/tests/test_land_renovate_pr.py`,
`hosts/lib/tests/package_builder/test_host_package_builder_python.py` and
`hosts/components/hypervisor/tests/test_suc_rehearsal.py`.
