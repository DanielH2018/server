---
name: ha-removing-a-feature
description: What a removed Home Assistant feature leaves behind that no check reports - simulator stand-ins, files on the volume, config entries, registry rows, unused secrets
metadata:
  type: feedback
---

Removing an automation, an integration or a helper leaves five things that no validator names.

- **The simulator's stand-ins must outlive the feature.** `bedroom_sim.py known` plays old commits'
  files, so a stand-in for a removed device or service has to stay, or every known day of that age
  breaks. Remove only the promise, its days and its `Known(` entry. Cut an entry by its title: several
  share one issue number.
- **A root file stays on the volume.** `config-install` does not sweep `/config`, so a deleted root
  file needs a name in the `rm -f` lines of `builder.py`.
- **A YAML integration that made its own config entry removes it at the next start.**
  `google_assistant` logs one error while it does. Entities of a removed automation, script, helper or
  template stay in the registry as `unavailable`, and the operator deletes them by hand.
- **A secret nobody reads turns `secret.py check` red.** Its file under `secrets/values/` and its
  rotation row go in the same PR, so say so at the start and not at the end.
- **A pruned Secret object needs a `Removes-Object:` line in a commit.** `repo_guards.py` finds it.

**Why:** the 2026-12-25 bedroom batch met all five, and three of them only at the last check.
**How to apply:** walk the list before the first commit of a removal.
