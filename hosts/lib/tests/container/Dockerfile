# The test image for the host_packages job's container cases. CI builds it
# once per matrix leg with build-image.sh, beside this file, and boots it
# with systemd as PID 1. scripts/validate/host_package_cases.py runs the cases against it.

ARG RELEASE=26.04

# Each release pinned by digest, so a rebuild starts from the same root filesystem. Bump it by
# hand, with SNAPSHOT below: renovate.json's ignorePaths holds `**/tests/**`, so no Renovate
# manager reads this file. A RELEASE with no stage here fails the build.
FROM ubuntu:26.04@sha256:f144425ff09be612d6d9ad965196e9cdc23dae1f42110a8a11a3e9a8198759f7 AS ubuntu-26.04

FROM ubuntu-${RELEASE}

# Ubuntu's snapshot archive at a pinned timestamp, so a rebuild resolves the same versions.
ARG SNAPSHOT=20261001T000000Z

ENV container=docker

# The snapshot archive redirects to https, and the stock image carries no CA bundle. The
# runner's bundle is mounted for this step's fetches only. The image keeps the pinned
# ca-certificates instead, for any fetch a case makes.
#
# DECIDED: the bundle is a secret mount, not a bind mount from a build context. BuildKit hashes a
# bind mount's content into this step's cache key, so a runner image with another bundle would
# miss the cache and fetch from the mirror again. apt authenticates the packages through the
# signed InRelease, so the bundle cannot change what this layer holds. The mode is 0444 because
# apt's https method runs as _apt, and a secret mount defaults to 0400 for root.
#
# docker-clean goes: it deletes downloaded debs after every apt run, and it sets an empty
# Dir::Cache::pkgcache, so the common-path case would compare a pkgcache.bin that never
# exists. The Ubuntu lists stay, so `tree`, which the Depends case's fixture needs, resolves
# with no fetch, and so do the download steps below.
# `git`, `gnupg` and `curl` are on an Ubuntu server
# install, and bootstrap-host.sh calls each before it installs anything (H7.15a). `gcc`,
# `libc6-dev` and `libyaml-dev` build PyYAML's C extension for the repo venv. They are
# installed here, not downloaded: bootstrap_case.py's apt-get shim simulates every install, so
# bootstrap-host.sh's own install of them would leave no compiler, and it skips that install
# when all three are present. `age` generates the throwaway key the
# secrets-unit case encrypts to (H4.1c).
RUN --mount=type=secret,id=runner-ca,target=/run/runner-ca.crt,mode=0444 \
    set -eu; \
    rm -f /etc/apt/apt.conf.d/docker-clean /etc/apt/sources.list; \
    . /etc/os-release; \
    printf '%s\n' \
        'Types: deb' \
        "URIs: https://snapshot.ubuntu.com/ubuntu/$SNAPSHOT" \
        "Suites: $VERSION_CODENAME $VERSION_CODENAME-updates" \
        'Components: main universe' \
        'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg' \
        > /etc/apt/sources.list.d/ubuntu.sources; \
    echo 'Acquire::Retries "10";' > /etc/apt/apt.conf.d/80retries; \
    apt-get -o Acquire::https::CaInfo=/run/runner-ca.crt update; \
    apt-get -o Acquire::https::CaInfo=/run/runner-ca.crt install -y --no-install-recommends \
        systemd systemd-sysv python3 ca-certificates age git gnupg curl \
        gcc libc6-dev libyaml-dev;

# Each download group below is a layer of its own. A build takes the steps before the first
# changed one from the published image's cache (build-image.sh), so the large lists that change
# least come first and the list that gains each new Depends comes last. A download installs
# nothing, so the order of the groups does not change what any of them resolves.
#
# A case's Depends is downloaded here because snapshot.ubuntu.com answers 5xx often enough to
# fail a case that fetches from it.
# tests/repo/ci_workflows/test_host_test_image_predownloads.py fails on a case Depends these
# lists lack.
#
# `validate_lib/node_package_case.py` installs each cluster node's real package, so the rest of
# each node's Depends downloads in that node's own transaction, without Recommends, as the case
# resolves it. Only an amd64 leg runs the case, so the arm64 image skips these.
RUN set -eu; \
    if [ "$(dpkg --print-architecture)" = amd64 ]; then \
        apt-get install -y --no-install-recommends --download-only acl apparmor \
            libvirt-clients libvirt-daemon-system multipath-tools netcat-openbsd nfs-common \
            open-iscsi qemu-system-x86 qemu-utils virtinst xorriso zsh; \
    fi

RUN set -eu; \
    if [ "$(dpkg --print-architecture)" = amd64 ]; then \
        apt-get install -y --no-install-recommends --download-only acl apparmor apt-utils bat \
            btop chafa fd-find gron lua5.4 mosquitto-clients multipath-tools \
            netcat-openbsd nfs-common nodejs open-iscsi shellcheck squid-openssl strace zsh \
            zsh-autosuggestions zsh-syntax-highlighting; \
    fi

RUN set -eu; \
    if [ "$(dpkg --print-architecture)" = amd64 ]; then \
        apt-get install -y --no-install-recommends --download-only nftables openssh-client \
            dbus libpam-systemd; \
    fi

# `validate_lib/node_units_case.py` installs nut-client and netplan.io to run the files that
# override them. They download in a transaction of their own: in one with the list below,
# netplan.io changes what apt resolves, and the Pi package's makedev drops out of the cache.
RUN set -eu; \
    apt-get install -y --download-only nut-client netplan.io;

# The Pi package Depends on zram-tools,
# watchdog and earlyoom (H7.25), and on locales and log2ram, so their debs and recommends are
# downloaded. It also Depends on acct and rkhunter (H7.30), and the nodes' on aide and
# aide-common. The Pi cases unmount /etc/resolv.conf before the
# install (`pi_host_seed`), so the container has no DNS and an apt that needs a fetch retries
# until the case's 900 second timeout (run 41153975441). It also Depends on auditd, debsums, jq,
# libpam-tmpdir, unattended-upgrades, unzip and update-notifier-common (H7.58), and daniel-server's
# on rsyslog (H7.59). The nodes' `apt-github-cli` component Depends on `gh`.
RUN set -eu; \
    apt-get install -y --download-only tree zram-tools watchdog earlyoom locales log2ram \
        acct rkhunter aide aide-common qrencode \
        auditd debsums jq libpam-tmpdir unattended-upgrades unzip update-notifier-common rsyslog \
        gh;

# linux-raspi has no amd64 candidate and wireguard pulls a kernel: an empty package stands in, since
# no case boots it.
RUN set -eu; \
    for package in linux-raspi wireguard; do \
        mkdir -p "/tmp/$package/DEBIAN"; \
        printf '%s\n' "Package: $package" 'Version: 99' 'Architecture: all' \
            'Maintainer: homelab test image' 'Description: stand-in for the Pi package Depends' \
            > "/tmp/$package/DEBIAN/control"; \
        dpkg-deb --build "/tmp/$package" "/tmp/$package.deb"; \
        dpkg -i "/tmp/$package.deb"; \
        rm -rf "/tmp/$package" "/tmp/$package.deb"; \
    done

# bootstrap-host.sh step 4 adds the sys user to `ssh-users`, and refuses a host without that user.
RUN id ubuntu > /dev/null 2>&1 || useradd --create-home ubuntu

# The updater's own timer is left alone: the by-hand case asserts it stays inactive.
RUN systemctl mask \
        apt-daily.timer apt-daily-upgrade.timer dpkg-db-backup.timer e2scrub_all.timer \
        fstrim.timer motd-news.timer \
        systemd-udevd.service systemd-udev-trigger.service systemd-udev-settle.service \
        systemd-udevd-control.socket systemd-udevd-kernel.socket \
        getty@tty1.service console-getty.service systemd-modules-load.service \
    && systemctl set-default multi-user.target

# The image holds the textfile directory so the updater's first run finds it before
# node_exporter.service starts.
RUN install -d -o root -g ubuntu -m 2775 /var/lib/node-exporter-textfile

# dpkg unpacks homelab.sources at the diverted path, so the test's source survives every install;
# its Signed-By names the throwaway keyring (host_fixtures.TEST_KEYRING).
RUN set -eu; \
    mkdir /var/lib/homelab-test; \
    dpkg-divert --local --no-rename \
        --divert /var/lib/homelab-test/homelab.sources.shipped \
        --add /etc/apt/sources.list.d/homelab.sources; \
    printf '%s\n' \
        'Types: deb' \
        'URIs: http://127.0.0.1:8791' \
        'Suites: homelab' \
        'Components: main' \
        'Signed-By: /srv/repo/homelab-test-keyring.gpg' \
        > /etc/apt/sources.list.d/homelab.sources

# Each source is diverted like homelab.sources so no case reaches the upstream hosts.
RUN set -eu; \
    for source in github-cli homelab-google-chrome; do \
        dpkg-divert --local --no-rename \
            --divert "/var/lib/homelab-test/$source.sources.shipped" \
            --add "/etc/apt/sources.list.d/$source.sources"; \
    done

STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
