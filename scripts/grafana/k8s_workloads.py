"""Generates the Kubernetes workloads dashboard: pod health, restarts, rollouts, events and requests against capacity."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

KSM = "ServiceName = 'kube-state-metrics'"
NS = "Attributes['namespace'] IN (${namespace:singlequote})"
SEL = f"{KSM} AND {NS}"
EVENTS = "default.otel_logs"
# Kubernetes events, matched through LogAttributeItems' text index rather than a lookup in the LogAttributes map
EV = "has(LogAttributeItems, 'job=loki.source.kubernetes_events') AND LogAttributes['namespace'] IN (${namespace:singlequote}) AND $__timeFilter(Timestamp)"
CAD = "ServiceName = 'cadvisor_k8s_pods' AND Attributes['container'] NOT IN ('', 'POD')"

def latest_by(metric, keys, cond="1"):
    """Latest value per series of a metric, with the given label keys as columns."""
    cols = ", ".join(f"Attributes['{k}'] AS {k}" for k in keys)
    return (f"SELECT {cols}, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {SEL} AND MetricName = '{metric}' AND {cond} AND {LATEST} "
            f"GROUP BY {', '.join(keys)}")

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

b = Builder()
y = 0
b.row("Pods", y); y += 1
b.stat("Running pods", f"SELECT countIf(v = 1) FROM ({latest_by('kube_pod_status_phase', ['namespace', 'pod', 'phase'], chr(39).join(['Attributes[', 'phase', '] = ', 'Running', '']))})", "none", 0, y)
b.stat("Pods not running",
       f"SELECT countIf(v = 1) FROM ({latest_by('kube_pod_status_phase', ['namespace', 'pod', 'phase'], chr(39).join(['Attributes[', 'phase', '] IN (', 'Pending', ', ', 'Failed', ', ', 'Unknown', ')']))})",
       "none", 4, y, w=3, thresholds=red_above(1), desc="Pending, Failed or Unknown")
b.stat("Not ready",
       f"SELECT countIf(r.v = 1) FROM ({latest_by('kube_pod_status_ready', ['namespace', 'pod', 'condition'], chr(39).join(['Attributes[', 'condition', '] = ', 'false', '']))}) AS r "
       f"INNER JOIN ({latest_by('kube_pod_status_phase', ['namespace', 'pod', 'phase'], chr(39).join(['Attributes[', 'phase', '] = ', 'Running', '']))}) AS p "
       f"ON p.namespace = r.namespace AND p.pod = r.pod WHERE p.v = 1",
       "none", 7, y, w=3, thresholds=steps((None, "green"), (1, "orange")), desc="Running pods failing their readiness probe")
b.stat("Restarts", f"SELECT sum(d) FROM ({range_steps(chr(39).join(['MetricName = ', 'kube_pod_container_status_restarts_total', '']), SEL)})", "none", 10, y,
       thresholds=steps((None, "green"), (1, "orange"), (10, "red")), desc="Container restarts in the time range")
b.stat("Workloads short",
       f"SELECT countIf(want > have) FROM (SELECT Attributes['namespace'] AS ns, Attributes['deployment'] AS d, argMaxIf(Value, TimeUnix, MetricName = 'kube_deployment_spec_replicas') AS want, "
       f"argMaxIf(Value, TimeUnix, MetricName = 'kube_deployment_status_replicas_available') AS have FROM {TABLE} WHERE {SEL} AND MetricName IN "
       f"('kube_deployment_spec_replicas', 'kube_deployment_status_replicas_available') AND {LATEST} GROUP BY ns, d)", "none", 14, y, w=3,
       thresholds=red_above(1), desc="Deployments with fewer available replicas than wanted")
b.stat("Claims not bound",
       f"SELECT countIf(v = 1) FROM (SELECT Attributes['namespace'] AS ns, Attributes['persistentvolumeclaim'] AS pvc, Attributes['phase'] AS phase, argMax(Value, TimeUnix) AS v "
       f"FROM {TABLE} WHERE {SEL} AND MetricName = 'kube_persistentvolumeclaim_status_phase' AND Attributes['phase'] != 'Bound' AND {LATEST} GROUP BY ns, pvc, phase)",
       "none", 17, y, w=3, thresholds=red_above(1), desc="PersistentVolumeClaims that are Pending or Lost")
b.stat("Warning events", f"SELECT count() FROM {EVENTS} WHERE {EV} AND has(LogAttributeItems, 'type=Warning')", "none", 20, y,
       thresholds=steps((None, "green"), (1, "orange")), desc="In the time range")
y += 4
b.table("Unhealthy pods",
        f"SELECT p.namespace AS namespace, p.pod AS pod, p.phase AS phase, if(r.v = 1, 'not ready', '') AS readiness, w.reason AS waiting FROM "
        f"(SELECT namespace, pod, argMax(phase, v) AS phase FROM ({latest_by('kube_pod_status_phase', ['namespace', 'pod', 'phase'])}) WHERE v = 1 GROUP BY namespace, pod) AS p "
        f"LEFT JOIN ({latest_by('kube_pod_status_ready', ['namespace', 'pod', 'condition'], chr(39).join(['Attributes[', 'condition', '] = ', 'false', '']))}) AS r ON r.namespace = p.namespace AND r.pod = p.pod "
        f"LEFT JOIN (SELECT namespace, pod, any(reason) AS reason FROM ({latest_by('kube_pod_container_status_waiting_reason', ['namespace', 'pod', 'reason'])}) WHERE v = 1 GROUP BY namespace, pod) AS w "
        f"ON w.namespace = p.namespace AND w.pod = p.pod WHERE p.phase NOT IN ('Running', 'Succeeded') OR (r.v = 1 AND p.phase = 'Running') OR w.reason != '' ORDER BY namespace, pod",
        0, y, w=12, h=8, desc="Pods that aren't running, aren't ready, or have a container waiting (for example CrashLoopBackOff)")
for p in b.panels:
    if p["title"] == "Unhealthy pods":
        p["fieldConfig"]["defaults"]["noValue"] = "All pods healthy"
b.table("Restarts",
        f"SELECT s.ns AS namespace, s.pod AS pod, s.container AS container, s.restarts AS restarts, t.reason AS last_reason FROM "
        f"(SELECT aa['namespace'] AS ns, aa['pod'] AS pod, aa['container'] AS container, sum(d) AS restarts FROM ({range_steps(chr(39).join(['MetricName = ', 'kube_pod_container_status_restarts_total', '']), SEL)}) "
        f"GROUP BY ns, pod, container HAVING restarts > 0) AS s LEFT JOIN (SELECT namespace, pod, container, any(reason) AS reason FROM "
        f"({latest_by('kube_pod_container_status_last_terminated_reason', ['namespace', 'pod', 'container', 'reason'])}) WHERE v = 1 GROUP BY namespace, pod, container) AS t "
        f"ON t.namespace = s.ns AND t.pod = s.pod AND t.container = s.container ORDER BY restarts DESC LIMIT 30",
        12, y, w=12, h=8, desc="Container restarts in the time range, with why the container last stopped. OOMKilled means it hit its memory limit",
        overrides=[{"matcher": {"id": "byName", "options": "last_reason"}, "properties": [
            {"id": "displayName", "value": "last stopped because"}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
            {"id": "mappings", "value": [{"type": "value", "options": {"OOMKilled": {"color": "red"}, "Error": {"color": "orange"}, "Completed": {"color": "text"}}}]}]}])
y += 8
b.ts("Restarts by pod",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'kube_pod_container_status_restarts_total', '']), 'concat(Attributes[' + chr(39) + 'namespace' + chr(39) + '], ' + chr(39) + '/' + chr(39) + ', Attributes[' + chr(39) + 'pod' + chr(39) + '])', SEL, False)}) GROUP BY t, g HAVING value > 0 ORDER BY t",
     "none", 0, y, w=24, bars=True, legend_calcs=("sum",), interval="5m")
y += 8

b.row("Rollouts", y); y += 1
WL = [("deployment", "kube_deployment_spec_replicas", "kube_deployment_status_replicas_available"),
      ("statefulset", "kube_statefulset_replicas", "kube_statefulset_status_replicas_ready"),
      ("daemonset", "kube_daemonset_status_desired_number_scheduled", "kube_daemonset_status_number_ready")]
b.table("Workloads",
        " UNION ALL ".join(
            f"SELECT '{k}' AS kind, Attributes['namespace'] AS namespace, Attributes['{k}'] AS name, argMaxIf(Value, TimeUnix, MetricName = '{want}') AS wanted, "
            f"argMaxIf(Value, TimeUnix, MetricName = '{have}') AS ready FROM {TABLE} WHERE {SEL} AND MetricName IN ('{want}', '{have}') AND {LATEST} GROUP BY namespace, name"
            for k, want, have in WL) + " ORDER BY ready < wanted DESC, namespace, name",
        0, y, w=24, h=10, desc="Desired and ready replicas. Rows where fewer are ready than wanted come first",
        overrides=[{"matcher": {"id": "byName", "options": "ready"}, "properties": [{"id": "custom.cellOptions", "value": {"type": "color-text"}}]}])
y += 10

b.row("Events", y); y += 1
b.ts("Warning events by reason",
     f"SELECT $__timeInterval(Timestamp) AS t, LogAttributes['reason'] AS g, count() AS value FROM {EVENTS} WHERE {EV} AND has(LogAttributeItems, 'type=Warning') GROUP BY t, g ORDER BY t",
     "none", 0, y, w=8, bars=True, legend_calcs=("sum",), interval="5m")
b.table("Recent events",
        f"SELECT Timestamp AS time, LogAttributes['type'] AS type, LogAttributes['namespace'] AS namespace, concat(LogAttributes['kind'], '/', LogAttributes['name']) AS object, "
        f"LogAttributes['reason'] AS reason, LogAttributes['msg'] AS message FROM {EVENTS} WHERE {EV} AND LogAttributes['type'] IN (${{event_type:singlequote}}) "
        f"ORDER BY Timestamp DESC LIMIT 200",
        8, y, w=16, h=10, overrides=[{"matcher": {"id": "byName", "options": "type"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "color-text"}},
            {"id": "mappings", "value": [{"type": "value", "options": {"Warning": {"color": "orange"}, "Normal": {"color": "text"}}}]}]},
                                     {"matcher": {"id": "byName", "options": "message"}, "properties": [{"id": "custom.width", "value": 600}]}])
y += 10

b.row("Requests against capacity", y); y += 1
ALLOC = f"SELECT Attributes['resource'] AS resource, sum(v) AS total FROM (SELECT Attributes, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_node_status_allocatable' AND {LATEST} GROUP BY Attributes) GROUP BY resource"
REQ = (f"SELECT Attributes['resource'] AS resource, sum(v) AS total FROM (SELECT Attributes, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {KSM} AND MetricName = '{{m}}' "
       f"AND {LATEST} GROUP BY Attributes) GROUP BY resource")
for i, (title, m, res) in enumerate([("Memory requested", "kube_pod_container_resource_requests", "memory"), ("Memory limits", "kube_pod_container_resource_limits", "memory"),
                                     ("CPU requested", "kube_pod_container_resource_requests", "cpu"), ("CPU limits", "kube_pod_container_resource_limits", "cpu")]):
    b.stat(title, f"SELECT r.total / a.total FROM ({REQ.format(m=m)}) AS r INNER JOIN ({ALLOC}) AS a USING (resource) WHERE resource = '{res}'", "percentunit", i * 6, y, w=6, decimals=0,
           thresholds=steps((None, "green"), (0.8, "orange"), (1, "red")),
           desc="Across all nodes' allocatable capacity, for every namespace. Limits above 100% mean the node is overcommitted if pods use them")
y += 4
b.table("By namespace",
        f"SELECT ns AS namespace, sumIf(v, m = 'kube_pod_container_resource_requests' AND res = 'memory') AS memory_requested, "
        f"sumIf(v, m = 'kube_pod_container_resource_limits' AND res = 'memory') AS memory_limit, any(mem) AS memory_used, "
        f"sumIf(v, m = 'kube_pod_container_resource_requests' AND res = 'cpu') AS cpu_requested, any(cpu) AS cpu_used FROM "
        f"(SELECT Attributes['namespace'] AS ns, MetricName AS m, Attributes['resource'] AS res, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {SEL} "
        f"AND MetricName IN ('kube_pod_container_resource_requests', 'kube_pod_container_resource_limits') AND {LATEST} GROUP BY ns, m, res, Attributes['pod'], Attributes['container']) AS k "
        f"LEFT JOIN (SELECT Attributes['namespace'] AS ns, sum(v) AS mem FROM (SELECT Attributes, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {CAD} "
        f"AND MetricName = 'container_memory_working_set_bytes' AND {LATEST} GROUP BY Attributes) GROUP BY ns) AS u USING (ns) "
        f"LEFT JOIN (SELECT ns, sum(rate) AS cpu FROM (SELECT Attributes['namespace'] AS ns, (max(Value) - min(Value)) / nullIf(dateDiff('second', min(TimeUnix), max(TimeUnix)), 0) AS rate "
        f"FROM {TABLE} WHERE {CAD} AND MetricName = 'container_cpu_usage_seconds_total' AND {LATEST} GROUP BY ns, cityHash64(Attributes)) GROUP BY ns) AS c USING (ns) "
        f"GROUP BY namespace ORDER BY memory_used DESC",
        0, y, w=24, h=10, desc="Requests and limits from pod specs, against actual usage from cAdvisor. Usage well above requests means the scheduler is guessing low",
        overrides=[*[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "bytes"}]} for n in ("memory_requested", "memory_limit", "memory_used")],
                   *[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "short"}, {"id": "decimals", "value": 2}]} for n in ("cpu_requested", "cpu_used")]])

ns_sql = f"SELECT DISTINCT Attributes['namespace'] FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_pod_info' AND $__timeFilter(TimeUnix) ORDER BY 1"
write(dashboard("k8s-workloads-clickhouse", "Kubernetes / Workloads", "Pod health, restarts, rollouts, events and requests against capacity, stored in ClickHouse",
                ["kubernetes", "clickhouse"],
                [var_ds(), var_query("namespace", ns_sql, "Namespace"), var_custom("event_type", "Event type", ["Warning", "Normal"])],
                b.panels, time_from="now-6h"))
