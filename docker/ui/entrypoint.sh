#!/bin/sh
set -e

# Template the nginx site config — replace __VERTO_PROXY_TARGET__ with the
# Verto (FreeSWITCH mod_verto) WebSocket upstream from the environment, and
# __NGINX_RESOLVER__ with the container's nameserver.
#
# Why: the /ws/verto/ location proxies wss://.../ws/verto/ down to FreeSWITCH's
# plain ws:// on port 8082. That upstream differs per deployment:
#   - single-host test box: host.docker.internal:8082 (FS on the local host)
#   - a multi-VM deployment: the media VM's address:8082
# nginx's proxy_pass cannot read env vars, so we sed the placeholder at startup.
#
# We use a targeted __PLACEHOLDER__ + sed substitution (NOT envsubst over the
# whole file) so nginx's own runtime $variables ($host, $remote_addr,
# $http_upgrade, $connection_upgrade, $proxy_add_x_forwarded_for, $scheme, the
# $grafana_upstream variable upstream, ...) are NOT clobbered.
# Same approach as docker/kamailio/entrypoint.sh and docker/freeswitch.

CONF=/etc/nginx/conf.d/rcf-ui.conf

# Default to the single-host local case when unset/empty.
VERTO_PROXY_TARGET="${VERTO_PROXY_TARGET:-host.docker.internal:8082}"

# Refuse a target that is not a plain host:port. The value is substituted into
# a proxy_pass directive, so anything else (spaces, ';', '{', a path) would be
# nginx syntax, not an address.
case "$VERTO_PROXY_TARGET" in
  *[!][A-Za-z0-9.:_-]*|'')
    echo "FATAL: VERTO_PROXY_TARGET must be host:port (got an unusable value)" >&2
    exit 1
    ;;
esac

# The resolver nginx uses for its variable upstreams is the container's own
# nameserver (Docker's embedded DNS on a compose network). It is read here
# rather than written into the conf, so the conf carries no address at all.
# NGINX_RESOLVER overrides it. An IPv6 nameserver is bracketed, as nginx wants.
if [ -z "${NGINX_RESOLVER:-}" ]; then
  NGINX_RESOLVER="$(awk '/^nameserver[ \t]/ { print $2; exit }' /etc/resolv.conf 2>/dev/null || true)"
fi
case "$NGINX_RESOLVER" in
  '')
    echo "FATAL: no nameserver in /etc/resolv.conf and NGINX_RESOLVER is unset" >&2
    exit 1
    ;;
  *[!][A-Za-z0-9.:_-]*)
    echo "FATAL: NGINX_RESOLVER must be an address or host name" >&2
    exit 1
    ;;
  *:*:*)
    case "$NGINX_RESOLVER" in
      \[*) ;;
      *) NGINX_RESOLVER="[${NGINX_RESOLVER}]" ;;
    esac
    ;;
esac

# Idempotent: only substitute while a placeholder is still present. On a
# container restart the conf already holds real values, so the sed is skipped
# (and never re-run against an already-templated file).
if grep -q '__VERTO_PROXY_TARGET__' "$CONF"; then
  # '|' delimiter so a target like host:8082 (no slashes) substitutes cleanly.
  sed -i "s|__VERTO_PROXY_TARGET__|${VERTO_PROXY_TARGET}|g" "$CONF"
  echo "nginx config templated: VERTO_PROXY_TARGET=${VERTO_PROXY_TARGET}"
else
  echo "nginx config already templated (VERTO_PROXY_TARGET placeholder absent) — skipping"
fi

if grep -q '__NGINX_RESOLVER__' "$CONF"; then
  sed -i "s|__NGINX_RESOLVER__|${NGINX_RESOLVER}|g" "$CONF"
  echo "nginx config templated: resolver=${NGINX_RESOLVER}"
fi

# Hand off to nginx in the foreground (PID 1) so Docker manages its lifecycle.
exec nginx -g 'daemon off;'
