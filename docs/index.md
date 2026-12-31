# Homelab Docs

What to do when something breaks or needs a change. A machine is gone, the power was cut, or the
person who runs the lab is away: open [Break Glass](recovery/break-glass.md).
[How the Lab Fits Together](how-the-lab-fits-together.md) is the big picture.

## Something is wrong

### An alert is firing, and how to clear or silence it

An alert's text says what to do, and its `Runbook:` line opens the page with the steps. An alert
clears by itself once its cause is gone and the next check runs.
[Clear it sooner, or mute it](monitoring/alerting/alert-runbooks.md#clear-or-mute-an-alert). Karma,
at <span class="fqdn" data-host="karma.local">karma.local.&lt;domain&gt;</span>, lists the alerts that are firing.

### A page is not loading, or a site is down

One service: [its web page does not answer](monitoring/alerting/alert-runbooks.md#ingressprobefailedcritical).
Every public name answers 403 Forbidden: see the next entry. Nothing loads: [Break Glass](recovery/break-glass.md).

### Locked out by a CrowdSec ban (403)

A ban ends by itself after 4 hours. Until then use the `.local` names at home or over the VPN.
[Lift the ban, or repair CrowdSec](edge/crowdsec-waf-record.md#locked-out) when `.local` answers 403
as well.

### The internet is down

[What still works and what to check](monitoring/alerting/alert-runbooks.md#wanunreachable).

### A host does not answer

[One node is not ready](monitoring/alerting/alert-runbooks.md#k8snodenotready), or
[a host is dead](recovery/break-glass.md#pick-your-emergency).

### A disk is full, or storage is full

[A host's disk](monitoring/alerting/alert-runbooks.md#hostdiskfull) ·
[a service's volume](monitoring/alerting/alert-runbooks.md#pvcfull) ·
[the Backblaze storage cap](adr/background/longhorn-backup-tiering.md#stored-bytes).

### Turn the servers off, or a power cut

[Shut the whole lab down](recovery/break-glass.md#scenario-a-planned-shutdown-of-the-whole-lab) ·
[power is back](recovery/break-glass.md#scenario-power-returns-after-both-nodes-went-down).

### The web certificate does not renew

Traefik renews it by itself. [What to do when it does not](monitoring/alerting/alert-runbooks.md#certexpiringsoon).

## Changes and deploys

### Undo a deploy, or roll back a change

On GitHub, press *Revert* on the merged pull request and land the revert as any change. A
[host](deploy/host-packages.md#rolling-a-host-back) goes back the same way. Never revert an upgrade of k3s,
Longhorn or MetalLB. A service with a database may need [its volume put back too](recovery/drills/volume-snapshot-drills.md#the-revert-runbook).

### Stop all deploys, or start them again

[Stop and resume every service deploy](deploy/flux-deploy-plane.md#stopping-everything) ·
[stop updates on one host](deploy/host-packages.md#stopping-updates-on-one-host) ·
[before you clear a deploy hold](recovery/break-glass.md#before-you-clear-deploy_hold-or-resume-a-suspended-tag).

### A row under "Needs attention" on the Deploy page

A row stays until the thing it names is done. *CI failed* or *landing died*: a session fixes it and
lands again. *Apply by hand*: do the step, then press *Dismiss*.
[Every kind of row](deploy/deploying.md#the-deploy-queue-page).

### Restart a service

On daniel-box:
`sudo k3s kubectl -n homelab rollout restart deploy/<name> --field-manager=homelab-operator`

Plain `kubectl` only reads. A command that changes something, or runs a program in a pod, needs
`sudo k3s kubectl`.

### The docs look old, or the docs refresh failed

The site is built again at 06:17 and 18:17 UTC. A page that has not changed for months is normal.
[When the refresh failed](monitoring/alerting/alert-runbooks.md#docs-refresh).

## Passwords and access

### Change a password, an API key or a secret

[Find the secret and its steps](deploy/secret-rotation.md#daily-use).

### Forgot a password, or lost the second factor

[Set a new sign-in password](deploy/secret-rotation.md#authelia-user-passwords-mint-the-digest-then-store-both).
To reset it, enrol a key or a code again in the sign-in page's security settings.

### A phone or a computer is lost

[Do these first](recovery/lost-device.md#do-these-first).

### Add a phone or a computer to the VPN

At home, open wg-easy, add a client and scan its code.
[Phone](edge/wireguard-private-homelab-access.md#part-b-mobile-one-vpn-at-a-time) ·
[computer](edge/wireguard-private-homelab-access.md#part-a-desktop-mullvad-personal-wg-at-the-same-time-split-tunnel) ·
[the backup VPN](edge/wireguard-private-homelab-access.md#add-a-device). Delete the client to remove a device.

### Unblock a site in Pi-hole

[Allow the name on both Pi-holes](edge/pihole-dns-continuity-record.md#unblock-a-site-or-add-a-name).

## Files and backups

### Restore a file, or restore a service from a backup

[One file](recovery/longhorn-disaster-recovery.md#copying-data-back-from-a-backup) ·
[one service](recovery/longhorn-disaster-recovery.md#restoring-one-claim-on-a-healthy-cluster). Films and
music have one copy and no backup.

### When backups are made

The most important volumes go to Cloudflare R2 every day, most others to Backblaze once a week, and
some have no backup. [All Services](reference/services.md) shows each one.

## Home and media

### A download is stuck, or a film, movie, series or album is missing

Wait about 15 minutes, because a failed download is often repaired by itself. Then follow
[Everyday Media Jobs](services/media/everyday-media-jobs.md).

### Obsidian is not syncing

Your notes are on every device, so nothing is lost. [What each error
means](services/obsidian-sync.md).

### A newsletter stopped arriving

[Find where the mail stops](services/email-to-rss.md#a-newsletter-stopped).

### A lamp, light, sensor or remote is not working

[Find the lamp or the device, and the first thing to try](services/lights-and-sensors.md).

### Start or stop a game server

Open the Deploy page at <span class="fqdn" data-host="deploy.local">deploy.local.&lt;domain&gt;</span>, *Game servers*, and press *Start*.
[Join Valheim](services/games/valheim-modding.md).

### A Claude session or a new Claude version misbehaves

[What you want to do, and the command for it](claude/sessions/claude-code-host-units.md#what-you-want-to-do).

## Accounts and cost

[Every outside account](edge/external-dependencies.md#accounts) and what stops when it does.

## When this site is down

It runs on daniel-box. [Break Glass on
GitHub](https://github.com/DanielH2018/server/blob/master/docs/recovery/break-glass.md) needs no login
and says where the other copies are. Bookmark it.

Pages that explain how the lab is built are not in the sidebar or the search. The pages above link
the ones you may need, `docs/` in the repository holds all of them, and finished plans are in [the
archive](archive/README.md).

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
