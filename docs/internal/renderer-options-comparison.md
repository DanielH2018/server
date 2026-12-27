# Renderer Options Compared

Python builders render the cluster manifests. Jinja renders the text payloads, such as config files
and embedded scripts, and the host packages.
[Python Builds the Cluster Manifests](../adr/0046-python-builders-render-the-cluster-manifests.md)
records that ruling. This page holds the measurements behind it, taken on 2026-12-03 against the
Jinja renderer of that day.

Three options were weighed: improve the Jinja renderer in place, move to Helm, or move to Python
builders. Each was prototyped on karma, sonarr and authelia at base commit `9c106e8e7`
([#10096](https://github.com/DanielH2018/server/issues/10096)). The Helm port was written but never
rendered, because no Helm binary was available, so its figures are less certain.
[The Renderer Keeps Jinja](../adr/0037-the-renderer-keeps-jinja-after-ansible.md) was an input.

## How it was measured

The prototypes never reached master. A tarball of them,
`renderer-options-10096-prototypes_2026-12-03.tar.gz`, sits beside the comparison artifact in
`~/.claude/artifacts/` on daniel-box.

- **Target text.** A script wrote what `cluster.render_tag` returned for each tag, in stub mode and
  in sentinel mode: 27 files and 36 documents.
- **Comparison.** Each document was parsed and compared as canonical JSON. Key order, quoting and
  comments outside a block scalar did not count. Text inside a block scalar counted byte for byte.
- **Pipeline.** A seam swapped the prototype's files into the real renderer, so the restart stamp,
  the placeholder passes, the five secret rules, the bundle and the round trip ran unchanged.
- **Line counts.** Non-blank lines were counted raw and with comments stripped. The Jinja side
  counts each role's templates plus the 19 shared templates they reach.

## Results

| Criterion | In place | Builders | Helm |
|---|---|---|---|
| Render identical after YAML normalisation | yes, by construction | 3 differences per mode, all sonarr-verify Job names | unverified |
| The pilot deletes more code than it adds | yes, estimated | no: adds 1,520 lines, deletes 1,271 | no: adds at least 1,689 |
| Builders: at least 30% fewer source lines | not applicable | no: 24% fewer stripped, 34% raw | not applicable |
| Renders from the git tree alone | yes | yes | only with a subprocess the determinism audit refuses |
| Placeholder mode, round trip and secret rules hold | yes | yes: round trip 35 objects, 0 differences | unverified |

The builders differences had one cause. sonarr's verify and seed Jobs took their names from a hash
of the rendered Deployment's text, comments included. With the hash forced to the old value, sonarr
matched at 0 differences. The Job names hash canonical JSON.

## Lines of source for the three roles

| Part | Jinja raw | Jinja stripped | Builders raw | Builders stripped | Helm raw | Helm stripped |
|---|---|---|---|---|---|---|
| Role code, payload templates included | 1,271 | 880 | 844 | 667 | 853 | 669 |
| Shared shapes | 1,685 | 859 | 676 | 593 | 645 | 529 |
| Python pre-pass | 0 | 0 | 0 | 0 | 191 | 171 |
| Total | 2,956 | 1,739 | 1,520 | 1,260 | 1,689 | 1,369 |

The Helm port left out authelia's CrowdSec pieces and 10 of its files. The builders role code was
363 lines of Python, 432 lines of authelia payload kept as Jinja, and karma's `karma.yaml.j2`. The
Jinja shared row counts whole files, including macros these roles do not call. Comments explain most
of the raw gap: without them builders was 28% smaller in total, not 49%.

## Migration cost

| Option | Roles that change | Per-role cutover | Fleet line delta |
|---|---|---|---|
| In place | 0 | none | about −30 to −80 lines in 8 renderer modules |
| Builders | 79 role directories | the raw-byte digest moves once | about −5,000 to −9,000 lines |
| Helm | 79 role directories | as builders, plus a pre-pass per role | positive at pilot scale |

The builders range assumed that a saving of 38% to 50% on manifest code held across 13,800 to
17,800 lines of manifest templates.

## Why builders won

With the cost of the move set aside, builders was the better end state:

- Indentation stops being a class of bug.
- Shared shapes are function signatures, so a mistyped argument raises at render time.
- `SecretRef` replaces the Jinja syntax-tree proof of secret use for every manifest.
- A role's shape can be tested without parsing rendered text.

A change in a builder is also shorter to review. A `startupProbe` was six lines of YAML in Jinja and
Helm, and one line in a builder:

```python
        "startupProbe": w.http_probe("/health", port, period=2, failures=30),
```

## Traps of a builder

- A reader has to open the library to learn that `failures` becomes `failureThreshold`.
- A builder dict hides YAML's type rules. `defaultMode: 0440` is 288, and a quoted Jinja value is a
  string, so a builder converts explicitly.
- A conditional can move with no visible change to the output's shape.
- `str(secret)` yields a plain string unless a check refuses it.
- Builders write no `#` comments into the manifest. A `DECIDED:` marker lives in the builder source.

## Why not the other two

- **In place** kept text manifests, so a wrong indent or a misplaced key surfaced only at render
  time or in schema validation.
- **Helm** fails quietly in several ways. A misspelled `.Values` key renders empty. A misplaced `{{-`
  is a byte difference inside a block scalar. `fromYaml` returns an error object instead of failing.
  `toJson` escapes `<`, `>` and `&`, so every script hash differs from Python's. Unquoted values load
  as floating-point numbers, and a duplicate `define` silently replaces the first. It also needed a
  Python pre-pass for about 12 values that Go templates cannot compute, and a Go parser to replace
  the secret rule that walks Jinja.

## What every option kept

- **Text payloads stay text.** A comment inside a block scalar is part of the string. Payload text is
  between 3,000 and 7,000 of about 23,800 role-template lines.
- **Host packages stay on Jinja**, because every host template is a text format.
- **The pipeline after the render stays**: placeholder mode, the round trip, the render-diff gates,
  deploy order, the snapshot and soak, the digests and the restart stamps. A matching port restarts
  no pod and renames no Job. The raw-byte digest of each role moves once, so Flux runs its snapshot
  and soak at cutover.
