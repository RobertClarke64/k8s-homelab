"""Generates the Kubernetes changes dashboard: rollouts, Argo CD syncs, container restarts and warnings on one timeline."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

KSM = "ServiceName = 'kube-state-metrics'"
EV = "default.otel_logs"
# Kubernetes events, matched through LogAttributeItems ("key=value" strings), which has a text index, so only the
# granules holding events are read. Looking the same keys up in the LogAttributes map reads every log line in the range
EVENT = "has(LogAttributeItems, 'job=loki.source.kubernetes_events')"
KINDS = ["Rollouts", "Syncs", "Restarts", "Warnings"]

# Each ReplicaSet still on the cluster, with its Deployment and creation time. Deployments keep old ReplicaSets for
# rollback, so this reaches back long before event collection started
ROLLOUTS = (f"SELECT r.ns AS ns, o.deployment AS deployment, r.rs AS rs, toDateTime(r.created) AS t FROM "
            f"(SELECT Attributes['namespace'] AS ns, Attributes['replicaset'] AS rs, max(Value) AS created FROM {TABLE} WHERE {KSM} "
            f"AND MetricName = 'kube_replicaset_created' AND {LATEST} GROUP BY ns, rs) AS r LEFT JOIN "
            f"(SELECT Attributes['namespace'] AS ns, Attributes['replicaset'] AS rs, any(Attributes['owner_name']) AS deployment FROM {TABLE} "
            f"WHERE {KSM} AND MetricName = 'kube_replicaset_owner' AND {LATEST} GROUP BY ns, rs) AS o USING (ns, rs) "
            f"WHERE r.created BETWEEN toUnixTimestamp($__fromTime) AND toUnixTimestamp($__toTime)")
SYNCS = (f"SELECT Timestamp AS t, LogAttributes['name'] AS app, LogAttributes['msg'] AS msg FROM {EV} WHERE {EVENT} AND has(LogAttributeItems, 'kind=Application') "
         f"AND has(LogAttributeItems, 'reason=OperationCompleted') AND $__timeFilter(Timestamp)")
WARNINGS = (f"SELECT Timestamp AS t, LogAttributes['namespace'] AS ns, LogAttributes['kind'] AS object_kind, LogAttributes['name'] AS name, "
            f"LogAttributes['reason'] AS reason, LogAttributes['msg'] AS msg FROM {EV} WHERE {EVENT} AND has(LogAttributeItems, 'type=Warning') AND $__timeFilter(Timestamp)")
# Each rise in a container's restart count, with the time it was seen
RESTARTS = (f"SELECT TimeUnix AS t, Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['container'] AS container, Value - pv AS n FROM "
            f"(SELECT TimeUnix, Attributes, Value, lagInFrame(Value) OVER w AS pv, lagInFrame(TimeUnix) OVER w AS pt FROM {TABLE} WHERE {KSM} "
            f"AND MetricName = 'kube_pod_container_status_restarts_total' AND $__timeFilter(TimeUnix) "
            f"WINDOW w AS (PARTITION BY cityHash64(Attributes) ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) "
            f"WHERE pt > toDateTime(0) AND Value > pv")
APPS = (f"SELECT Attributes['name'] AS app, argMax(Attributes['health_status'], TimeUnix) AS health, argMax(Attributes['sync_status'], TimeUnix) AS sync "
        f"FROM {TABLE} WHERE MetricName = 'argocd_app_info' AND {LATEST} GROUP BY app")
SHORT_SHA = "replaceRegexpAll(msg, '([0-9a-f]{7})[0-9a-f]{33}', '\\\\1')"

b = Builder()
y = 0
hero(b, "Rollouts", f"SELECT count() FROM ({ROLLOUTS})", "none", 0, y, colour=SERIES[0], desc="Deployment revisions created in the time range")
hero(b, "Argo CD syncs", f"SELECT count() FROM ({SYNCS})", "none", 4, y, colour=SERIES[1], desc="Completed sync operations in the time range")
hero(b, "Container restarts", f"SELECT coalesce(sum(n), 0) FROM ({RESTARTS})", "none", 8, y, colour=SERIES[2])
hero(b, "Warnings", f"SELECT count() FROM ({WARNINGS})", "none", 12, y, colour=SERIES[3], desc="Kubernetes warning events in the time range")
hero(b, "Apps out of sync", f"SELECT countIf(sync != 'Synced') FROM ({APPS})", "none", 16, y, background=True, thresholds=steps((None, GOOD), (1, WARNING)))
hero(b, "Apps unhealthy", f"SELECT countIf(health != 'Healthy') FROM ({APPS})", "none", 20, y, background=True, thresholds=steps((None, GOOD), (1, CRITICAL)))
y += 4

bars(b, "Changes per hour", union(
        f"SELECT toStartOfInterval(t, INTERVAL $__interval_s SECOND) AS t, 'Rollouts' AS g, toFloat64(count()) AS value FROM ({ROLLOUTS}) GROUP BY t",
        f"SELECT toStartOfInterval(t, INTERVAL $__interval_s SECOND) AS t, 'Syncs' AS g, toFloat64(count()) AS value FROM ({SYNCS}) GROUP BY t",
        f"SELECT toStartOfInterval(t, INTERVAL $__interval_s SECOND) AS t, 'Restarts' AS g, toFloat64(sum(n)) AS value FROM ({RESTARTS}) GROUP BY t",
        f"SELECT toStartOfInterval(t, INTERVAL $__interval_s SECOND) AS t, 'Warnings' AS g, toFloat64(count()) AS value FROM ({WARNINGS}) GROUP BY t"),
     "none", 0, y, w=24, h=9, names=KINDS, interval="1h")
y += 9

# Per app and interval: 2 synced and healthy, 1 out of sync, 0 unhealthy. Only apps that weren't fine at some point are shown
STATE = (f"SELECT $__timeInterval(TimeUnix) AS t, Attributes['name'] AS g, min(if(Attributes['health_status'] != 'Healthy', 0, "
         f"if(Attributes['sync_status'] != 'Synced', 1, 2))) AS value FROM {TABLE} WHERE MetricName = 'argocd_app_info' AND $__timeFilter(TimeUnix) "
         f"GROUP BY t, g")
strip(b, "Argo CD apps that needed attention", f"SELECT t, g, value FROM ({STATE}) WHERE g IN (SELECT g FROM ({STATE}) GROUP BY g HAVING min(value) < 2) ORDER BY t",
      0, y, w=12, h=10, thresholds=steps((None, CRITICAL), (1, WARNING), (2, GOOD)),
      mappings=[{"type": "value", "options": {"2": {"text": "synced", "color": GOOD}, "1": {"text": "out of sync", "color": WARNING},
                                               "0": {"text": "unhealthy", "color": CRITICAL}}}],
      desc="Apps that were out of sync or unhealthy at some point in the time range. Empty when everything stayed fine")
for p in b.panels[-1:]:
    p["fieldConfig"]["defaults"]["noValue"] = "Every app stayed synced and healthy"
b.table("Most changed",
        f"SELECT ns AS namespace, deployment, count() AS rollouts, max(t) AS last FROM ({ROLLOUTS}) GROUP BY ns, deployment ORDER BY rollouts DESC, last DESC LIMIT 20",
        12, y, w=12, h=10, desc="Deployments with the most rollouts in the time range",
        overrides=[by_name("rollouts", *heat_cells(top=10)), by_name("last", {"id": "unit", "value": "dateTimeFromNow"})])
y += 10

b.table("Change log",
        f"SELECT t AS time, kind, namespace, object, detail FROM ("
        f"SELECT t, 'rollout' AS kind, ns AS namespace, deployment AS object, concat('new ReplicaSet ', rs) AS detail FROM ({ROLLOUTS}) UNION ALL "
        f"SELECT t, 'sync' AS kind, 'argocd' AS namespace, app AS object, {SHORT_SHA} AS detail FROM ({SYNCS}) UNION ALL "
        f"SELECT t, 'restart' AS kind, ns AS namespace, concat(pod, ' / ', container) AS object, concat(toString(n), ' restart', if(n > 1, 's', '')) AS detail FROM ({RESTARTS}) UNION ALL "
        f"SELECT t, 'warning' AS kind, ns AS namespace, concat(lower(object_kind), '/', name) AS object, concat(reason, ': ', msg) AS detail FROM ({WARNINGS})"
        f") ORDER BY time DESC LIMIT 300",
        0, y, w=24, h=16, desc="Newest first, up to 300 entries",
        overrides=[by_name("kind", *status_cell({"rollout": ("rollout", SERIES[0]), "sync": ("sync", SERIES[1]), "restart": ("restart", SERIES[2]),
                                                  "warning": ("warning", SERIES[3])})),
                   by_name("time", {"id": "custom.width", "value": 170}), by_name("kind", {"id": "custom.width", "value": 90})])

write(dashboard("k8s-changes-clickhouse", "Kubernetes / Changes", "Rollouts, Argo CD syncs, restarts and warnings on one timeline, from kube-state-metrics, Argo CD and Kubernetes events",
                ["kubernetes", "changes", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
