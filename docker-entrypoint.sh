#!/bin/sh
# Run the app as PUID:PGID (default 10001:10001), never as root.
#
# Started as root (the default), this makes the data folder belong to PUID:PGID, so a
# host folder bind-mounted at /data works without chmod 777, then drops to that user.
# Started as another user (docker run --user / compose "user:"), it changes nothing.
set -eu

data_dir=""
case "${DATABASE_URL:-}" in
  "") [ "${DB_BACKEND:-sqlite}" = "sqlite" ] && data_dir=$(dirname "${SQLITE_PATH:-/data/rcm.db}") ;;
  sqlite:*) data_dir=$(dirname "${DATABASE_URL#sqlite:///}") ;;
esac

if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-10001}"
  PGID="${PGID:-10001}"
  case "$PUID$PGID" in
    *[!0-9]*) echo "PUID and PGID must be numeric ids (got PUID=$PUID PGID=$PGID)" >&2; exit 1 ;;
  esac
  if [ "$PUID" = "0" ]; then
    echo "Refusing to run as root (PUID=0). Use a regular user id." >&2
    exit 1
  fi
  if [ -n "$data_dir" ]; then
    mkdir -p "$data_dir"
    if [ "$(stat -c %u:%g "$data_dir")" != "$PUID:$PGID" ]; then
      echo "Setting owner of $data_dir to $PUID:$PGID"
      chown -R "$PUID:$PGID" "$data_dir"
    fi
  fi
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all --bounding-set=-all \
    --no-new-privs -- "$@"
fi

if [ -n "$data_dir" ] && ! { mkdir -p "$data_dir" 2>/dev/null && [ -w "$data_dir" ]; }; then
  echo "ERROR: $data_dir is not writable by uid $(id -u). Either start the container as root with" \
       "PUID/PGID set to the owner of the folder (it then fixes ownership and drops to that user)," \
       "or run: chown -R $(id -u):$(id -g) <host folder mounted at $data_dir>" >&2
  exit 1
fi
exec "$@"
