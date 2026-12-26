# Renderer Options Compared

Design comparison, written 2026-12-03 for
[#10096](https://github.com/DanielH2018/server/issues/10096). It weighs three ways to change
the cluster render: improve the Jinja renderer in place, move to Helm, or move to Python
builders. Each was prototyped on karma, sonarr and authelia at base commit `9c106e8e7`.
[Python Builds the Cluster Manifests](../0046-python-builders-render-the-cluster-manifests.md) records the ruling, and
[The Renderer Keeps Jinja](../0037-the-renderer-keeps-jinja-after-ansible.md) was an input to it.

## How it was measured

The prototypes never reached master. A tarball of them,
`renderer-options-10096-prototypes_2026-12-03.tar.gz`, sits beside the comparison artifact in
`~/.claude/artifacts/` on daniel-box. Four scripts did the measuring:

- **Target text.** A script wrote what `cluster.render_tag` returns for each tag, in stub mode
  and in sentinel mode. That text is labelled and not yet stamped: 27 files and 36 documents
  across `karma`, `sonarr`, `sonarr-verify` and `authelia`.
- **Comparison.** Each document was parsed and compared as canonical JSON. Key order, quoting
  and `#` comments outside a block scalar did not count. Text inside a block scalar, such as
  `karma.yaml` or authelia's `configuration.yml`, counted byte for byte.
- **Pipeline.** A seam swapped a prototype's files into the real renderer. The restart stamp,
  the prune label, placeholder passes 2 and 3, the five secret rules, the bundle and
  `shadow_diff.py roundtrip` all ran unchanged on the prototype's output.
- **Line counts.** Non-blank lines were counted raw and again with comments stripped. The Jinja
  side counts each role's templates plus the 19 shared templates they reach.

The Helm port was written but never rendered. The session could not fetch a Helm binary, and
none is installed on any host.

## Results against the issue's criteria

| Criterion | In place | Builders | Helm |
|---|---|---|---|
| Render identical after YAML normalisation | yes, by construction | 3 differences per mode, all sonarr-verify Job names | unverified |
| The pilot deletes more code than it adds | yes, estimated | no: adds 1,520 lines, deletes 1,271 | no: adds at least 1,689 |
| Builders: at least 30% fewer source lines | not applicable | no: 24% fewer stripped, 34% raw | not applicable |
| Renders from the git tree alone | yes | yes | only with a subprocess the determinism audit refuses |
| Placeholder mode, round trip and secret rules hold | yes | yes: round trip 35 objects, 0 differences | unverified |

The three builders differences come from one cause. sonarr's verify and seed Jobs take their
names from a hash of the rendered Deployment's text, comments included. The builder writes the
same objects in different bytes, so the names move.
[#11174](https://github.com/DanielH2018/server/issues/11174) moves that hash to canonical JSON.
With the hash forced to the old value, sonarr matched at 0 differences.

## Lines of source for the three roles

| Part | Jinja raw | Jinja stripped | Builders raw | Builders stripped | Helm raw | Helm stripped |
|---|---|---|---|---|---|---|
| Role code, payload templates included | 1,271 | 880 | 844 | 667 | 853 | 669 |
| Shared shapes | 1,685 | 859 | 676 | 593 | 645 | 529 |
| Python pre-pass | 0 | 0 | 0 | 0 | 191 | 171 |
| Total | 2,956 | 1,739 | 1,520 | 1,260 | 1,689 | 1,369 |

The Helm port does not port authelia's CrowdSec pieces or 10 of its files. The builders role
code is 363 lines of Python, plus 432 lines of authelia payload kept as Jinja, plus karma's own
`karma.yaml.j2`. The Jinja shared row counts whole files, including macros these roles do not
call. Comments explain most of the raw gap: stripped of them, builders is 28% smaller in total,
not 49%.

## What every option keeps

- **Text payloads stay text.** A comment inside a block scalar is part of the string, so
  `karma.yaml` and authelia's `configuration.yml` stay text templates under every option.
  Across the fleet, payload text is between 3,000 and 7,000 of about 23,800 role-template lines.
- **Host packages stay on Jinja.** Every host template is a text format.
- **Placeholder mode and the round trip stay** while Flux substitutes anything.
- **Deploy order, the snapshot, soak, pre-pull and gate Jobs, digests and restart stamps stay.**
  None of them is templating. The engine-bound code is the rule 5 proof: `jinja_aliases.py`,
  `jinja_uses.py`, `var_aliases.py` and rule 5 in `secret_checks.py`, about 1,300 lines with
  about 1,100 lines of tests.

## Gates and checksums under a port

| Mechanism | What it hashes or reads | Effect of a port |
|---|---|---|
| `checksum/restart` (`restart.py:restart_values`) | canonical JSON of the parsed objects | none: a matching port restarts no pod |
| `snapshot.role_digest8`, `digests.json` | raw bytes of each file | moves once per role at cutover, so Flux runs its snapshot and soak |
| verify and seed Job names | canonical JSON of the parsed objects, since #11174 | none: a matching port renames no Job |
| render-diff gates | the rendered tree | independent of the engine; arm 5 refuses the cutover of a suspended role |
| secret rules 1 to 4 | rendered output | independent of the engine |
| rule 5 | the Jinja syntax tree | builders: a `SecretRef` type covers manifests, and payload templates keep rule 5; Helm: needs a Go `text/template/parse` walker |
| determinism audit | file opens and program starts | builders run in process and pass; Helm's subprocess fails |

## How a reviewer reads a diff

The same change in all three, a `startupProbe` on karma's container, gives the same render
diff. In Jinja and Helm the source diff is six lines of literal YAML. In a builder it is one
line:

```python
        "startupProbe": w.http_probe("/health", port, period=2, failures=30),
```

- A builder diff cannot be mis-indented. A reviewer reads the library to learn that `failures`
  becomes `failureThreshold`.
- A builder dict hides YAML's type rules. `defaultMode: 0440` is 288, and a quoted Jinja value
  is a string, so a builder converts explicitly.
- Builders and Helm drop the rendered `#` comments. The three roles and the macros they reach
  carry 17 `DECIDED:` markers, out of 148 in the fleet's templates. A migration carries each one
  into the builder source.

## Failure modes

- **In place.** A template is still text. A wrong indent or a misplaced key surfaces at render
  time or in OpenAPI validation.
- **Builders.** Type mistakes replace indent mistakes. A conditional can move with no visible
  change to the output's shape. `str(secret)` yields a plain string unless an AST check refuses
  it.
- **Helm.** A misspelled `.Values` key renders empty. One misplaced `{{-` is a byte difference
  inside a block scalar. `fromYaml` returns an error object instead of failing, so bad input is
  hashed silently into a Job name. `toJson` escapes `<`, `>` and `&`, so every script hash
  differs from Python's. Unquoted values load as float64. A duplicate `define` silently replaces
  the earlier one. Helm's pre-pass computes about 12 values Go templates cannot, among them
  `netpol_callers`, the tier PriorityClass, file embeds and every script ConfigMap hash.

## End state, set apart from the migration

Without the cost of the move, builders is the better end state:

- Indentation stops being a class of bug.
- Shared shapes are function signatures, so a mistyped argument raises at render time.
- `SecretRef` replaces the syntax-tree proof for every manifest.
- A role's shape can be tested without parsing rendered text.

Builders still keeps Jinja for text payloads and host packages, and rule 5 for each payload
template that names a secret. In place keeps text manifests, the full rule 5 proof and
indentation as a class of bug, which [The Renderer Keeps Jinja](../0037-the-renderer-keeps-jinja-after-ansible.md) accepted.

## Migration cost

| Option | Roles that change | Per-role cutover | Fleet line delta |
|---|---|---|---|
| In place | 0 | none | about −30 to −80 lines in 8 renderer modules |
| Builders | 79 role directories | the raw-byte digest moves once | about −5,000 to −9,000 lines |
| Helm | 79 role directories | as builders, plus a pre-pass per role | positive at pilot scale |

The builders range assumes the three roles' saving of 38% to 50% on manifest code holds across
13,800 to 17,800 lines of manifest templates, with the payload text unchanged.
