# Security Review — Detailed Guide

This guide defines the security standards for this homelab. The `security-review` agent reads this file to calibrate findings against project-specific expectations.

---

## Severity Ratings

| Level | Meaning | Examples |
|-------|---------|---------|
| **Critical** | Immediate risk of credential exposure or full compromise | Plaintext secret in committed file, privileged container with host network |
| **High** | Significant exposure if exploited | Admin panel reachable without Authelia, HTTP-only service, SOPS bypass |
| **Medium** | Increases attack surface or violates defence-in-depth | Unnecessary port exposed on host, missing resource limits, overly broad volume mount |
| **Low** | Best-practice gap with limited direct impact | Missing healthcheck, unpinned image tag, a Job or script that echoes a non-secret config value it reads from a Secret |

---

## 1. Exposed Credentials / Secrets

### What to look for

- **Plaintext values** in any committed `.yml`, `.env`, `.j2`, or script file where a secret is expected
- **Hardcoded credentials** in the Pi's `compose.yaml.j2` templates under `hosts/components/pi-compose/services/` (passwords, API keys, tokens)
- **Unencrypted files** inside `secrets/` — these must be SOPS-encrypted. A vars file (`estate/vars.yml`, `k8s/vars.yml`, a `hosts/` `vars.yml`) holds no secret value at all
- **`.env` files** checked into git that contain real values instead of placeholders
- **Git history** exposure — check if a secret was ever committed even if later removed

### Standards for this project

- All secrets live in `secrets/secrets.yml`, encrypted with SOPS + age
- Templates reference secrets as `{{ variable_name }}` — never inline values
- `secrets/.sops.yaml` gives a creation rule to `.yml`/`.yaml` files under `secrets/` only. A vars
  file is never encrypted, so a secret value in one is Critical
- An agent adds a secret through the `/add-secret` skill; a `sops` edit decrypts the file and is
  the operator's
- A Job or script that handles a credential never prints it (`.claude/rules/k8s-templates.md`)

### Remediation pattern

```yaml
# BAD — hardcoded in template
environment:
  - PASSWORD=mysecretpassword

# GOOD — referenced from SOPS-encrypted vars
environment:
  - PASSWORD={{ my_service_password }}
```

---

## 2. Insecure Configurations

### Docker / Docker Compose

- **`privileged: true`** — flag as High unless there is a documented reason (e.g. WireGuard requires it); confirm it is intentional
- **`network_mode: host`** — flag as Medium; most services should use the `proxy` network
- **Volume mounts** — overly broad mounts (e.g. `- /:/host`) are Critical; mounting `/var/run/docker.sock` is High (grants full Docker control) — verify only `docker-proxy` uses it intentionally
- **`cap_add`** — only `NET_ADMIN` (WireGuard) and `SYS_TIME` (NTP) are expected; anything else is suspicious
- **Missing `restart: unless-stopped`** — Low; all services should restart automatically

### Traefik / Reverse Proxy

- **HTTP entrypoint without redirect** — all external services must redirect HTTP → HTTPS
- **Exposed dashboard** without authentication — Traefik dashboard must be behind Authelia or disabled
- **Missing TLS** — an `https` IngressRoute with no `tls:` block — flag as High
- **`insecureSkipVerify`** in Traefik config — flag as Medium

### Authelia

- A routed k8s service gets the `authelia` middleware from `k8s/templates/ingressroute.yml.j2`. A
  route without it carries `auth_exempt` on its `containers_list` entry in `k8s/services.yml`, and
  that entry should say why
- Access rules come from `auth_exempt` and `auth_tier` on the `containers_list` entries
  (`k8s/roles/authelia/CLAUDE.md`, *A service's tier is `auth_tier` on its `containers_list` entry, and an entry without one fails the render*). Check them for an
  exemption with no reason, or a tier lower than the service needs

### CrowdSec

- There is ONE edge (the cluster's k8s Traefik) and ONE LAPI. The Docker Traefik role was archived
  at Phase F (2026-08-13). Confirm the bouncer middleware is attached entrypoint-wide in
  `k8s/roles/traefik/templates/static-config.yaml.j2`. A middleware that fails to construct is not a
  partial failure: Traefik 404s every router referencing it, so "the edge is down" and "the WAF is off"
  look different, but "the plugin silently disabled itself" (unwritable `/plugins-storage`) looks like
  neither.
- Host auth.log coverage is the crowdsec-node-agent DaemonSet deployed to both daniel-box and
  daniel-server. You cannot run commands, so name this check in the report for the operator:
  `kubectl -n homelab exec deploy/crowdsec -c crowdsec -- cscli machines list` should show five (engine, k8s-traefik, k8s-authelia,
  k8s-node-agent-daniel-box, k8s-node-agent-daniel-server). A dead agent is invisible from the
  outside — the pod stays healthy and detection just stops.
- Flag any service that routes traffic externally without going through Traefik

---

## 3. Authentication & Authorization Gaps

### What to check

- **Every web-facing service** behind Traefik must either have Authelia middleware or a documented reason it does not (e.g. has its own auth, is public by design)
- **Exposed host ports** — services should not bind to `0.0.0.0:<port>` unless there is a specific reason (e.g. game servers, WireGuard UDP). Prefer letting Traefik handle ingress
- **Default credentials** — check if any service (Grafana, Portainer, etc.) is deployed without changing default admin passwords via vars

### Expected public/no-auth services

These intentionally skip Authelia:

| Service | Reason |
|---------|--------|
| Jellyfin | Has its own user auth |
| WireGuard | UDP protocol, not HTTP |
| Game servers (Valheim) | Game protocol, not HTTP |

Flag anything not on this list that lacks Authelia middleware.

### Remediation pattern

Remove the `auth_exempt` from the service's `containers_list` entry in `k8s/services.yml`, and give
the entry an `auth_tier` (`one_factor` or `two_factor`). The IngressRoute then renders with the
`authelia` middleware.

---

## 4. SQL Injection & XSS

These risks are minimal in an infrastructure repo but apply to:

- **Python scripts** in `scripts/` — check for shell injection via `subprocess` with unsanitised input, or `os.system()` calls
- **N8N workflows** — if any workflow constructs SQL queries or HTTP requests from user-supplied data
- **Shell templates** (`*.sh.j2` under a k8s role, scripts in a host package) — check for an
  unquoted variable that could allow injection:
  ```bash
  # BAD
  echo {{ user_input }}
  # GOOD — pass the value through the container's env, and quote the shell variable
  echo "$USER_INPUT"
  ```

---

## File Locations to Always Check

| Path | What to look for |
|------|-----------------|
| `secrets/secrets.yml` | Must be SOPS-encrypted: every value reads `ENC[` (the key check in `.claude/rules/secrets.md`) |
| `k8s/roles/*/templates/*.j2` | **Main surface.** No hardcoded secrets; also privileged/hostPath/hostNetwork pods, over-broad RBAC, missing `securityContext`, secrets in env/ConfigMaps, IngressRoutes skipping the `authelia` middleware |
| `hosts/components/k3s-server/` | Cluster RBAC, the read-only ServiceAccount |
| `hosts/components/pi-compose/services/*/compose.yaml.j2` | No hardcoded secrets (daniel-pi tier); a secret arrives through `compose.env` |
| `estate/vars.yml`, `k8s/vars.yml`, `hosts/vars.yml` | No secrets, only non-sensitive vars |
| `hosts/<host>/vars.yml` | No secrets |
| `scripts/*.py` | Input sanitisation, no hardcoded credentials |
| `.env` files (if any) | Must not contain real values |
| `.gitignore` | Ensure `*.env` and runtime data are excluded; `secrets/` is tracked, and encrypted |

---

## Falsify before you flag

Historically ~half of first-pass candidates here are false positives, so try to **disprove** each
finding before reporting it (and re-check each dismissal the same way):

- **Cite-or-drop.** Every finding cites the specific `file:line` that makes it true; every dismissal
  cites the `file:line` of the defense that makes it safe. "Probably fine" / "likely handled upstream"
  is not a verdict — go read the code.
- **Comment skepticism.** A code comment, a reassuring name (`sanitize`, `*_valid`), a `# intentional`,
  or "the gateway/Traefik/Authelia handles it" NEVER satisfies a check on its own — verify the behavior
  in the actual code. In particular, a defense that runs at the edge/proxy *before* the handler (Traefik
  middleware, CrowdSec, forward-auth) does not clear a sink-level finding unless you confirm the path
  can't skip it — a port bound to `0.0.0.0`, an internal/container-network caller, or a `.local`/LAN
  route that bypasses the proxy. Most misfires here trace to trusting prose over code.
- **Check every writer/caller.** Before calling a value "server-controlled" or a sink "unreachable",
  grep ALL writers of that value / callers of that sink — one safe path does not clear the others.
- **Check git history before flagging, where your tools allow.** A finding already fixed in a later
  commit, or reverted on purpose with the reason in the message, is not live; cite the commit. With
  no shell, name the lines whose history the operator should check.
- **Don't merge distinct issues.** Findings that differ in file, parameter, or fix are separate, even
  at the same service.
- **State what the evidence does NOT establish.** A confirmed finding still has bounds — the
  preconditions the exploit needs (LAN-only, prior container compromise, a specific auth state). Name
  them in the `Bounds:` line; an unbounded claim is easy to over-rate. Bounding a finding is not
  softening it — it's the difference between a calibrated severity and an inflated one.

---

## Reporting Format

Each finding should include:

```
[SEVERITY] Short title
File: path/to/file.yml (line N)
Issue: What the problem is.
Risk: What an attacker could do if exploited.
Bounds: What the evidence does NOT establish — the preconditions the risk needs (e.g. "only from the
        LAN", "requires the container already compromised", "not reachable while Traefik fronts it").
Fix: Specific remediation step.
```

The `Bounds:` line keeps severity honest: a finding that needs a precondition the setup doesn't grant
is not the same as one exploitable from the open internet, and stating the bound stops a
plausible-but-narrow issue from being over-rated. If a risk truly has no precondition, say so.

Group findings by severity (Critical → High → Medium → Low). End the report with a summary count per severity level.
