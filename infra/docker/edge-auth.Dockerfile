# syntax=docker/dockerfile:1.10
#
# edge-auth -- the single public door. Two interchangeable implementations of one contract,
# selected at build time with --target and at deploy time with EDGE_PROXY:
#
#   --target caddy   (default)  EDGE_PROXY=caddy  automatic ACME TLS, forward_auth to Tinyauth
#   --target nginx               EDGE_PROXY=nginx  operator-supplied certificates, auth_request
#
# `caddy` is the last stage on purpose: a build with no --target produces the default
# implementation rather than a surprise.
#
#   build context : repo root (no application source is copied: this image carries no config)
#   config        : mounted read-only at run time from apps/edge-auth/ --
#                   /etc/caddy/Caddyfile or /etc/nginx/nginx.conf. Nothing tenant-specific,
#                   no hostname and no certificate is baked into the image.
#   scratch mounts: tmpfs /tmp; nginx additionally needs tmpfs /var/cache/nginx and /var/run
#   volumes       : caddy only -- caddy-data at /data, caddy-config at /config (ACME state)
#   listens on    : 8080/tcp (HTTP, redirect + /healthz) and 8443/tcp (HTTPS).
#                   Unprivileged ports: all capabilities are dropped, so CAP_NET_BIND_SERVICE
#                   is not available. Compose publishes 80->8080 and 443->8443.
#   Tinyauth is a separate pinned upstream container inside the same unit; it is not built here.

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH

# ------------------------------------------------------------------ nginx ----
# pins.lock: nginx
FROM nginx:1.27.3-alpine@sha256:814a8e88df978ade80e584cc5b333144b9372a8e3c98872d07137dbf3b44d0e4 AS nginx

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH

LABEL org.opencontainers.image.title="docagent-edge-auth-nginx" \
      org.opencontainers.image.description="DocAgent edge: Nginx implementation, auth_request to Tinyauth" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="nginx:1.27.3-alpine"

# The upstream entrypoint runs envsubst templating and chown as root; both are incompatible
# with a read-only rootfs and a non-root user, so it is deleted rather than tolerated. The
# bundled default.conf serves an unauthenticated server block and must not exist either.
RUN addgroup -S -g 10005 edge-auth \
 && adduser -S -u 10005 -G edge-auth -H -s /sbin/nologin edge-auth \
 && rm -rf /docker-entrypoint.d /docker-entrypoint.sh /etc/nginx/conf.d/default.conf \
 && install -d -o 10005 -g 10005 -m 0700 \
      /var/cache/nginx/client_temp /var/cache/nginx/proxy_temp \
      /var/cache/nginx/fastcgi_temp /var/cache/nginx/scgi_temp /var/cache/nginx/uwsgi_temp \
 && install -d -o 10005 -g 10005 -m 0755 /var/run

# The mounted nginx.conf must set `pid /tmp/nginx.pid;` and point every *_temp_path at
# /var/cache/nginx: a non-root process cannot write the default /var/run/nginx.pid location
# under a read-only rootfs.
ENV EDGE_PROXY=nginx \
    TMPDIR=/tmp

EXPOSE 8080 8443

USER 10005:10005

# Plaintext loopback probe: checking 8443 would require disabling certificate verification.
# The config must answer GET /healthz on 8080 from 127.0.0.1 with 200, unauthenticated, with no
# personal data, while still redirecting every other HTTP request to HTTPS.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["wget", "--quiet", "--tries=1", "--spider", "http://127.0.0.1:8080/healthz"]

ENTRYPOINT []
CMD ["nginx", "-g", "daemon off;"]

# ---------------------------------------------------------- caddy-builder ----
# `rate_limit` is NOT part of standard Caddy, and `caddy/Caddyfile:40` declares
# `order rate_limit before basicauth`. On a stock image Caddy aborts at startup with an
# unknown-directive error and the unit never serves a request, so the module is compiled in here
# rather than assumed present. See apps/edge-auth/caddy/snippets/rate-limit.caddy.
#
# This stage sits BEFORE `caddy` so that `caddy` remains the last stage, and therefore still the
# default `--target`.
# Same Caddy patch release as the `caddy` runtime stage below: the binary built here is copied
# into that image, so the two pins are resolved and bumped together.
# pins.lock: caddy-builder
FROM caddy:2.11.9-builder-alpine@sha256:86e132d1d6db8850352b2dbc15f82a4cb25363ac305ee41e11405873e5931f37 AS caddy-builder

# Pinned, never floating: a module bump would silently change the login path's rate-limit
# behaviour on an unrelated rebuild. v0.1.0 is the only version the module has ever published
# (`proxy.golang.org/github.com/mholt/caddy-ratelimit/@v/list`, resolved 2026-12-03) -- a real
# tagged release, not a branch or a pseudo-version, so the resolution is reproducible.
ARG CADDY_RATELIMIT_VERSION=v0.1.0

# The Caddy version xcaddy links against. The builder image already defaults to its own release,
# but naming it makes a builder-image bump that moved it show up as a reviewable diff instead of
# silently relinking the public edge against a different Caddy.
ARG CADDY_VERSION=v2.11.9

# CGO_ENABLED=0: a static binary, because it is copied into the runtime stage and must not
# depend on that image's libc. GOTOOLCHAIN=local forbids Go from downloading a different
# toolchain mid-build, which would make the output non-reproducible.
ENV CGO_ENABLED=0 \
    GOTOOLCHAIN=local

# Caddy v2.11.9 requires golang.org/x/net v0.60.0, which carries CVE-2026-78661 (HIGH, fixed in
# v0.62.0; trivy, 2026-12-04). scan/policy.md §2 fails any fixable HIGH, so the dependency is
# raised here. Drop the replace once a Caddy release requires >= v0.62.0 itself.
ARG X_NET_VERSION=v0.62.0

RUN xcaddy build "${CADDY_VERSION}" \
      --with github.com/mholt/caddy-ratelimit@${CADDY_RATELIMIT_VERSION} \
      --replace golang.org/x/net=golang.org/x/net@${X_NET_VERSION} \
      --output /usr/bin/caddy

# ------------------------------------------------------------------ caddy ----
# pins.lock: caddy
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 AS caddy

ARG GIT_SHA
ARG SOURCE_DATE_EPOCH

LABEL org.opencontainers.image.title="docagent-edge-auth-caddy" \
      org.opencontainers.image.description="DocAgent edge: Caddy implementation, forward_auth to Tinyauth" \
      org.opencontainers.image.source="https://github.com/RAGNAROK-ISITCOM2026/docAgent" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${SOURCE_DATE_EPOCH}" \
      org.opencontainers.image.licenses="LicenseRef-DocAgent-Proprietary" \
      org.opencontainers.image.base.name="caddy:2.11.9-alpine"

# /data holds the ACME account key and the issued certificates, /config the autosave. Both are
# created here owned by the runtime UID so the named volumes inherit that ownership; everything
# else stays read-only.
# `apk upgrade`: scan/policy.md §2 fails any fixable HIGH, and caddy:2.11.9-alpine still carried
# openssl and busybox fixes it had not picked up (2026-12-04). Non-reproducible by design - the
# maintainer accepted that trade for every runtime base on 2026-12-04.
RUN apk upgrade --no-cache \
 && addgroup -S -g 10005 edge-auth \
 && adduser -S -u 10005 -G edge-auth -H -s /sbin/nologin edge-auth \
 && install -d -o 10005 -g 10005 -m 0700 /data /config \
 && install -d -o 0 -g 0 -m 0755 /etc/caddy

# Replace the stock binary with the one carrying `rate_limit`, then PROVE the module is there.
# If the module did not compile in, the build fails here rather than at container start — a
# login rate limit that is silently absent is the one outcome this must never produce.
COPY --from=caddy-builder /usr/bin/caddy /usr/bin/caddy
RUN caddy list-modules | grep -q 'rate_limit'

# The binary arrives carrying a file capability (cap_net_bind_service+ep). Under compose's
# cap_drop: [ALL] the kernel refuses to exec a binary whose file capabilities it cannot grant, so
# the unit crash-looped with `exec caddy failed: Operation not permitted` on the first VPS deploy
# (2026-12-04). The capability is unneeded -- Caddy binds 8080/8443 -- so it is stripped, and the
# build fails if any remains rather than shipping an edge that cannot start. libcap-utils is
# build-only and removed in the same layer.
RUN apk add --no-cache libcap-utils \
 && if [ -n "$(getcap /usr/bin/caddy)" ]; then setcap -r /usr/bin/caddy; fi \
 && test -z "$(getcap /usr/bin/caddy)" \
 && apk del --no-cache libcap-utils

ENV EDGE_PROXY=caddy \
    XDG_DATA_HOME=/data \
    XDG_CONFIG_HOME=/config \
    TMPDIR=/tmp

EXPOSE 8080 8443

USER 10005:10005

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["wget", "--quiet", "--tries=1", "--spider", "http://127.0.0.1:8080/healthz"]

CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
