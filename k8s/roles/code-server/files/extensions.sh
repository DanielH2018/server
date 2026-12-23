#!/bin/bash
# Install proprietary extensions (downloaded at image build time) into the
# user config volume on each container start.
#
# Usage: extensions.sh (no arguments)
# Runs as /custom-cont-init.d/10-extensions.sh in the code-server image, on every start of the
# container. It deletes each *.vsctmp folder in /config/extensions, uninstalls each id in
# RETIRED_EXTS, then installs each /opt/vsix/<publisher>.<name>@<version>.vsix whose id and
# version /config/extensions does not already hold. Last, it gives everything in that folder the
# folder's own owner. It exits 1 when an install fails; a failed delete or chown only prints a
# line. CODE_SERVER, VSIX_DIR and EXTENSIONS_DIR override the CLI path, the VSIX directory and
# the extensions folder, for tests.

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

# --extensions-dir is NOT optional. The server is launched by the image's own run script with
# `--extensions-dir /config/extensions`; this CLI invocation inherits none of those arguments,
# so without the flag it installs into code-server's DEFAULT directory instead —
# /config/.local/share/code-server/extensions, which the running server never reads. Every
# image rebuild fetches the current version of each extension, and nothing removes the
# previous ones, so that directory grows without bound.
EXTENSIONS_DIR="${EXTENSIONS_DIR:-/config/extensions}"
CODE_SERVER="${CODE_SERVER:-/app/code-server/bin/code-server}"
VSIX_DIR="${VSIX_DIR:-/opt/vsix}"

# The editor renames a replaced version to *.vsctmp before it deletes it. Remove nothing else:
# extensions installed from the UI share the folder.
rm -rf -- "${EXTENSIONS_DIR}"/*.vsctmp \
    || echo "Could not delete every leftover .vsctmp folder in ${EXTENSIONS_DIR}"

# An extension dropped from the image stays on the config volume and runs against a toolchain the
# image dropped.
# An explicit list, NOT "remove anything not in /opt/vsix": UI-installed extensions share the
# directory.
RETIRED_EXTS="
    james-yu.latex-workshop
    tomoki1207.pdf
    astral-sh.ty
"

for ext in $RETIRED_EXTS; do
    echo "Removing retired extension: ${ext}"
    "${CODE_SERVER}" --extensions-dir "${EXTENSIONS_DIR}" --uninstall-extension "${ext}" || true
done

# code-server exits non-zero when reinstalling a held version, so an unchanged VSIX is skipped.
# Each file name is the `<id>@<version>` line --show-versions prints; ids are case-insensitive.
installed="$("${CODE_SERVER}" --extensions-dir "${EXTENSIONS_DIR}" --list-extensions --show-versions)"

failed=0
for vsix in "${VSIX_DIR}"/*.vsix; do
    pinned="$(basename "${vsix}" .vsix)"
    if grep -qFxi -- "${pinned}" <<<"${installed}"; then
        echo "Already installed: ${pinned}"
        continue
    fi
    echo "Installing extension: ${vsix}"
    "${CODE_SERVER}" --extensions-dir "${EXTENSIONS_DIR}" --install-extension "${vsix}" || failed=1
done

# This script runs as root and the editor does not, so the editor could not delete a root-owned
# version when it replaces one.
chown -R --reference="${EXTENSIONS_DIR}" -- "${EXTENSIONS_DIR}" \
    || echo "Could not change the owner of every file in ${EXTENSIONS_DIR}"
exit "${failed}"
