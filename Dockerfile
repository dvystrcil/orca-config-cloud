# orca-config-cloud server: OrcaCloud-compatible preset sync + web UI, in a small non-root image.
#
#   docker build -t orca-config-cloud .
#   docker run -p 8080:8080 -v occ-data:/data \
#     -v ./users.json:/etc/orca-config-cloud/users.json:ro orca-config-cloud
#
# Two stages. The first fetches OrcaSlicer's system profiles (resources/profiles) at the
# pinned tag and checks the tag still names the pinned commit; only their JSON files are kept
# (the STLs and PNGs beside them are 80 MB the server never reads). The image that runs is
# Python's standard library, git and the OpenSSH client.
#
# Settings are the ORCA_CLOUD_* environment variables (`serve --help`; a flag wins):
#   ORCA_CLOUD_LISTEN              0.0.0.0:8080
#   ORCA_CLOUD_STORE               /data/store.git   the git store (a PVC; created if missing)
#   ORCA_CLOUD_STATE_DIR           /data/state       refresh tokens (and the token key, see below)
#   ORCA_CLOUD_USERS               /etc/orca-config-cloud/users.json   (mount it; hash-password)
#   ORCA_CLOUD_PROFILES_DIR        /opt/orca-profiles   baked in from ORCA_TAG
#   ORCA_CLOUD_JWT_SECRET_FILE     unset: a key is made once in the state dir. Set it to a mounted
#                                  file (64+ hex digits) to keep the key in a secret store.
#   ORCA_CLOUD_MIRROR              unset: no mirror. A git URL, e.g. ssh://git@nas/srv/git/orca-presets.git
#   ORCA_CLOUD_MIRROR_SSH_KEY      SSH private key file for the mirror (mounted, mode 0400)
#   ORCA_CLOUD_MIRROR_KNOWN_HOSTS  known_hosts file for the mirror (host keys are checked strictly)
#
# The root filesystem can be read-only: nothing writes outside /data and /tmp (HOME is /tmp;
# mount an emptyDir there). PYTHONDONTWRITEBYTECODE keeps Python from writing .pyc files.

ARG ORCA_TAG=v2.5.3
ARG ORCA_SHA=40c05129f566f3aef354ef4f9a6b3761fc678365

# python:3.15-alpine
FROM python:3.15-alpine@sha256:f45f653bdb4fe612ace86462b88f185fbcd54d2a000bff80be87fc09e1605732 AS profiles
ARG ORCA_TAG
ARG ORCA_SHA
RUN apk add --no-cache git
WORKDIR /src
# A blobless, sparse clone: only resources/profiles is downloaded, not the whole tree.
RUN set -eu; \
    git clone -q --filter=blob:none --no-checkout --depth 1 --branch "$ORCA_TAG" \
        https://github.com/OrcaSlicer/OrcaSlicer.git orca; \
    got=$(git -C orca rev-parse HEAD); \
    if [ "$got" != "$ORCA_SHA" ]; then \
        echo "OrcaSlicer $ORCA_TAG is $got, not the pinned $ORCA_SHA" >&2; exit 1; \
    fi; \
    git -C orca sparse-checkout set --no-cone /resources/profiles/; \
    git -C orca checkout -q; \
    mkdir /out; \
    git -C orca archive "$ORCA_SHA" resources/profiles | tar -x -C /out; \
    find /out/resources/profiles -type f ! -name '*.json' -delete; \
    find /out/resources/profiles -type d -empty -delete; \
    n=$(find /out/resources/profiles -name '*.json' | wc -l); \
    echo "OrcaSlicer $ORCA_TAG ($got): $n JSON system profiles"; \
    [ "$n" -gt 1000 ]

FROM python:3.15-alpine@sha256:f45f653bdb4fe612ace86462b88f185fbcd54d2a000bff80be87fc09e1605732
ARG ORCA_TAG
ARG ORCA_SHA
RUN apk add --no-cache git openssh-client
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    ORCA_CLOUD_LISTEN=0.0.0.0:8080 \
    ORCA_CLOUD_STORE=/data/store.git \
    ORCA_CLOUD_STATE_DIR=/data/state \
    ORCA_CLOUD_USERS=/etc/orca-config-cloud/users.json \
    ORCA_CLOUD_PROFILES_DIR=/opt/orca-profiles
LABEL org.opencontainers.image.source=https://github.com/dvystrcil/orca-config-cloud \
      io.github.orcaslicer.profiles.tag=$ORCA_TAG \
      io.github.orcaslicer.profiles.commit=$ORCA_SHA
WORKDIR /app
COPY --from=profiles /out/resources/profiles /opt/orca-profiles
COPY orca_config_cloud ./orca_config_cloud
# A fixed numeric uid/gid, so a Kubernetes runAsUser/fsGroup can match it. It needs a
# passwd entry: ssh refuses to run for a uid it can't look up.
RUN addgroup -S -g 10001 occ \
    && adduser -S -D -H -h /tmp -u 10001 -G occ occ \
    && mkdir -p /data /etc/orca-config-cloud && chown 10001:10001 /data
USER 10001:10001
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python3", "-c", "import os, urllib.request; p = os.environ['ORCA_CLOUD_LISTEN'].rpartition(':')[2]; urllib.request.urlopen('http://127.0.0.1:%s/api/v1/health' % p, timeout=4)"]
ENTRYPOINT ["python3", "-m", "orca_config_cloud"]
CMD ["serve"]
