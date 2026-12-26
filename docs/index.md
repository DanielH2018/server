# Homelab docs

Reference and runbooks for this homelab: `daniel-box` (k3s server), `daniel-server` and
`daniel-pi5` (k3s agents), and `daniel-pi` (host services outside the cluster). The
[Hosts reference](reference/hosts.md) lists every host the inventory declares.

## Where to start

- **Hosts** and **Services** say what runs here. Each opens with a generated table of every host
  or every service, and the hand-written records of single hosts and services follow it.
- **Reference** holds the other generated tables: networking, secrets, scheduled jobs and the
  state of the lab's loops.
- **Decisions** are the architecture-decision records: what was chosen, why, and what it cost.
  Its *Background* pages are the long-form working-out behind some of those records. The first,
  [What the target-architecture migration built](adr/background/what-the-migration-built.md),
  describes how the cluster, the monitoring and the hosts are each managed from git, and is the
  page to read first for how the lab fits together.
- **Deploy, Land and CI**, **Monitoring and Alerting** and **Edge and Access** cover day-to-day
  operation.
- **Recovery and Upgrades** is for upgrading a subsystem, or restoring one after something broke.
  [Break glass](recovery/break-glass.md) is the single entry point for rebuilding or recovering
  the lab when the author is unavailable or daniel-box is gone.
  [A lost phone, tablet or computer](recovery/lost-device.md) says what to close when one goes
  missing.
- **The Repo** describes the repository itself: how its Python is laid out, what each script
  does, and how Renovate updates it.
- **Claude Tooling** covers the Claude Code sessions that work in the repository.
- **The archive** is not in the navigation. It is the record of work that shipped, spikes
  that concluded and workloads that retired, and none of it is instructions. The
  [archive index](archive/README.md) lists each archived page and names the page that
  documents its result.
- **Artifacts** is not a page. It is a link off this site to the artifact browser.

## Reading these pages when the site is down

This site runs as a pod on daniel-box, behind Traefik and Authelia, so an outage of any of them
takes the runbooks down with it. Two copies of the same pages do not depend on the cluster:

- **GitHub:** [the `docs/` directory](https://github.com/DanielH2018/server/tree/master/docs) is
  public and needs no login. Start at
  [Break glass](https://github.com/DanielH2018/server/blob/master/docs/recovery/break-glass.md).
- **On daniel-box and daniel-server:** the checkout at `~/server/docs/`.

A page's URL names its file. Drop the site's host, add `docs/` in front of the path, and
replace the trailing slash with `.md`. An alert's `runbook_url` of
`https://docs.daniel-hunter.com/recovery/k3s-etcd-restore/` is therefore
`docs/recovery/k3s-etcd-restore.md`. A URL that names a directory, such as `/adr/`, is that
directory's `index.md`. The part after `#` is a heading on that page.

The generated pages under `docs/reference/` are committed, so GitHub and the checkouts show
them too. A table that a page pulls in from a generated fragment shows on GitHub as its include
line, `--8<-- "assets/generated/fragments/<name>.md"`. Open that file under
`docs/assets/generated/fragments/` to read the table.

## Commands in runbooks

The operator runs as `ubuntu`, so a command in a runbook runs from that shell as written.
A command that needs root, such as every `k3s` subcommand, starts with `sudo`. A step that
holds a root shell opens its code block with `sudo -i` and shows the commands after it without
`sudo`. the `runbook-k3s-commands-carry-sudo` row of `tests/repo/census_rows/test_census_rows_text.py` fails on a fenced `k3s` command that has
neither. Plain `kubectl` needs no `sudo`, because the `ubuntu` kubeconfig reads the cluster.

## What generates what

A generated page starts with a *Generated file* banner, whichever section lists it. The scripts
under `scripts/docs/` render it from this repository, and a cron regenerates it. Do not edit one
by hand: a hook rejects the edit.

The reference pages read `containers_list` in `k8s/services.yml`,
the per-role IngressRoute macro calls, the Longhorn backup-tier volume lists, and each role's
`k8s_autodeploy` declaration. A fact none of those sources carries prints its reason instead of
a value.

The scripts page reads each script's own module docstring, parsed rather than imported. So the
way to change what it says about a script is to change that script's docstring.

## Reading a page's freshness

Two separate signals, because they answer different questions:

- A page's `generated_at` frontmatter says when **that page's content** last changed. A page
  that has not changed in months is normal.
- The **site build time** below says when the refresh cron last ran. A site that has not been
  built in weeks means the cron stopped.

A hand-written page has no `generated_at`, so it carries a footer instead: the date of its
last commit, and which of the repo files it names changed after that. A moved source does
not make the page wrong, it makes it the page to reread next. The
[freshness table](reference/freshness.md) ranks every hand-written page that way.

<p id="build-stamp" class="build-stamp"></p>

<script>
// build-info.json is written into the built site by scripts/docs/build_docs.py and is never
// committed — keeping it out of the repo is what stops every cron run producing a commit.
// Degrades silently: a missing file leaves the line empty rather than showing an error.
fetch("/build-info.json")
  .then((r) => (r.ok ? r.json() : null))
  .then((d) => {
    if (d && d.built_at) {
      // The generators status matters as much as the timestamp. docs-refresh.sh's open-PR
      // path rebuilds the site without regenerating the pages, and a
      // bare timestamp reads identically to a full run — so a stuck-open PR served pages
      // that got staler every twelve hours under a stamp that said "just built".
      var note = "Site last built: " + d.built_at;
      if (d.generators && d.generators !== "ok") {
        note += " — pages NOT regenerated this run (" + d.generators + ")";
      }
      document.getElementById("build-stamp").textContent = note;
    }
  })
  .catch(() => {});
</script>
