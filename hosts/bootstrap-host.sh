#!/bin/sh
# bootstrap-host.sh: put a host on the homelab apt repository, install its packages, and run the
# one-time host steps. The step numbers are the ones the runbooks and component docs cite.
#
# Usage, as root, with homelab-archive-keyring.gpg beside this script:
#   ./bootstrap-host.sh <hostname> [--until <step>] [--local-build <clone>] [--offline <kit-dir>] [--tools-seed <dir>] [--rebaseline]
#   ./bootstrap-host.sh --help        print this header and exit
#
# Steps, in order. Each is idempotent, and --until <step> stops after one so a runbook can
# restore data before step 5 starts a service:
#   1  refuse a hostname other than <hostname>, or a host this script does not know, and warn
#      about a volume group with more than 10G unallocated
#   2  install the keyring once it carries the pinned key and nothing else, then homelab.sources
#      (--local-build installs the keyring only, because no repository is running yet)
#   3  install age when age-keygen is missing, create /etc/homelab/age.key when missing, and print
#      its public key
#   4  the one-time host steps: the Pi's swap file, its debloat purge, its rsyslog and wpa_supplicant
#      masks and the removal of rsyslog's text logs; the snapd and crash-dump package purge on
#      daniel-box and daniel-server; on every
#      host, the networkd-dispatcher mask, the ssh-users group and the sys user's membership; on a
#      cluster node, the k3s binary, with its unit neither enabled nor started, because the operator
#      starts it after the restores.
#      daniel-server's one LVM volume comes from the Ubuntu installer, not from this script
#   5  create the users homelab-<hostname> declares in sysusers.d, then install homelab-tools,
#      homelab-updater and homelab-<hostname>, then systemd-sysusers and systemd-tmpfiles --create
#      (--local-build builds the three .deb files from the clone, then installs them)
#   6  the Pi, daniel-box and daniel-server: stop and disable systemd-resolved
#   7  where the package ships the integrity scans: the first rkhunter and AIDE baselines, and
#      the mask on the aide package's dailyaidecheck.timer. A missing database on a host whose
#      logs show it had one is refused; --rebaseline writes a new one after the operator looks.
#      A first init this script started and did not finish leaves a marker, and a rerun resumes it
#
# --local-build <clone> is daniel-box's way in, because it serves the repository it would
# install from. The script reads the clone with `git archive`, so it writes nothing under the
# clone's working tree. Everything else goes under one mktemp directory. HEAD must be on
# origin/master's first-parent chain with a green CI verdict (hosts/lib/bootstrap_anchor.py).
# --offline <kit-dir> reads every fetch from the break-glass kit (docs/recovery/break-glass.md, item 8),
# checks each file against the pin the download path checks, and makes neither GitHub read. Before
# step 1 it refuses a kit whose stamp is missing, empty or differs from the script's pins and, with
# --local-build, the clone's uv.lock, homelab-tools pins and host_python_version, naming each
# entry that moved.
# Ubuntu's archive stays a requirement, for age in step 3 and for the packages' Depends in step 5.
# --tools-seed <dir> reads each pinned file <dir>/<sha256> holds instead of downloading it, and
# downloads the rest. Each file is still checked against its pin. A seed that holds the k3s binary
# stands in for install.sh's download, checked against the seed's own sha256sum-<arch>.txt as the
# kit's is. CI's bootstrap cases pass it.
#
# Before its first install the script waits for cloud-init and for Ubuntu's own update jobs to end.
#
# daniel-server and daniel-pi5 join the cluster as agents of daniel-box. A run that reaches step 4
# needs the join token while the pinned k3s is not installed: it reads K3S_TOKEN from the
# environment (sudo --preserve-env) or asks for it on a terminal. The script never prints or traces
# the token.
#
# Exit codes: 0 done; 1 a step failed, with the reason on stderr; 64 usage.
#
# The script runs on a host before anything homelab is installed, so it carries what it needs:
# the repository's address, not a name, because the LAN's DNS runs in the cluster; the archive
# key's fingerprint; and the pins of the tools it fetches. tests/repo/
# test_lan_facts_have_one_source.py holds the URL equal to daniel-box's server_ip and the
# fingerprint equal to hosts/keys/'s keyring. hosts/lib/tests/bootstrap/test_bootstrap_host_pins.py holds
# the nfpm, uv and k3s pins equal to their sources.
#
# HOMELAB_ROOT prefixes every path the script writes. Only the tests in hosts/lib/tests/ set it.

set -eu

for arg in "$@"; do
    case "$arg" in
        -h | --help)
            awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"
            exit 0
            ;;
    esac
done

REPO_URL=http://10.0.0.215:8791
ARCHIVE_FINGERPRINT=83B57416B342DDE1CBA0752D435D139ADFD6F016
AGE_KEY=/etc/homelab/age.key
HOSTS="daniel-box daniel-server daniel-pi0 daniel-pi5"
GITHUB_REPO=DanielH2018/server
# sys_user in estate/vars.yml, and pi_swapfile_path and pi_swapfile_size in hosts/daniel-pi0/vars.yml
# (hosts/lib/tests/bootstrap/test_bootstrap_host_pins.py).
SYS_USER=ubuntu
PI_SWAPFILE=/swapfile
PI_SWAPFILE_SIZE=1G

# The k3s pin equals `k3s_version`, `k3s_install_script_url` and `k3s_install_script_sha256` in
# k8s/roles/system-upgrade/defaults/main.yml, so a rebuilt node never installs an older
# k3s than the SUC Plans target. Renovate bumps both files in one PR.
# renovate: datasource=github-releases depName=k3s-io/k3s
K3S_VERSION=v1.37.4+k3s1
K3S_INSTALL_URL=https://raw.githubusercontent.com/k3s-io/k3s/v1.37.4+k3s1/install.sh
K3S_INSTALL_SHA256=ed01f89fd977bf20ac1516bbebf8370bf3ddbaa55dac8aba610956a4c78cc00b

# The nfpm and uv pins are the blocks of hosts/packages/homelab-tools/package.yml, byte for byte,
# so the Renovate manager that bumps one copy bumps both. `--local-build` needs them before any
# package exists.
PINS=$(
    cat << 'EOF'
  nfpm:
    amd64:
      # renovate: datasource=github-release-attachments depName=goreleaser/nfpm
      version: v2.49.2
      sha256: 494554fc9105c0bcea5c5e8e6cb9b4ac155ff5b22f27501c9e9e8d8803ca1c15
      url: https://github.com/goreleaser/nfpm/releases/download/{version}/nfpm_{bare}_Linux_x86_64.tar.gz
      member: nfpm
    arm64:
      # renovate: datasource=github-release-attachments depName=goreleaser/nfpm
      version: v2.49.2
      sha256: c8fbda66464c76d0dff238ac6edbca5d818c14b333a10611f7dd9a492b7cefde
      url: https://github.com/goreleaser/nfpm/releases/download/{version}/nfpm_{bare}_Linux_arm64.tar.gz
      member: nfpm
  uv:
    amd64:
      # renovate: datasource=github-release-attachments depName=astral-sh/uv
      version: 0.14.0
      sha256: 5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9
      url: https://github.com/astral-sh/uv/releases/download/{version}/uv-x86_64-unknown-linux-gnu.tar.gz
      member: uv-x86_64-unknown-linux-gnu/uv
    arm64:
      # renovate: datasource=github-release-attachments depName=astral-sh/uv
      version: 0.14.0
      sha256: 8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef
      url: https://github.com/astral-sh/uv/releases/download/{version}/uv-aarch64-unknown-linux-gnu.tar.gz
      member: uv-aarch64-unknown-linux-gnu/uv
EOF
)

# The kit's stamp file and the command that stocks a kit. scripts/validate/bootstrap_kit.py reads
# both from here, and writes the stamp as one `<key> <value>` line per pin the kit holds a copy of.
KIT_STAMP="kit-stamp"
KIT_REFRESH="uv run python scripts/validate/bootstrap_kit.py stock <new-kit-dir>"

ROOT=${HOMELAB_ROOT:-}
KEYRING=/usr/share/keyrings/homelab-archive-keyring.gpg
SOURCES=/etc/apt/sources.list.d/homelab.sources
K3S_BIN=/usr/local/bin/k3s
RETRY_ATTEMPTS=13
RETRY_DELAY=30
# Bounds the whole transfer; --retry repeats a timed-out request, so a stall takes ~110 min to die.
FETCH_MAX_TIME=120
# install.sh's own curl has no limit. The k3s binary is 82 MB, which needs 140 KB/s to finish in time.
K3S_INSTALLER_MAX_TIME=600
APT_LOCK_TIMEOUT=3600
SYSTEMD_DIR=/etc/systemd/system
# List-Cleanup=0 keeps the other sources' lists; the update reads the homelab source alone.
HOMELAB_APT="-o Dir::Etc::sourcelist=sources.list.d/homelab.sources -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0"

DEBIAN_FRONTEND=noninteractive
export DEBIAN_FRONTEND

CLEAN=""
cleanup() {
    # shellcheck disable=SC2086
    [ -z "$CLEAN" ] || rm -rf $CLEAN
}
trap cleanup EXIT

die() {
    echo "bootstrap-host: $*" >&2
    exit 1
}

phase() {
    phase_end=$(date +%s)
    echo "bootstrap-host: $1 took $((phase_end - phase_start))s" >&2
    phase_start=$phase_end
}

usage() {
    echo "usage: $0 <hostname> [--until <step>] [--local-build <clone>] [--offline <kit-dir>] [--tools-seed <dir>] [--rebaseline]" >&2
    exit 64
}

# Validate every argument and every precondition before step 1 writes anything.
host=""
until_step=7
clone=""
kit=""
tools_seed=""
rebaseline=no
while [ $# -gt 0 ]; do
    case "$1" in
        --until)
            [ $# -ge 2 ] || usage
            until_step=$2
            shift 2
            ;;
        --local-build)
            [ $# -ge 2 ] || usage
            clone=$2
            shift 2
            ;;
        --offline)
            [ $# -ge 2 ] || usage
            kit=$2
            shift 2
            ;;
        --tools-seed)
            [ $# -ge 2 ] || usage
            tools_seed=$2
            shift 2
            ;;
        --rebaseline)
            rebaseline=yes
            shift
            ;;
        -*) usage ;;
        *)
            [ -z "$host" ] || usage
            host=$1
            shift
            ;;
    esac
done
[ -n "$host" ] || usage
case "$until_step" in
    1 | 2 | 3 | 4 | 5 | 6 | 7) ;;
    *) usage ;;
esac

known=no
for candidate in $HOSTS; do
    [ "$candidate" != "$host" ] || known=yes
done
[ "$known" = yes ] || die "$host is not a host this script knows: $HOSTS"

# Step 1: refuse a host other than the one named, whose package would refuse it anyway.
actual=$(hostname)
[ "$actual" = "$host" ] || die "this host is $actual, not $host"

# The k3s mode follows the host, never K3S_URL.
case "$host" in
    daniel-box) k3s_mode=server k3s_unit=k3s.service k3s_other=k3s-agent.service ;;
    daniel-server | daniel-pi5) k3s_mode=agent k3s_unit=k3s-agent.service k3s_other=k3s.service ;;
    *) k3s_mode="" k3s_unit="" k3s_other="" ;;
esac
k3s_installed() {
    [ -x "$ROOT$K3S_BIN" ] && [ -e "$ROOT$SYSTEMD_DIR/$k3s_unit" ] &&
        "$ROOT$K3S_BIN" --version 2> /dev/null | grep -qF "$K3S_VERSION"
}

if [ "$k3s_mode" = agent ] && [ "$until_step" -ge 4 ] && ! k3s_installed; then
    if [ -z "${K3S_TOKEN:-}" ] && [ -t 0 ]; then
        printf 'The cluster join token (not shown): ' >&2
        trap 'stty echo; exit 130' INT
        stty -echo
        read -r K3S_TOKEN || true
        stty echo
        trap - INT
        echo >&2
    fi
    [ -n "${K3S_TOKEN:-}" ] || die "$host joins the cluster as an agent: K3S_TOKEN is not set"
fi
if [ -n "$clone" ]; then
    [ -d "$clone/.git" ] || [ -f "$clone/.git" ] || die "--local-build: $clone is not a git clone"
fi

arch=$(dpkg --print-architecture)
case "$arch" in
    amd64 | arm64) ;;
    *) die "no pin for architecture $arch" ;;
esac

# pin <tool> <arch> <key>: one field of a PINS block.
pin() {
    printf '%s\n' "$PINS" | awk -v t="$1" -v a="$2" -v k="$3" '
        /^  [a-z0-9]+:$/ { tool = $1; sub(":", "", tool); next }
        /^    [a-z0-9]+:$/ { cur = $1; sub(":", "", cur); next }
        tool == t && cur == a && $1 == k ":" { print $2; exit }'
}

# pin_url <tool>: the pinned URL with {version} and {bare} filled in.
pin_url() {
    version=$(pin "$1" "$arch" version)
    bare=${version#v}
    pin "$1" "$arch" url | sed -e "s/{version}/$version/g" -e "s/{bare}/$bare/g"
}

sha_of() {
    sha256sum "$1" | awk '{ print $1 }'
}

# kit_stamp_moved: each key of the kit's stamp whose value differs from this run's pins, the
# clone's uv.lock, its host_python_version and the homelab-tools pins its tools-cache holds: every
# line under a top-level `tools` or `tools_on` key of homelab-tools' package.yml. A key the stamp
# lacks counts as moved. The stamp must not be empty, or awk would read stdin as the stamp.
kit_stamp_moved() {
    {
        echo "k3s_version $K3S_VERSION"
        echo "install.sh $K3S_INSTALL_SHA256"
        for tool in nfpm uv; do
            url=$(pin_url "$tool")
            echo "${url##*/} $(pin "$tool" "$arch" sha256)"
        done
        if [ -n "$clone" ]; then
            echo "uv.lock $(git -C "$clone" show HEAD:uv.lock | sha256sum | awk '{ print $1 }')"
            echo "host_python_version $(git -C "$clone" show HEAD:estate/vars.yml |
                sed -n 's/^host_python_version: "\(.*\)"$/\1/p')"
            echo "homelab-tools $(git -C "$clone" show HEAD:hosts/packages/homelab-tools/package.yml |
                awk '/^[^ #]/ { keep = ($0 ~ /^tools(_on)?:/) } keep' | sha256sum | awk '{ print $1 }')"
        fi
    } | awk 'NR == FNR { if ($1 !~ /^#/) stamped[$1] = $2; next }
             stamped[$1] != $2 { printf "%s%s", sep, $1; sep = ", " }' "$kit/$KIT_STAMP" -
}

if [ -n "$kit" ]; then
    [ -d "$kit" ] || die "--offline: $kit is not a directory"
    [ -s "$kit/$KIT_STAMP" ] ||
        die "the offline kit has no $KIT_STAMP, or an empty one. Stock a new kit with \`$KIT_REFRESH\`"
    moved=$(kit_stamp_moved)
    stocked=$(awk '$1 == "commit" { print $2 }' "$kit/$KIT_STAMP")
    [ -z "$moved" ] ||
        die "the offline kit's $KIT_STAMP differs from this run at $moved. Stock a new kit with \`$KIT_REFRESH\`, or build from the commit the kit was stocked from: ${stocked:-unrecorded}"
fi
if [ -n "$tools_seed" ]; then
    [ -d "$tools_seed" ] || die "--tools-seed: $tools_seed is not a directory"
fi

vgs --noheadings --nosuffix --units g -o vg_name,vg_free 2> /dev/null |
    awk 'NF == 2 && $2 + 0 > 10 {
        print "bootstrap-host: warning: volume group " $1 " has " $2 "G unallocated, so" \
            " the root LV is probably still at the installer default. Extend it with" \
            " lvextend -r -l +100%FREE, as docs/deploy/host-packages.md, Preparing the installer" \
            " on either node, says"
    }' >&2 || true

# Step 1 is the hostname check and the volume-group warning above; --until 1 stops here.
stop_after() {
    if [ "$until_step" -le "$1" ]; then
        echo "bootstrap-host: stopped after step $1 (--until $until_step)"
        exit 0
    fi
}
stop_after 1

# Step 2: install the keyring once it carries the pinned key and nothing else, then the source.
keyring=$(dirname "$0")/homelab-archive-keyring.gpg
[ -r "$keyring" ] || die "cannot read $keyring"
gnupg_home=$(mktemp -d)
CLEAN="$gnupg_home"
# A keyring gpg cannot read yields no fingerprint, which the comparison below refuses.
fingerprints=$(gpg --homedir "$gnupg_home" --batch --with-colons --show-keys "$keyring" |
    awk -F: '$1 == "pub" { want = 1; next }
             $1 == "fpr" && want { print toupper($10); want = 0 }
             $1 == "sub" { want = 0 }')
[ "$fingerprints" = "$ARCHIVE_FINGERPRINT" ] ||
    die "$keyring holds [$fingerprints], not the archive key $ARCHIVE_FINGERPRINT"
install -D -m 0644 "$keyring" "$ROOT$KEYRING"
# The local build installs homelab-updater, which ships homelab.sources, so it writes none.
if [ -z "$clone" ]; then
    mkdir -p "$(dirname "$ROOT$SOURCES")"
    cat > "$ROOT$SOURCES.tmp" << EOF
# Written by bootstrap-host.sh. homelab-updater ships this file, and dpkg takes it over.
Types: deb
URIs: $REPO_URL
Suites: homelab
Components: main
Signed-By: $KEYRING
EOF
    chmod 0644 "$ROOT$SOURCES.tmp"
    mv "$ROOT$SOURCES.tmp" "$ROOT$SOURCES"
fi
stop_after 2

# On a new disk cloud-init and Ubuntu's first updates hold apt's locks for minutes. The timers keep
# running, because a rerun on a live host must not stop its security updates.
if command -v cloud-init > /dev/null; then
    echo "bootstrap-host: waiting for cloud-init"
    cloud-init status --wait > /dev/null 2>&1 || true
fi
for unit in apt-daily.service apt-daily-upgrade.service; do
    [ "$(systemctl show -p ActiveState --value "$unit" 2> /dev/null)" = activating ] || continue
    echo "bootstrap-host: waiting for $unit"
    while [ "$(systemctl show -p ActiveState --value "$unit" 2> /dev/null)" = activating ]; do
        sleep 5
    done
done
# Covers a job that starts later. Every apt-get below reads this file.
APT_CONFIG=$(mktemp)
export APT_CONFIG
CLEAN="$CLEAN $APT_CONFIG"
echo "DPkg::Lock::Timeout \"$APT_LOCK_TIMEOUT\";" > "$APT_CONFIG"

update_all_sources() {
    update_dir=/etc/apt/sources.list.d
    if [ -n "$kit" ]; then
        update_dir=$(mktemp -d)
        CLEAN="$CLEAN $update_dir"
        for source in "$ROOT"/etc/apt/sources.list.d/*; do
            [ -e "$source" ] || continue
            case "${source##*/}" in
                *github-cli* | *google-chrome*) ;;
                *) cp "$source" "$update_dir/" ;;
            esac
        done
    fi
    apt-get update -o "Dir::Etc::sourceparts=$update_dir"
}

# age is installed first because homelab-<hostname>'s Depends on it comes too late at step 5.
# The key is written under a temporary name and renamed, so a failed age-keygen leaves no partial
# key.
if ! command -v age-keygen > /dev/null; then
    apt-get install -y --no-install-recommends age ||
        { update_all_sources && apt-get install -y --no-install-recommends age; } ||
        die "cannot install age, whose age-keygen creates and reads $AGE_KEY"
    command -v age-keygen > /dev/null || die "the age package installed no age-keygen"
    echo "bootstrap-host: installed age"
fi
if [ ! -s "$ROOT$AGE_KEY" ]; then
    install -d -m 0755 "$(dirname "$ROOT$AGE_KEY")"
    rm -f "$ROOT$AGE_KEY.tmp"
    (
        umask 077
        age-keygen -o "$ROOT$AGE_KEY.tmp" > /dev/null 2>&1
    ) || die "age-keygen failed to create $AGE_KEY"
    mv "$ROOT$AGE_KEY.tmp" "$ROOT$AGE_KEY"
fi
chmod 0600 "$ROOT$AGE_KEY"
public=$(age-keygen -y "$ROOT$AGE_KEY") || die "cannot read a public key from $AGE_KEY"
echo "bootstrap-host: age public key for $host: $public"
stop_after 3

# Helpers for steps 4 and 5

# A release outage outlasts curl's own --retry, whose backoff totals 7 seconds.
retry() {
    what=$1
    shift
    attempt=1
    until "$@"; do
        [ "$attempt" -lt "$RETRY_ATTEMPTS" ] || return 1
        echo "bootstrap-host: $what failed on attempt $attempt of $RETRY_ATTEMPTS, so it runs again in ${RETRY_DELAY}s"
        attempt=$((attempt + 1))
        sleep "$RETRY_DELAY"
    done
}

# fetch <url> <sha256> <dest>: download, or copy from the kit or the seed, then check the pin.
fetch() {
    name=${1##*/}
    if [ -n "$kit" ]; then
        [ -f "$kit/$name" ] || die "the offline kit has no $name"
        cp "$kit/$name" "$3"
    elif [ -n "$tools_seed" ] && [ -f "$tools_seed/$2" ]; then
        cp "$tools_seed/$2" "$3"
    else
        retry "the fetch of $name" curl -fsSL --retry 3 --max-time "$FETCH_MAX_TIME" -o "$3" "$1" || die "cannot fetch $1"
    fi
    [ "$(sha_of "$3")" = "$2" ] || die "$name does not match its pinned sha256 $2"
}

# install.sh fetches the binary from GitHub unless one is placed first.
place_k3s() {
    k3s_sums=sha256sum-$arch.txt
    [ -f "$1/$k3s_file" ] || die "$2 has no $k3s_file"
    [ -f "$1/$k3s_sums" ] || die "$2 has no $k3s_sums"
    want=$(awk -v f="$k3s_file" '$2 == f { print $1 }' "$1/$k3s_sums")
    [ -n "$want" ] || die "$k3s_sums lists no $k3s_file"
    [ "$(sha_of "$1/$k3s_file")" = "$want" ] || die "$k3s_file does not match $k3s_sums"
    install -D -m 0755 "$1/$k3s_file" "$ROOT$K3S_BIN"
}

# Runs under retry on an online build: uv can download the interpreter from the release host.
build_repo_venv() {
    # shellcheck disable=SC2086
    (cd "$work/tree" && $uv_run python --version)
}

# The token reaches the installer on an agent only, and is never printed.
run_k3s_installer() {
    if [ "$k3s_mode" = server ]; then
        env -u K3S_URL -u K3S_TOKEN \
            INSTALL_K3S_VERSION="$K3S_VERSION" INSTALL_K3S_EXEC=server \
            INSTALL_K3S_SKIP_ENABLE=true INSTALL_K3S_SKIP_START=true \
            INSTALL_K3S_SKIP_DOWNLOAD="$skip_download" \
            timeout "$K3S_INSTALLER_MAX_TIME" sh "$k3s_tmp/install.sh"
    else
        k3s_server=${REPO_URL#http://}
        K3S_URL="https://${k3s_server%:*}:6443" K3S_TOKEN="$K3S_TOKEN" \
            INSTALL_K3S_VERSION="$K3S_VERSION" INSTALL_K3S_EXEC=agent \
            INSTALL_K3S_SKIP_ENABLE=true INSTALL_K3S_SKIP_START=true \
            INSTALL_K3S_SKIP_DOWNLOAD="$skip_download" \
            timeout "$K3S_INSTALLER_MAX_TIME" sh "$k3s_tmp/install.sh"
    fi
}

# Disable first, because a mask leaves the unit's Alias= and WantedBy= links in place.
# Mask before stop, so an activating socket cannot start the unit again.
mask_unit() {
    if [ "$(systemctl is-enabled "$1" 2> /dev/null)" = enabled ]; then
        systemctl disable "$1" || die "cannot disable $1"
    fi
    if [ "$(systemctl is-enabled "$1" 2> /dev/null)" != masked ]; then
        systemctl mask "$1" || die "cannot mask $1"
        echo "bootstrap-host: masked $1"
    fi
    if systemctl is-active --quiet "$1"; then
        systemctl stop "$1" || die "cannot stop $1"
    fi
}

# Purges each named package that is installed, with the dependencies only it needed, and leaves
# their names in $purged.
purge_installed() {
    purged=""
    for package in "$@"; do
        if dpkg-query -W -f='${Status}' "$package" 2> /dev/null | grep -q 'install ok installed'; then
            purged="$purged $package"
        fi
    done
    [ -n "$purged" ] || return 0
    # shellcheck disable=SC2086
    apt-get purge -y --autoremove $purged || die "apt-get purge$purged failed"
    echo "bootstrap-host: purged$purged"
}

# Step 4: the one-time host steps, each behind a guard that reads the state first.
if [ "$host" = daniel-pi0 ]; then
    # Heavy apt OOM-kills dpkg on the 512 MB board without disk-backed swap; this precedes the
    # purge.
    if [ ! -e "$ROOT$PI_SWAPFILE" ]; then
        rm -f "$ROOT$PI_SWAPFILE.tmp"
        fallocate -l "$PI_SWAPFILE_SIZE" "$ROOT$PI_SWAPFILE.tmp" ||
            die "cannot create $PI_SWAPFILE"
        chmod 0600 "$ROOT$PI_SWAPFILE.tmp"
        mkswap "$ROOT$PI_SWAPFILE.tmp" > /dev/null || die "cannot format $PI_SWAPFILE"
        mv "$ROOT$PI_SWAPFILE.tmp" "$ROOT$PI_SWAPFILE"
        echo "bootstrap-host: created $PI_SWAPFILE"
    fi
    if ! grep -qs "^${PI_SWAPFILE}[[:space:]]" "$ROOT/etc/fstab"; then
        mkdir -p "$ROOT/etc"
        echo "$PI_SWAPFILE none swap sw 0 0" >> "$ROOT/etc/fstab"
    fi
    if ! swapon --show=NAME --noheadings | grep -qxF "$ROOT$PI_SWAPFILE"; then
        swapon "$ROOT$PI_SWAPFILE" || die "cannot activate $PI_SWAPFILE"
    fi
    # appstream's apt hook thrashes the 512 MB board for an hour on every apt-get update.
    purge_installed openvswitch-switch-dpdk openvswitch-switch openvswitch-common snapd fwupd appstream
    # A purge removes the unit files and leaves a failed unit pinned in memory.
    for unit in fwupd.service fwupd-refresh.service; do
        if systemctl is-failed --quiet "$unit"; then
            systemctl reset-failed "$unit"
        fi
    done
    mask_unit rsyslog.service
    mask_unit wpa_supplicant.service
    # rsyslog ran from first boot, and nothing rotates these once it is masked.
    rm -f "$ROOT"/var/log/syslog* "$ROOT"/var/log/kern.log* "$ROOT"/var/log/auth.log* \
        "$ROOT"/var/log/daemon.log* "$ROOT"/var/log/user.log* "$ROOT"/var/log/messages* \
        "$ROOT"/var/log/debug*
fi

if [ "$host" = daniel-box ] || [ "$host" = daniel-server ]; then
    # kdump-tools reserves memory at every boot for crash dumps.
    purge_installed snapd kdump-tools
    # The package's removal script runs update-grub while its grub.d file is still there, so
    # grub.cfg keeps the reservation until this second run.
    case "$purged " in
        *" kdump-tools "*) update-grub || die "update-grub failed" ;;
    esac
fi

mask_unit networkd-dispatcher.service

# The sshd component's AllowGroups admits only this group, so both exist before step 5 installs it.
id "$SYS_USER" > /dev/null 2>&1 || die "this host has no user $SYS_USER, whom sshd must admit"
if ! getent group ssh-users > /dev/null; then
    groupadd ssh-users || die "cannot create the ssh-users group"
fi
if ! id -nG "$SYS_USER" | tr ' ' '\n' | grep -qx ssh-users; then
    usermod -aG ssh-users "$SYS_USER" || die "cannot add $SYS_USER to the ssh-users group"
    echo "bootstrap-host: added $SYS_USER to the ssh-users group"
fi

if [ -n "$k3s_mode" ]; then
    # k3s brings its own containerd, and its iptables rules would land on top of Docker's chains.
    if [ -e "$ROOT/usr/bin/docker" ]; then
        die "Docker is installed on $host, and k3s must be the only container runtime. Purge it first."
    fi
    if k3s_installed; then
        echo "bootstrap-host: k3s $K3S_VERSION is installed, so the installer is skipped"
    else
        k3s_tmp=$(mktemp -d)
        CLEAN="$CLEAN $k3s_tmp"
        fetch "$K3S_INSTALL_URL" "$K3S_INSTALL_SHA256" "$k3s_tmp/install.sh"
        skip_download=""
        k3s_file=k3s
        [ "$arch" = arm64 ] && k3s_file=k3s-arm64
        if [ -n "$kit" ]; then
            place_k3s "$kit" "the offline kit"
            skip_download=true
        elif [ -n "$tools_seed" ] && [ -f "$tools_seed/$k3s_file" ]; then
            place_k3s "$tools_seed" "the tools seed"
            skip_download=true
        fi
        # A failed download writes nothing and every later write replaces its target, so a rerun is
        # safe.
        retry "the k3s installer" run_k3s_installer || die "the k3s installer failed"
    fi
    # Exactly one k3s unit exists, the one this host's role names.
    [ -e "$ROOT$SYSTEMD_DIR/$k3s_unit" ] || die "$k3s_unit does not exist after the installer"
    [ ! -e "$ROOT$SYSTEMD_DIR/$k3s_other" ] || die "$k3s_other exists on a $k3s_mode node"
fi
stop_after 4

# A Depends that creates a system user takes the next free uid down from 999.
# sysusers gives a user whose uid is held another uid and exits 0, so the ids are compared here.
create_declared_users() {
    users_dir=$(mktemp -d)
    CLEAN="$CLEAN $users_dir"
    dpkg-deb -x "$1" "$users_dir" || die "cannot extract $1"
    users_conf="$users_dir/usr/lib/sysusers.d/homelab.conf"
    [ -f "$users_conf" ] || return 0
    systemd-sysusers "$users_conf" || die "systemd-sysusers failed on the users $1 declares"
    while read -r kind name declared _; do
        [ "$kind" = u ] || continue
        live=$(getent passwd "$name" | cut -d: -f3,4)
        [ "$live" = "$declared" ] ||
            die "$name has uid:gid ${live:-none}; homelab-$host declares $declared. Move any user or group that holds those ids, give $name and its group them, then rerun bootstrap-host.sh"
        group_gid=$(getent group "$name" | cut -d: -f3)
        [ "$group_gid" = "${declared#*:}" ] ||
            die "group $name has gid ${group_gid:-none}; homelab-$host declares ${declared#*:}. Move any group that holds that gid, give group $name it, then rerun bootstrap-host.sh"
    done < "$users_conf"
}

# $HOMELAB_APT is unquoted so that each option is its own argument.
if [ -z "$clone" ]; then
    # shellcheck disable=SC2086
    apt-get update --error-on=any $HOMELAB_APT || die "apt-get update of the homelab source failed"
    download_dir=$(mktemp -d)
    CLEAN="$CLEAN $download_dir"
    (cd "$download_dir" && apt-get download "homelab-$host") ||
        die "apt-get download homelab-$host failed"
    host_deb=$(find "$download_dir" -name "homelab-${host}_*.deb")
    [ -n "$host_deb" ] || die "apt-get download wrote no homelab-$host .deb"
    create_declared_users "$host_deb"
    apt-get install -y homelab-tools || die "apt-get install homelab-tools failed"
    # rkhunter Recommends a mail server, whose stock configuration listens on every address.
    apt-get install -y --no-install-recommends homelab-updater "homelab-$host" ||
        die "apt-get install homelab-updater homelab-$host failed"
else
    phase_start=$(date +%s)
    work=$(mktemp -d)
    CLEAN="$CLEAN $work"
    mkdir -p "$work/bin" "$work/tree" "$work/debs" "$work/uv-cache" "$work/tools-cache"
    command -v git > /dev/null || die "--local-build needs git"
    if [ -n "$tools_seed" ]; then
        cp -R "$tools_seed/." "$work/tools-cache/"
    fi

    for tool in nfpm uv; do
        fetch "$(pin_url "$tool")" "$(pin "$tool" "$arch" sha256)" "$work/$tool.tgz"
        tar -xzf "$work/$tool.tgz" -C "$work" "$(pin "$tool" "$arch" member)" ||
            die "cannot extract $tool from its archive"
        member=$(pin "$tool" "$arch" member)
        install -m 0755 "$work/$member" "$work/bin/$tool"
    done
    phase "the nfpm and uv fetch"

    # git archive reads the clone and writes nothing into it.
    sha=$(git -C "$clone" rev-parse HEAD) || die "cannot read HEAD of $clone"
    git -C "$clone" archive HEAD | tar -x -C "$work/tree" || die "cannot archive HEAD of $clone"
    python_version=$(sed -n 's/^host_python_version: "\(.*\)"$/\1/p' \
        "$work/tree/estate/vars.yml")
    [ -n "$python_version" ] || die "cannot read host_python_version from the clone"
    phase "the git archive of the clone"

    UV_CACHE_DIR=$work/uv-cache
    export UV_CACHE_DIR
    # The render needs only the project's dependencies. The lint group's actionlint-py and the dev
    # group's shellcheck-py build from source, which an offline arm64 kit cannot hold.
    uv_run="$work/bin/uv run --frozen --no-default-groups --python $python_version"
    if [ -n "$kit" ]; then
        [ -d "$kit/uv-cache" ] && cp -R "$kit/uv-cache/." "$work/uv-cache/"
        [ -d "$kit/tools-cache" ] && cp -R "$kit/tools-cache/." "$work/tools-cache/"
        if [ -d "$kit/uv-python" ]; then
            UV_PYTHON_INSTALL_DIR=$kit/uv-python
            export UV_PYTHON_INSTALL_DIR
        fi
        UV_OFFLINE=1
        export UV_OFFLINE
        uv_run="$uv_run --no-python-downloads --offline"
        echo "bootstrap-host: --offline: the clone at $sha is unchecked; the operator who chose it is its trust root"
        phase "the copy of the kit's caches"
    else
        # PyYAML ships no wheel for every host_python_version; its libyaml build needs gcc and
        # libyaml-dev, which the host package has not installed yet.
        build_deps="gcc libc6-dev libyaml-dev"
        # shellcheck disable=SC2086
        installed=$(dpkg-query -W -f='${Status}\n' $build_deps 2>/dev/null |
            grep -c 'install ok installed' || true)
        if [ "$installed" != 3 ]; then
            # shellcheck disable=SC2086
            apt-get install -y --no-install-recommends $build_deps ||
                { apt-get update && apt-get install -y --no-install-recommends $build_deps; } ||
                die "apt-get install of PyYAML's build dependencies failed"
        fi
        retry "the repo venv build" build_repo_venv ||
            die "cannot build the repo venv for Python $python_version"
        # shellcheck disable=SC2086
        (cd "$work/tree" && $uv_run python hosts/lib/bootstrap_anchor.py "$clone" "$sha" \
            --repo "$GITHUB_REPO") || die "the clone's HEAD $sha is not a green first-parent commit of master"
        phase "the repo venv build and the anchor check"
    fi

    # shellcheck disable=SC2086
    (cd "$work/tree" && $uv_run python scripts/validate/host_packages.py render --tree . \
        --out "$work/render") || die "the host package render failed"
    # Offline, this phase also builds the repo venv from the kit.
    phase "the host package render"
    # shellcheck disable=SC2086
    (cd "$work/tree" && $uv_run python scripts/validate/host_packages.py fetch-tools \
        "$work/render" --cache "$work/tools-cache") || die "a homelab-tools pin did not verify"
    phase "the homelab-tools fetch"

    count=$(git -C "$clone" rev-list --count --first-parent HEAD)
    HOMELAB_VERSION="0.$count+g$(printf '%s' "$sha" | cut -c1-12)"
    export HOMELAB_VERSION
    # homelab-tools renders one tree per architecture, because it carries binaries.
    for dir in "$work/render/packages/homelab-tools/$arch" "$work/render/packages/homelab-updater" \
        "$work/render/hosts/$host"; do
        [ -f "$dir/nfpm.yaml" ] || die "the render holds no $dir/nfpm.yaml"
        (cd "$dir" && "$work/bin/nfpm" package --config nfpm.yaml --packager deb \
            --target "$work/debs/") || die "nfpm failed for $dir"
    done
    phase "the three nfpm builds"

    update_all_sources || die "apt-get update failed; the .deb Depends need Ubuntu's archive"
    phase "the apt-get update"
    # One install, so apt resolves the three packages' Depends among themselves.
    set -- "$work"/debs/homelab-tools_*.deb "$work"/debs/homelab-updater_*.deb \
        "$work/debs/homelab-$host"_*.deb
    create_declared_users "$3"
    apt-get install -y --no-install-recommends "$@" || die "apt-get install of the local build failed"
    phase "the apt-get install"
fi
# A tmpfiles.d line that names a user the package declares fails until sysusers creates it.
systemd-sysusers || die "systemd-sysusers failed"
systemd-tmpfiles --create || die "systemd-tmpfiles --create failed"
echo "bootstrap-host: installed homelab-tools, homelab-updater and homelab-$host"
if [ -n "$k3s_unit" ]; then
    echo "bootstrap-host: $k3s_unit stays stopped until the operator starts it, as docs/deploy/host-packages.md, Rebuilding a cluster node, says"
fi
stop_after 5

if [ "$host" = daniel-pi0 ] || [ "$host" = daniel-box ] || [ "$host" = daniel-server ]; then
    # Never before step 5: apt-get reaches Ubuntu's archive through the stub resolver that
    # resolv.conf links to.
    [ ! -L "$ROOT/etc/resolv.conf" ] ||
        die "/etc/resolv.conf is still a symlink after the install, so stopping systemd-resolved would leave this host without DNS"
    # daniel-box's file names only 127.0.0.1, so the forwarder must answer before resolved stops.
    # A public name proves the forwarder, not Pi-hole.
    if [ "$host" = daniel-box ]; then
        answered=no
        for _ in 1 2 3 4 5 6 7 8; do
            if [ -n "$(dig +short +time=2 +tries=1 @127.0.0.1 github.com 2> /dev/null)" ]; then
                answered=yes
                break
            fi
            sleep "${BOOTSTRAP_DNS_RETRY_DELAY:-2}"
        done
        [ "$answered" = yes ] ||
            die "coredns-host.service does not answer on 127.0.0.1, so stopping systemd-resolved would leave this host without DNS"
    fi
    if [ "$(systemctl is-enabled systemd-resolved.service 2> /dev/null)" = enabled ]; then
        systemctl disable systemd-resolved.service || die "cannot disable systemd-resolved.service"
        echo "bootstrap-host: disabled systemd-resolved.service"
    fi
    if systemctl is-active --quiet systemd-resolved.service; then
        systemctl stop systemd-resolved.service || die "cannot stop systemd-resolved.service"
    fi
fi
stop_after 6

# Runs last so baselines record every package installed earlier.
# Each baseline is guarded by the file it creates, since a rerun would bless whatever changed since.
UNIT_DIR=/usr/lib/systemd/system
# A <name>.pending file here records a first baseline this script started and has not finished.
PENDING_DIR=/var/lib/homelab/bootstrap

# Refuses when a log exists: a host that logged an init or scan had a baseline, so its loss is a
# finding.
# The <name>.pending marker, written before the init and removed after, marks our own unfinished
# init.
first_baseline() {
    marker=$ROOT$PENDING_DIR/$1.pending
    database=$2
    shift 2
    if [ "$rebaseline" = no ] && [ ! -e "$marker" ]; then
        for log in "$@"; do
            [ -e "$ROOT$log" ] || continue
            die "$database is missing, but $log shows this host had one; inspect the host before trusting it, then rerun with --rebaseline"
        done
    fi
    mkdir -p "$ROOT$PENDING_DIR"
    : > "$marker" || die "cannot write $marker"
}

# baseline_written <name>: the init succeeded, so its marker goes.
baseline_written() {
    rm -f "$ROOT$PENDING_DIR/$1.pending"
}

if [ -e "$ROOT$UNIT_DIR/homelab-rkhunter-check.timer" ] &&
    [ ! -e "$ROOT/var/lib/rkhunter/db/rkhunter.dat" ]; then
    first_baseline rkhunter-baseline /var/lib/rkhunter/db/rkhunter.dat /var/log/rkhunter.log /var/log/rkhunter.log.1
    rkhunter --propupd --nocolors || die "rkhunter --propupd failed"
    baseline_written rkhunter-baseline
    echo "bootstrap-host: wrote the first rkhunter baseline"
fi
if [ -e "$ROOT$UNIT_DIR/homelab-aide-check.timer" ]; then
    # Masked before the hour-long aideinit so a failed init leaves it masked; a mask survives
    # upgrades.
    if [ "$(systemctl is-enabled dailyaidecheck.timer 2> /dev/null)" != masked ]; then
        systemctl mask --now dailyaidecheck.timer || die "cannot mask dailyaidecheck.timer"
        echo "bootstrap-host: masked dailyaidecheck.timer"
    fi
    # A mask keeps a failed state the timer held before it, and only reset-failed clears it.
    if systemctl is-failed --quiet dailyaidecheck.timer; then
        systemctl reset-failed dailyaidecheck.timer
    fi
    if [ ! -e "$ROOT/var/lib/aide/aide.db" ]; then
        first_baseline aide-baseline /var/lib/aide/aide.db /var/log/aide/aideinit.log
        echo "bootstrap-host: writing the first AIDE database, which takes over an hour on the Pi"
        # -y overwrites an aide.db.new that an interrupted run left behind. -c names the config
        # aide-check scans with, so the first baseline holds the same trees.
        aideinit -y -c /usr/lib/homelab/aide.conf || die "aideinit failed"
        baseline_written aide-baseline
        # Nothing rotates or reads the report. aideinit.log stays: first_baseline reads it.
        rm -f "$ROOT/var/log/aide/aide.log"
    fi
fi
