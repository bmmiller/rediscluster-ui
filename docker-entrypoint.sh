#!/bin/sh
# Run the app as PUID:PGID (default 10001:10001), never as root.
#
# Started as root (the default), this makes the data folder belong to PUID:PGID, so a
# host folder bind-mounted at /data works without chmod 777, then drops to that user.
# Started as another user (docker run --user / compose "user:"), it changes nothing.
set -eu

echo "Redis Cluster Manager ${APP_VERSION:-dev}: starting as uid $(id -u)"

# Explain why a folder can't be written, instead of a SQLite traceback later on.
explain_unwritable() {  # dir uid gid
  set -- "$1" "$2" "$3" "$(awk -v d="$1" '$2 == d || index(d, $2 "/") == 1 { t = $3; o = $4 } END { print t " " o }' /proc/mounts)"
  fs=${4%% *}
  case ",${4#* }," in *,ro,*)
    echo "ERROR: $1 is mounted read-only. Remove ':ro' from the volume, so the database can be written." >&2
    return ;;
  esac
  echo "ERROR: uid $2 cannot write to $1, so the SQLite database can't be created there." >&2
  echo "       Folder: $(stat -c 'owner %u:%g, mode %a' "$1"), filesystem: ${fs:-unknown}" >&2
  case "$fs" in
    nfs*|cifs|smb*|smb3|fuse*)
      echo "       This is a network or FUSE filesystem, where the container can't change owners." >&2
      echo "       Set PUID/PGID to the owner the share presents (see 'Folder' above), or let the" >&2
      echo "       share map to $2:$3, or use a Docker named volume for /data." >&2 ;;
    *)
      echo "       On the host, run: chown -R $2:$3 <folder mounted at $1>" >&2
      echo "       or set PUID/PGID to the folder's owner." >&2 ;;
  esac
}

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
    # Fix the owner when the folder, or anything in it (e.g. an old rcm.db), differs.
    if [ -n "$(find "$data_dir" \( ! -user "$PUID" -o ! -group "$PGID" \) -print -quit 2>/dev/null)" ]; then
      echo "Setting owner of $data_dir to $PUID:$PGID"
      chown -R "$PUID:$PGID" "$data_dir" 2>/dev/null || echo "Could not change the owner of $data_dir" >&2
    fi
    probe="$data_dir/.rcm-write-test"
    if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- \
         sh -c 'touch "$1" && rm -f "$1"' sh "$probe" 2>/dev/null; then
      explain_unwritable "$data_dir" "$PUID" "$PGID"
      exit 1
    fi
  fi
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups --inh-caps=-all --bounding-set=-all \
    --no-new-privs -- "$@"
fi

if [ -n "$data_dir" ] && ! { mkdir -p "$data_dir" 2>/dev/null && [ -w "$data_dir" ]; }; then
  explain_unwritable "$data_dir" "$(id -u)" "$(id -g)"
  echo "       Or start the container as root (no --user / compose 'user:') with PUID/PGID set:" >&2
  echo "       it then fixes the owner and drops to that user." >&2
  exit 1
fi
exec "$@"
