#!/usr/bin/env bash
# Deletes pods with a stale NFS volume, so their controllers recreate them with a fresh mount. Unraid's user-share layer
# forgets the file handles it gave out when the NAS restarts, and a mounted volume stays broken until it's mounted
# again. Restarting a container doesn't help, since the mount belongs to the pod. Kubelet leaves a volume out of its
# stats when the NFS driver can't stat it, so a long-running pod whose NFS volume is missing from them is stale
set -euo pipefail

: "${MIN_POD_AGE_MINUTES:?}" "${RECHECK_SECONDS:?}" "${RESTART_BACKOFF_MINUTES:?}" "${STATE_CONFIGMAP:?}" "${NAMESPACE:?}"
token=$(cat /var/run/secrets/kubernetes.io/serviceaccount/token)

# Prints "stale <namespace> <pod> <uid> <owned|unowned> <claims>" for each running pod old enough to have stats with an
# NFS claim kubelet didn't report, and "unreadable <node>" for each node whose stats couldn't be read
find_stale() {
  local cutoff nfs_claims node address port summary reported
  cutoff=$(date -u -d "@$(( $(date +%s) - MIN_POD_AGE_MINUTES * 60 ))" +%Y-%m-%dT%H:%M:%SZ)

  # Claims bound to NFS volumes, as namespace/name
  nfs_claims=$(kubectl get pv -o json | jq -c '
    [.items[] | select(.spec.csi.driver == "nfs.csi.k8s.io" and .status.phase == "Bound")
     | "\(.spec.claimRef.namespace)/\(.spec.claimRef.name)"]')

  while read -r node address port; do
    # Talos's kubelet serving certificates are self-signed, as with metrics-server's --kubelet-insecure-tls. A node
    # that can't be read is skipped, never taken to mean all its volumes are stale
    if ! summary=$(curl -sSfk --max-time 30 -H "Authorization: Bearer ${token}" "https://${address}:${port}/stats/summary"); then
      echo "unreadable ${node}"
      continue
    fi

    # Volumes kubelet reported, as pod-uid/claim
    reported=$(jq -c '[.pods[] | .podRef.uid as $uid | (.volume // [])[] | select(.pvcRef) | "\($uid)/\(.pvcRef.name)"]' <<<"$summary")

    kubectl get pods -A --field-selector "spec.nodeName=${node},status.phase=Running" -o json \
      | jq -r --argjson nfs "$nfs_claims" --argjson reported "$reported" --arg cutoff "$cutoff" '
        .items[] | select(.status.startTime < $cutoff and .metadata.deletionTimestamp == null)
        | .metadata as $m
        | [.spec.volumes[]? | .persistentVolumeClaim.claimName // empty
           | select("\($m.namespace)/\(.)" as $c | any($nfs[]; . == $c))
           | select("\($m.uid)/\(.)" as $v | any($reported[]; . == $v) | not)] as $stale
        | select($stale | length > 0)
        | "stale \($m.namespace) \($m.name) \($m.uid) \(if ($m.ownerReferences // [] | any(.controller)) then "owned" else "unowned" end) \($stale | join(","))"'
  done < <(kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name} {.status.addresses[?(@.type=="InternalIP")].address} {.status.daemonEndpoints.kubeletEndpoint.Port}{"\n"}{end}')
}

failed=0
report_unreadable() {
  while read -r _ node; do
    echo "${node}: couldn't read kubelet stats, skipping"
    failed=1
  done < <(grep '^unreadable ' <<<"$1" || true)
}

first=$(find_stale)
report_unreadable "$first"
if ! grep -q '^stale ' <<<"$first"; then
  exit "$failed"
fi

# Kubelet has no volume stats for a minute or so after it restarts, so a volume only counts as stale if it's still
# missing when checked again
echo "Possibly stale, checking again in ${RECHECK_SECONDS}s:"
grep '^stale ' <<<"$first" | cut -d' ' -f2,3,6 | sed 's/^/  /'
sleep "$RECHECK_SECONDS"
second=$(find_stale)
report_unreadable "$second"
confirmed=$(grep -Fx -f <(grep '^stale ' <<<"$first") <<<"$second" || true)

# When this job last restarted a pod for each claim, as <namespace>.<claim>: <epoch seconds>. A claim that's stale
# again soon after isn't fixed by restarting, so it's left for a person rather than restarted over and over. Read once,
# so pods sharing a claim are all restarted in the same run
state=$(kubectl -n "$NAMESPACE" get configmap "$STATE_CONFIGMAP" --ignore-not-found -o json | jq -c '.data // {}')
if [[ -z $state ]]; then
  kubectl -n "$NAMESPACE" create configmap "$STATE_CONFIGMAP" >/dev/null
  state='{}'
fi
now=$(date +%s)

while read -r _ namespace pod _ owner claims; do
  if [[ $owner == unowned ]]; then
    echo "${namespace}/${pod}: stale NFS volume ${claims}, but nothing would recreate the pod, so it's left"
    continue
  fi
  recent=$(jq -nr --argjson state "$state" --arg ns "$namespace" --arg claims "$claims" --argjson now "$now" \
    --argjson window "$(( RESTART_BACKOFF_MINUTES * 60 ))" '
    [$claims | split(",")[] | select(($now - ($state["\($ns).\(.)"] // "0" | tonumber)) < $window)] | join(",")')
  if [[ -n $recent ]]; then
    echo "${namespace}/${pod}: stale NFS volume ${claims} again, under ${RESTART_BACKOFF_MINUTES} minutes after restarting a pod for ${recent}, so restarting doesn't fix it. Left alone"
    failed=1
    continue
  fi
  echo "${namespace}/${pod}: stale NFS volume ${claims}, deleting the pod"
  kubectl -n "$namespace" delete pod "$pod" --wait=false
  kubectl -n "$NAMESPACE" patch configmap "$STATE_CONFIGMAP" --type merge -p "$(jq -nc --arg ns "$namespace" --arg claims "$claims" --arg now "$now" \
    '{data: ($claims | split(",") | map({key: "\($ns).\(.)", value: $now}) | from_entries)}')" >/dev/null
done < <(grep '^stale ' <<<"$confirmed" || true)

exit "$failed"
