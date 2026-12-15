#!/bin/sh
# Creates a 3-master / 3-replica Redis Cluster from $NODES once all nodes answer.
# Idempotent: does nothing if the cluster already exists.
set -e
FIRST=${NODES%% *}
HOST=${FIRST%:*}; PORT=${FIRST#*:}
for n in $NODES; do
  until redis-cli $TLS_ARGS -h "${n%:*}" -p "${n#*:}" --no-auth-warning ping 2>/dev/null | grep -q PONG; do
    echo "waiting for $n"; sleep 1
  done
done
if redis-cli $TLS_ARGS -h "$HOST" -p "$PORT" --no-auth-warning cluster info | grep -q "cluster_known_nodes:6"; then
  echo "cluster already initialised"; exit 0
fi
# shellcheck disable=SC2086
redis-cli $TLS_ARGS --no-auth-warning --cluster create $NODES --cluster-replicas 1 --cluster-yes
until redis-cli $TLS_ARGS -h "$HOST" -p "$PORT" --no-auth-warning cluster info | grep -q "cluster_state:ok"; do sleep 1; done
echo "cluster ready"
