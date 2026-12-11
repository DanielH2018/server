# k8s/arr-notification — the shared *arr Discord Connect declaration

This role renders no manifest and starts no workload. It declares one *arr app's Discord
"Connect" notification over the app's own API
(`k8s/roles/arr-notification/files/seed_arr_notification.py:main`), so the notification is repo
state rather than UI state. The declaration runs as a seed Job that radarr's, lidarr's and
prowlarr's `templates/verify/notification.yaml.j2` and sonarr's `builder.py` render
(*The Job form*, below). Each of those reads this role's script and defaults, a template by
`lookup()` and the builder by `role_file`. Those reads are the role's
only callers, and no app includes the role
(`k8s/roles/arr-notification/tests/test_seed_job.py::test_the_seed_job_reads_no_role_but_its_app_and_arr_notification`).

## No standalone deploy tag: `--tags arr-notification` matches no play and deploys nothing

Its callers reach it through a `lookup()`, never through
`--tags arr-notification`. It is not a `containers_list` entry, so a promoted image bump
here would match no play and deploy nothing while reporting success.
`k8s/roles/arr-notification/defaults/main.yml:k8s_autodeploy` is false for the same reason; the
reason string is `k8s/roles/arr-notification/defaults/main.yml:k8s_autodeploy_reason`.

## The seed creates a missing row and adopts a same-named one, matching implementation AND name

A missing row is created from the app's schema
(`k8s/roles/arr-notification/files/seed_arr_notification.py:schema_for`), and a row someone adds
by hand under the declared name first is adopted instead.

`find_notification` matches on implementation AND name, so a CustomScript that shares the
declared name is left alone
(`k8s/roles/arr-notification/files/seed_arr_notification.py:find_notification`,
`k8s/roles/arr-notification/tests/test_seed_arr_notification.py::test_a_same_named_notification_of_another_kind_is_not_adopted`).

## Decisions worth not re-opening: health-only triggers, adopt and never delete, never through Traefik

- **Health-only triggers.** Widening is an edit to `arr_notification_triggers` in
  `defaults/main.yml`, whose `# DECIDED:` marker carries the argument.
- **It adopts, it never deletes.** A Discord notification this role does not match is left
  alone. Deleting on a name miss would destroy live rows from a deploy path.
- **Every trigger the app carries is set, and the update merges into the body the API
  returned.** A body built from scratch blanks the fields the update does not name.
- **Never through Traefik.** The Job dials `<app>.homelab.svc.cluster.local`, and a hand run
  sets `ARR_HOST` to the Service's ClusterIP.
- **Secrets arrive in the environment, never on argv, and the script never prints a field
  value.**

`docs/services/media/arr-notification-before-state.md` holds the reasons for each decision,
the per-app API versions, why the role exists, and how to verify the seed by hand.

## The Job form

The seed runs as a post-apply mutation Job in `sonarr-verify`, `radarr-verify`,
`lidarr-verify` and `prowlarr-verify`. The Job's body is one macro, `k8s/templates/arr-notification-seed.yml.j2`.
radarr's, lidarr's and prowlarr's `templates/verify/notification.yaml.j2` call it, byte-identical in all three
(`k8s/roles/arr-notification/tests/test_seed_job.py::test_the_apps_call_the_one_shared_seed_job`).
sonarr renders through a builder. Its `k8s/roles/sonarr/builder.py:notification` hands the
arguments `scripts/renderer/builders/servarr.py:notification_seed` returns to
`scripts/renderer/renderer_lib/digest_job.py:digest_job`, the same body in Python
(`scripts/renderer/tests/builder/test_builder_job_shapes_match_templates.py::test_the_notification_seed_matches_its_template`).
A fix to the Job's body changes both until the last app moves to a builder.
The caller passes in every file the body needs. The two reads of this role must stay
in the caller, because `scripts/lib/k8s_role_callers.py:role_callers` reads only a role's own
templates and builder, and those reads are each app's only edge to this role
(`scripts/lib/tests/k8s/test_k8s_role_callers.py::test_the_lookup_form_resolves`).

- **The script is the one this role ships**, read by a cross-role `lookup()`, so a change here
  changes all four apps' renders. The template also reads
  `k8s/roles/arr-notification/defaults/main.yml:arr_notification_name`,
  `k8s/roles/arr-notification/defaults/main.yml:arr_notification_triggers` and
  `k8s/roles/arr-notification/defaults/main.yml:arr_notification_include_health_warnings` from
  `defaults/main.yml` as literals, and spells
  `k8s/roles/arr-notification/defaults/main.yml:arr_notification_username` as the app's name
  capitalised
  (`k8s/roles/arr-notification/tests/test_seed_job.py::test_the_job_declares_what_the_ansible_seed_declares`).
- **The API key comes from `<app>-exportarr`**, which the app's own render applies. The webhook
  comes from `<app>-notification`, a Secret in `<app>-verify` filled by substitution, so that
  Kustomization substitutes
  (`k8s/roles/arr-notification/tests/test_seed_job.py::test_every_secret_the_job_reads_is_rendered_before_it_runs`).
- **The Job reruns once per revision that rolls the app**, because its spec embeds a digest of
  the rendered Deployment (`ARR_DEPLOYMENT_DIGEST8` in
  `k8s/templates/arr-notification-seed.yml.j2`).
- **The Job also reruns when `arr_discord_webhook_url` rotates.** Its spec embeds the
  `cluster-vars.source` digest of that key (`ARR_WEBHOOK_DIGEST8`), so a rotation alone renames
  the Job and the seed writes the new URL into each app's database. The rendered
  `<app>-notification` Secret cannot carry the rotation, because its placeholder text does not
  move when the key does, and a test holds it
  (`k8s/roles/arr-notification/tests/test_seed_job.py::test_a_webhook_rotation_alone_renames_the_seed_job`).
- **The fence peers are in place.** The Job's pod carries `app: <app>-verify`, and
  each app's `netpol_from` lists that label. `tests/test_seed_job.py` checks that the
  Job's pod is one its app's fence admits
  (`k8s/roles/arr-notification/tests/test_seed_job.py::test_the_apps_fence_admits_every_flipped_job`).

## Tests: every rule is an accept/reject pair, and a second Job run must write nothing

`k8s/roles/arr-notification/tests/test_seed_arr_notification.py` holds every rule as an accept/reject pair over
`k8s/roles/arr-notification/files/seed_arr_notification.py:find_notification` /
`k8s/roles/arr-notification/files/seed_arr_notification.py:declared_body` /
`k8s/roles/arr-notification/files/seed_arr_notification.py:needs_update` —
the three functions that decide create, rewrite or no-op.

`tests/test_seed_job.py` renders the four apps' Jobs, runs the Job census over them, and
runs the rendered script twice against a fixture API from no row and from a drifted row. The
second run must write nothing; the Job's `homelab/rerun-safe` annotation names that test
(`k8s/roles/arr-notification/tests/test_seed_job.py::test_a_second_run_changes_nothing`).
