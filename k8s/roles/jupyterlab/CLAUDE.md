# jupyterlab — notebooks over the sports-db marts

JupyterLab on daniel-server for the sports analytics milestone. See repo-root `CLAUDE.md` for
shared conventions, and `docs/services/sports-analytics.md`, *Slice 5*, for the plan.

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=jupyterlab` gates the rollout
- **Image:** `ghcr.io/danielh2018/jupyterlab` (`jupyterlab_k8s_image`)
- **Route:** `jupyter.local.<domain>` (LAN only), Authelia two_factor
- **Claim:** `jupyterlab-work` (weekly -> B2 (default target))
<!-- /generated_from -->

## Notebooks live in Git; the claim holds scratch work

- **A notebook worth keeping is a file under `k8s/roles/jupyterlab/files/notebooks/`.** The
  image copies each one to `/home/notebook/git`, which the read-only root filesystem keeps
  read-only. A new notebook is a key under `image_builder_context_files` in
  `defaults/main.yml`
  (`tests/services/apps/test_jupyterlab.py::test_the_notebook_image_carries_every_notebook_in_git`).
  Its merge moves the content tag, and the next promotion rolls the pod onto it.
- **The image also holds airflow's `win_probability.py` beside the notebooks**, so
  `win_probability.ipynb` fits the model the `nfl_win_probability` DAG runs. The key under
  `image_builder_context_files` names it with `role='airflow'`, and an edit to the model
  moves this image's tag too. The file imports nothing from its package for that reason.
- **Work happens in `/home/notebook/work`, the `jupyterlab-work` claim.** To change a notebook
  from Git, open it, save a copy into `work/` with *File > Save Notebook As*, and edit the
  copy. To put the copy back in Git, download it with *File > Download* and commit it under
  `files/notebooks/`. Nothing pushes from the pod, so it holds no Git credential.
- **The claim is backed up weekly to B2** (the entry's `weekly_backup_claims` in
  `k8s/services.yml`), because scratch work cannot be re-derived. It is also the pod's `HOME`,
  so JupyterLab's settings and workspaces survive a restart.

## The kernel reads sports-db as `sports_reader`

- **A notebook connects with `psycopg.connect()`.** The pod's `PGHOST`, `PGDATABASE`,
  `PGUSER` and `PGPASSWORD` name sports-db's `sports` database and its read-only
  `sports_reader`, the role Grafana's "Sports" datasource reads with
  (`tests/services/apps/test_jupyterlab.py::test_the_pod_reads_the_store_as_sports_reader`).
  The reader sees the raw schemas as well as the marts. The `jupyterlab` Secret carries
  `sports_db_reader_password` as `PGPASSWORD`.
- **sports-db's own fence admits the pod.** `k8s/roles/sports-db/builder.py:manifests` lists
  `jupyterlab` beside `airflow-task` in `sports-db-callers`. The netpol baseline fences
  ingress only, so the kernel's other calls out, such as nflreadpy's downloads, need no
  policy.
- **A notebook that shows play-by-play credits nflverse**, because play-by-play is CC BY 4.0.
  `k8s/roles/jupyterlab/files/notebooks/team_epa.ipynb` carries the line.

## The image shares the sports DAGs' Python stack

- **`k8s/roles/jupyterlab/templates/Dockerfile.j2` includes `k8s/templates/Dockerfile-sports-python.j2`**,
  which airflow's `sports` image includes too, so a notebook imports the polars and nflreadpy
  versions a DAG does
  (`tests/services/apps/test_jupyterlab.py::test_the_notebook_image_installs_the_sports_stack_the_task_image_does`).
  A role's image reads only the templates of its own role and `k8s/templates/`, and a role's
  defaults see only the images the role builds, so the role builds its own image rather than
  running airflow's.
- **The base is the slim Python image, not Airflow's.** The notebook needs no Airflow, and
  the repo's Python pin group moves the `FROM` with every other Python pin. The sports task
  image runs Airflow's Python 3.12, so the two images share package versions, not the
  interpreter.

## The route is LAN-only and two_factor

- **Two logins: Authelia's two_factor gate, then Jupyter's own token**, as code-server keeps
  its own password behind Authelia. A kernel and a terminal run code as the notebook user. The
  entry's `public_route: false` keeps the page off the public name, as the milestone keeps
  every page
  (`tests/services/apps/test_jupyterlab.py::test_every_route_is_the_lan_name_behind_authelia`).
- **The pod makes its token once and keeps it on the claim**, at
  `/home/notebook/work/.jupyter/token` with mode 600
  (`k8s/roles/jupyterlab/builder.py:start_script`). The script hands it to Jupyter as
  `JUPYTER_TOKEN`, because a token Jupyter makes itself is printed to the log
  (`tests/services/apps/test_jupyterlab.py::test_the_pod_makes_its_jupyter_token_once_and_passes_it_by_env`).
  No SOPS key holds it, so no step outside the pod creates or rotates it.
- **To log in the first time**, the operator reads the token with
  `kubectl exec -n homelab deploy/jupyterlab -- cat /home/notebook/work/.jupyter/token` and
  enters it on the login page, which keeps it as a cookie. To rotate it, delete the file and
  restart the pod.
- **The route deletes the `Authorization` header before Authelia reads it.** JupyterLab's
  front end sends `Authorization: token <t>` on every API call, and Authelia's forward-auth
  answers 401 for a scheme it does not know, which leaves the lab a blank page. The
  `jupyterlab-strip-authorization` Middleware sits between `rate-limit` and `authelia`
  (`k8s/roles/jupyterlab/builder.py:strip_authorization`,
  `tests/services/apps/test_jupyterlab.py::test_every_route_deletes_the_authorization_header_before_authelia_reads_it`).
  Jupyter then authenticates the browser by its login cookie, and the front end sends the
  `_xsrf` cookie's value as `X-XSRFToken` on every write. code-server has no such clash,
  because its own login is a password form that sets a cookie.
- **The probes read `/api`**, which Jupyter answers without a token.
- **A chart needs the browser to reach jsDelivr.** Altair's default renderer writes HTML that
  loads Vega from `cdn.jsdelivr.net`, because JupyterLab's own Vega renderer reads Vega-Lite
  v5 and Altair 6 writes v6.
