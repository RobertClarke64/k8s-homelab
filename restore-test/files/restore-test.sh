#!/usr/bin/env bash
# Restores this week's cluster from its backups into a scratch cluster, checks it has its tables, logs the result as one
# JSON line for the cockpit and alerts, then deletes the scratch cluster
set -euo pipefail

here=restore-test
read -ra clusters <<< "$CLUSTERS"
source=${CLUSTER:-${clusters[$((10#$(date +%V) % ${#clusters[@]}))]}}
ns=${source%/*}
name=${source#*/}
target="restore-$ns"
started=$(date +%s)

result() {
  jq -cn --arg result "$1" --arg cluster "$ns" --arg detail "$2" --argjson tables "${3:-0}" --argjson bytes "${4:-0}" \
    --argjson seconds "$(( $(date +%s) - started ))" \
    '{restore_test: $result, cluster: $cluster, tables: $tables, database_bytes: $bytes, seconds: $seconds, detail: $detail}'
}

cleanup() {
  kubectl -n "$here" delete cluster "$target" --ignore-not-found --wait=true --timeout=10m >/dev/null
  kubectl -n "$here" delete objectstore "$target" --ignore-not-found >/dev/null
}
fail() {
  result fail "$1"
  exit 1
}
trap cleanup EXIT
trap 'result fail "unexpected error on line $LINENO"' ERR
cleanup

live=$(kubectl -n "$ns" get cluster "$name" -o json)
store=$(jq -r '.spec.plugins[]? | select(.name == "barman-cloud.cloudnative-pg.io") | .parameters.barmanObjectName' <<< "$live")
[ -n "$store" ] || fail "$name has no Barman Cloud backups configured"
server=$(jq -r --arg name "$name" '(.spec.plugins[] | select(.name == "barman-cloud.cloudnative-pg.io") | .parameters.serverName) // $name' <<< "$live")
database=$(jq -r '.spec.bootstrap.initdb.database // "app"' <<< "$live")

# The same bucket and folder as the live cluster, without its retention policy, which belongs to the live cluster
kubectl -n "$ns" get objectstore "$store" -o json \
  | jq --arg name "$target" --arg ns "$here" '{apiVersion, kind, metadata: {name: $name, namespace: $ns}, spec: (.spec | del(.retentionPolicy))}' \
  | kubectl apply -f - >/dev/null

# The live cluster's image and Postgres settings, since some need extensions such as PostGIS or VectorChord. There's no
# WAL archiver, so the scratch cluster can't write to the live cluster's backups
jq --arg name "$target" --arg ns "$here" --arg store "$target" --arg server "$server" '{
  apiVersion, kind,
  metadata: {name: $name, namespace: $ns},
  spec: {
    instances: 1,
    imageName: .spec.imageName,
    postgresql: (.spec.postgresql // {} | {parameters, shared_preload_libraries} | with_entries(select(.value != null))),
    storage: {size: .spec.storage.size, storageClass: "local-path-scratch"},
    bootstrap: {recovery: {source: "origin", database: .spec.bootstrap.initdb.database, owner: .spec.bootstrap.initdb.owner}},
    externalClusters: [{name: "origin", plugin: {name: "barman-cloud.cloudnative-pg.io", parameters: {barmanObjectName: $store, serverName: $server}}}]
  }
}' <<< "$live" | kubectl apply -f - >/dev/null

if ! kubectl -n "$here" wait "cluster/$target" --for=condition=Ready --timeout=30m >/dev/null 2>&1; then
  fail "not ready after 30 minutes: $(kubectl -n "$here" get cluster "$target" -o jsonpath='{.status.phase}: {.status.phaseReason}' 2>/dev/null)"
fi

pod=$(kubectl -n "$here" get pods -l "cnpg.io/cluster=$target,cnpg.io/instanceRole=primary" -o jsonpath='{.items[0].metadata.name}')
query() { kubectl -n "$here" exec "$pod" -c postgres -- psql -U postgres -d "$database" -tAc "$1"; }
tables=$(query "SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema')")
bytes=$(query "SELECT pg_database_size(current_database())")
[ "$tables" -gt 0 ] || fail "restored, but $database has no tables"
result ok "restored $database with $tables tables" "$tables" "$bytes"
