FROM crowdsecurity/crowdsec:v1.8.3@sha256:37c8e8120838a18e1e27e1cd175764018143121972f3934ae801129fcc3c3c42

RUN set -eu; \
    cs() { cscli -c /staging/etc/crowdsec/config.yaml "$@"; }; \
    mkdir -p /var/lib/crowdsec; \
    cp -a /staging/etc/crowdsec /etc/crowdsec; \
    cp -a /staging/var/lib/crowdsec/data /var/lib/crowdsec/data; \
    cs hub update --with-content; \
    cs hub upgrade; \
    cs collections install crowdsecurity/linux crowdsecurity/traefik LePresidente/authelia \
      crowdsecurity/http-cve crowdsecurity/whitelist-good-actors \
      crowdsecurity/appsec-virtual-patching crowdsecurity/appsec-generic-rules; \
    cs parsers install crowdsecurity/docker-logs crowdsecurity/cri-logs crowdsecurity/jellyfin-whitelist; \
    rsync -a --delete /etc/crowdsec/hub/ /staging/etc/crowdsec/hub/; \
    rsync -a --delete /var/lib/crowdsec/data/ /staging/var/lib/crowdsec/data/; \
    rm -r /etc/crowdsec /var/lib/crowdsec; \
    chmod -R a+rX /staging

COPY crowdsec-start.sh /crowdsec_start.sh
ENTRYPOINT ["/bin/bash", "/crowdsec_start.sh"]
