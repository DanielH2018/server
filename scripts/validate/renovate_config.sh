#!/usr/bin/env bash
# Install a Renovate at least a day old and run the checks named.
#
# Usage: renovate_config.sh [validate] [extract]   (both when none is named)
#
#   validate  renovate-config-validator --strict over renovate.json.
#   extract   `renovate --platform=local --dry-run=extract`, whose report
#             scripts/validate/renovate_extract.py checks against renovate_expected_deps.tsv.
#             renovate.json is read as the repository's config, the way the hosted app reads
#             it. Passing it as RENOVATE_CONFIG_FILE as well would merge it twice and report
#             every custom manager's deps twice.
#
# Run it from the repository root.
#
# WHY ONLY A DAY-OLD RELEASE INSTALLS. Renovate publishes to npm roughly eight times a day, and
# for a while after a publish `latest`, of Renovate or of one of its dependencies, can name a
# version npm cannot serve yet (ETARGET, or a 404 on the tarball). `--min-release-age=1` makes
# npm resolve only versions published at least one day ago, for Renovate and every dependency.
# A dependency published seconds after its Renovate is refused until it is a day old as well, so
# a failed install is tried again twice, a minute apart.
#
# WHY AN UNSUPPORTED NODE IS NAMED. Renovate refuses a Node outside its `engines.node` range, and
# that range moves with `latest`. `--engine-strict` makes npm refuse the install, and npm's
# EBADENGINE error names the required and the actual Node.
#
# WHY `renovate@latest` AND NOT A PIN. The validator must match the hosted Mend app that
# actually consumes the config, which tracks latest; the reasoning is on the `renovate-config`
# job in .github/workflows/ci.yml. Pinning here would silently defeat that canary. A new Renovate
# that rejects the config is seen here one day late.
#
# Both the PR-scoped job in ci.yml and the daily canary in renovate-config-canary.yml run
# this script, so the semantics cannot drift between them.
set -euo pipefail

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"
  exit 0
fi

tmp="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
prefix="$tmp/renovate-config-validator"
checks=("$@")
if [ "${#checks[@]}" -eq 0 ]; then
  checks=(validate extract)
fi
for check in "${checks[@]}"; do
  case "$check" in
    validate | extract) ;;
    *)
      echo "renovate_config.sh: unknown check '$check'; expected validate or extract" >&2
      exit 64
      ;;
  esac
done

mkdir -p "$tmp"
install_log="$tmp/renovate-install.log"
for pause in 60 60 ""; do
  if npm install --prefix "$prefix" --engine-strict --min-release-age=1 --no-save \
    --no-package-lock --no-audit --no-fund renovate@latest >"$install_log" 2>&1; then
    break
  fi
  cat "$install_log" >&2
  if grep -q EBADENGINE "$install_log"; then
    echo "::error::renovate@latest does not support Node $(node --version); npm's 'Required'" \
      "line above names the Node it needs. With fnm, run:" \
      "fnm exec --using=<version> -- scripts/validate/renovate_config.sh ${checks[*]}" >&2
    exit 1
  fi
  if [ -z "$pause" ]; then
    echo "::error::renovate@latest did not install in three tries" >&2
    exit 1
  fi
  echo "renovate@latest did not install; trying again in ${pause}s" >&2
  sleep "$pause"
done
cat "$install_log"

status=0
for check in "${checks[@]}"; do
  if [ "$check" = validate ]; then
    "$prefix/node_modules/.bin/renovate-config-validator" --strict renovate.json || status=$?
  else
    report="$tmp/renovate-extract.json"
    if LOG_LEVEL=warn "$prefix/node_modules/.bin/renovate" --platform=local --dry-run=extract \
      --report-type=file --report-path="$report"; then
      uv run python scripts/validate/renovate_extract.py check "$report" || status=$?
    else
      status=$?
    fi
  fi
done
exit "$status"
