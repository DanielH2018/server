#!/usr/bin/env bash
# Launch @playwright/mcp against this homelab's LAN routes.
#
# Registered as an MCP server, so Claude gets browser tools (navigate, click, type,
# accessibility snapshot) pointed at `<svc>.local.<domain>`. Three things have to be true
# before that works on this host, and this wrapper supplies all three:
#
#   1. DNS. This host's resolver bypasses the LAN DNS, so `.local.<domain>` does not
#      resolve to the cluster edge from a shell here — the same trap lib/observability.py documents
#      and works around with `curl --resolve`. Chromium's equivalent is
#      --host-resolver-rules, which only reaches it through a config file's launchOptions.
#   2. Auth. Every `*.local.<domain>` route is Authelia one_factor; the browser context
#      loads the session cookie ui_login.py mints. A session logs in as `claude-agent`
#      from SOPS, or, for the UNIX user `claude`, which has no age key, as `claude-unix`
#      from ~/.config/homelab-ui/credentials.json (see ui_login.py).
#   3. The domain, the ingress VIP and the session-state path are looked up at launch, so
#      neither of the above can be written into ~/.claude.json. The config is generated at
#      launch into a 0600 file instead.
#
# The browser is Google Chrome from apt, with its sandbox on. Ubuntu grants the sandbox to
# /opt/google/chrome/chrome alone, so the Chromium that playwright downloads could only run without
# one. A host without Chrome gets no server: docs/claude/claude-tooling.md, *Google Chrome on
# daniel-box*, has the install.
#
# Node comes from fnm's `default` alias rather than $PATH: a Claude session inherits an
# ephemeral /run/user/1000/fnm_multishells/<pid>_<ts> path that dies with the shell that
# made it, and an MCP server outlives that.

set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"
  exit 0
fi

NODE_BIN="${NODE_BIN:-$HOME/.local/share/fnm/aliases/default/bin}"
CHROME="${CHROME:-/opt/google/chrome/chrome}"
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp}/claude-ui-mcp"
CONFIG_PATH="$RUNTIME_DIR/playwright-mcp.json"

# `--two-factor` is opt-in per launch, never a fallback: code-server, n8n and longhorn are a shell,
# arbitrary workflows and volume deletion.
TIER_ARGS=()
if [[ "${1:-}" == "--two-factor" ]]; then
  TIER_ARGS=(--two-factor)
  CONFIG_PATH="$RUNTIME_DIR/playwright-mcp-2fa.json"
  shift
fi

export PATH="$NODE_BIN:$PATH"

if [[ ! -x "$CHROME" ]]; then
  echo "no Google Chrome at $CHROME: sudo apt-get install --no-install-recommends google-chrome-stable" >&2
  exit 1
fi

if ! uv --directory "$REPO_ROOT" run python scripts/diagnostics/ui_login.py --check "${TIER_ARGS[@]}" >/dev/null 2>&1; then
  # Only on a failed check: Authelia accepts a TOTP code once, so a mint on every launch would
  # fail the second of two launches inside 30 seconds.
  uv --directory "$REPO_ROOT" run python scripts/diagnostics/ui_login.py "${TIER_ARGS[@]}" >&2
fi

STATE_PATH="$(uv --directory "$REPO_ROOT" run python scripts/diagnostics/ui_login.py --path "${TIER_ARGS[@]}")"
DOMAIN="$(uv --directory "$REPO_ROOT" run python scripts/diagnostics/ui_login.py --domain)"
VIP="$(awk -F': *' '/^k3s_metallb_ingress_vip:/ {print $2; exit}' \
  "$REPO_ROOT/k8s/vars.yml")"

if [[ -z "$DOMAIN" || -z "$VIP" ]]; then
  echo "could not resolve domain or MetalLB ingress VIP" >&2
  exit 1
fi

# Mode set separately from -p, which applies -m only to the deepest directory (SC2174).
mkdir -p "$RUNTIME_DIR"
chmod 700 "$RUNTIME_DIR"

# 0600 before any content: the file names the session-state file that holds the login cookie.
umask 077
cat >"$CONFIG_PATH" <<EOF
{
  "browser": {
    "browserName": "chromium",
    "isolated": true,
    "launchOptions": {
      "headless": true,
      "executablePath": "$CHROME",
      "chromiumSandbox": true,
      "args": [
        "--host-resolver-rules=MAP *.local.$DOMAIN $VIP",
        "--disable-http2"
      ]
    },
    "contextOptions": {
      "storageState": "$STATE_PATH",
      "ignoreHTTPSErrors": false
    }
  }
}
EOF

# `--disable-http2` is load-bearing: every `*.local.<domain>` shares one address and certificate, so
# Chromium coalesces connections and Traefik answers a page's own XHRs with 421.

# Output defaults to `.playwright-mcp/` in the CURRENT directory, which would litter the launch
# tree; `.gitignore` hides it from `git status`.
exec playwright-mcp --config "$CONFIG_PATH" --output-dir "$RUNTIME_DIR/output" "$@"
