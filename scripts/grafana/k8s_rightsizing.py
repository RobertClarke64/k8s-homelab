"""Generates the Kubernetes right-sizing dashboard: requests and limits against actual use, per container and per node."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

KSM = "ServiceName = 'kube-state-metrics'"
CAD = "ServiceName = 'cadvisor_k8s_pods' AND Attributes['container'] NOT IN ('', 'POD')"
NOW5 = "TimeUnix BETWEEN $__toTime - INTERVAL 5 MINUTE AND $__toTime"
# Workload each pod belongs to, from kube-state-metrics' owner references. ReplicaSets are named after their Deployment plus a hash,
# CronJob runs after their CronJob plus a timestamp, and static pods after their component plus the node
OWNERS = (f"SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, any(multiIf("
          f"Attributes['owner_kind'] = 'ReplicaSet', replaceRegexpOne(Attributes['owner_name'], '-[a-z0-9]+$', ''), "
          f"Attributes['owner_kind'] = 'Job', replaceRegexpOne(Attributes['owner_name'], '-[0-9]{{8,}}$', ''), "
          f"Attributes['owner_kind'] = 'Node', replaceOne(Attributes['pod'], concat('-', Attributes['owner_name']), ''), "
          f"Attributes['owner_name'] IN ('', '<none>'), Attributes['pod'], Attributes['owner_name'])) AS owner "
          f"FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_pod_owner' AND $__timeFilter(TimeUnix) GROUP BY ns, pod")
# For pods that ended before kube-state-metrics was collecting: strip a ReplicaSet hash (which contains a digit) and pod suffix,
# a DaemonSet suffix or a StatefulSet ordinal
GUESS = "replaceRegexpOne(pod, '-([a-z0-9]*[0-9][a-z0-9]*-[a-z0-9]{5}|[a-z0-9]{5}|[0-9]+)$', '')"
WORKLOAD = f"if(o.owner = '', {GUESS}, o.owner)"
MI = 1048576

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

# Pods the scheduler counts: completed Job pods keep their requests in kube-state-metrics but no longer reserve anything
LIVE = (f"SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_pod_status_phase' "
        f"AND Attributes['phase'] IN ('Running', 'Pending') AND {NOW5} GROUP BY ns, pod, Attributes['phase'] HAVING argMax(Value, TimeUnix) = 1")

def spec(resource, metric="kube_pod_container_resource_requests"):
    """Latest request or limit per live container, with its workload and node."""
    return (f"SELECT ns, {WORKLOAD} AS workload, container, node, pod, v FROM (SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, "
            f"Attributes['container'] AS container, Attributes['node'] AS node, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {KSM} "
            f"AND MetricName = '{metric}' AND Attributes['resource'] = '{resource}' AND {NOW5} AND (Attributes['namespace'], Attributes['pod']) IN ({LIVE}) "
            f"GROUP BY ns, pod, container, node) AS c LEFT JOIN ({OWNERS}) AS o USING (ns, pod)")

def mem_use(scope="1"):
    """Working-set memory of each container over the time range."""
    return (f"SELECT ns, {WORKLOAD} AS workload, container, avg(v) AS avg, quantile(0.95)(v) AS p95, max(v) AS peak FROM ("
            f"SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['container'] AS container, Value AS v FROM {TABLE} "
            f"WHERE {CAD} AND {scope} AND MetricName = 'container_memory_working_set_bytes' AND $__timeFilter(TimeUnix)) AS c "
            f"LEFT JOIN ({OWNERS}) AS o USING (ns, pod) GROUP BY ns, workload, container")

def cpu_use(scope="1"):
    """CPU cores used by each container, from per-scrape counter increases over the time range."""
    return (f"SELECT ns, {WORKLOAD} AS workload, container, avg(r) AS avg, quantile(0.95)(r) AS p95, max(r) AS peak FROM ("
            f"SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['container'] AS container, "
            f"if(Value >= pv, Value - pv, Value) / dateDiff('second', pt, TimeUnix) AS r FROM ("
            f"SELECT Attributes, TimeUnix, Value, lagInFrame(Value) OVER w AS pv, lagInFrame(TimeUnix) OVER w AS pt FROM {TABLE} "
            f"WHERE {CAD} AND {scope} AND MetricName = 'container_cpu_usage_seconds_total' AND $__timeFilter(TimeUnix) "
            f"WINDOW w AS (PARTITION BY cityHash64(Attributes) ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) "
            f"WHERE pt > toDateTime(0) AND TimeUnix > pt) AS c LEFT JOIN ({OWNERS}) AS o USING (ns, pod) GROUP BY ns, workload, container")

def per_container(resource, use):
    """Request per replica against use, for containers that set a request."""
    return (f"SELECT u.ns AS namespace, u.workload AS workload, u.container AS container, s.req AS request, u.avg AS average, u.p95 AS p95, "
            f"u.peak AS peak, u.peak / s.req AS peak_share, greatest(s.req - u.peak * 1.25, 0) * s.replicas AS reclaimable "
            f"FROM ({use()}) AS u INNER JOIN (SELECT ns, workload, container, max(v) AS req, uniqExact(pod) AS replicas FROM ({spec(resource)}) "
            f"GROUP BY ns, workload, container) AS s ON s.ns = u.ns AND s.workload = u.workload AND s.container = u.container "
            f"WHERE s.req > 0 ORDER BY reclaimable DESC")

def without_request(resource, use, live_metric):
    """Containers running now that set no request for the resource, with their use over the time range."""
    live = (f"SELECT ns, {WORKLOAD} AS workload, container FROM (SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, "
            f"Attributes['container'] AS container FROM {TABLE} WHERE {CAD} AND MetricName = '{live_metric}' AND {NOW5} "
            f"GROUP BY ns, pod, container) AS c LEFT JOIN ({OWNERS}) AS o USING (ns, pod)")
    return (f"SELECT u.ns AS namespace, u.workload AS workload, u.container AS container, u.avg AS average, u.p95 AS p95, u.peak AS peak "
            f"FROM ({use()}) AS u WHERE (u.ns, u.workload, u.container) IN ({live}) AND (u.ns, u.workload, u.container) NOT IN "
            f"(SELECT ns, workload, container FROM ({spec(resource)}) WHERE v > 0) ORDER BY peak DESC")

MEM_LIVE, CPU_LIVE = "container_memory_working_set_bytes", "container_cpu_usage_seconds_total"
# Working set of every container now, for the cluster's memory in use
MEM_NOW = (f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {CAD} AND MetricName = '{MEM_LIVE}' AND {NOW5} "
           f"GROUP BY Attributes['namespace'], Attributes['pod'], Attributes['container'])")

def share_cell(red_at):
    return [{"id": "unit", "value": "percentunit"}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
            {"id": "thresholds", "value": steps((None, "blue"), (0.5, "green"), (red_at, "red"))}, {"id": "decimals", "value": 0}]

def by_name(name, props):
    return {"matcher": {"id": "byName", "options": name}, "properties": props}

def unit_cols(names, unit):
    return [by_name(n, [{"id": "unit", "value": unit}]) for n in names]

b = Builder()
y = 0
b.row("Cluster", y); y += 1
b.stat("Memory requested", f"SELECT sum(v) FROM ({spec('memory')})", "bytes", 0, y,
       desc="Memory the scheduler has set aside for running pods, whether they use it or not")
b.stat("Memory in use", MEM_NOW, "bytes", 4, y, desc="Working set of every container right now")
b.stat("Memory reclaimable", f"SELECT sum(reclaimable) FROM ({per_container('memory', mem_use)})", "bytes", 8, y,
       thresholds=steps((None, "green"), (1073741824, "orange")),
       desc="Requests above 125% of each container's peak in the time range, summed over replicas. Judge over a range that includes busy periods")
b.stat("Memory used without a request", f"SELECT sum(peak) FROM ({without_request('memory', mem_use, MEM_LIVE)})", "bytes", 12, y,
       thresholds=steps((None, "green"), (1073741824, "orange")),
       desc="Peak use of running containers that set no memory request. The scheduler doesn't account for this memory at all")
b.stat("CPU requested", f"SELECT sum(v) FROM ({spec('cpu')})", "none", 16, y, decimals=2, desc="Cores")
b.stat("CPU reclaimable", f"SELECT sum(reclaimable) FROM ({per_container('cpu', cpu_use)})", "none", 20, y, decimals=2,
       desc="Cores requested above 125% of each container's peak in the time range, summed over replicas")
y += 4

b.row("Nodes", y); y += 1
ALLOC = (f"SELECT Attributes['node'] AS node, argMaxIf(Value, TimeUnix, Attributes['resource'] = 'memory') AS mem, "
         f"argMaxIf(Value, TimeUnix, Attributes['resource'] = 'cpu') AS cpu FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_node_status_allocatable' "
         f"AND Attributes['resource'] IN ('memory', 'cpu') AND {NOW5} GROUP BY node")
NE = "ServiceName = 'prometheus-node-exporter' AND Attributes['node'] != ''"
NODE_USE = (f"SELECT m.node AS node, m.mem AS mem, c.cpu AS cpu FROM (SELECT Attributes['node'] AS node, argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemTotal_bytes') "
            f"- argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemAvailable_bytes') AS mem FROM {TABLE} WHERE {NE} AND MetricName IN "
            f"('node_memory_MemTotal_bytes', 'node_memory_MemAvailable_bytes') AND {NOW5} GROUP BY node) AS m LEFT JOIN "
            f"(SELECT node, sum(busy) AS cpu FROM (SELECT Attributes['node'] AS node, (max(Value) - min(Value)) / nullIf(dateDiff('second', min(TimeUnix), max(TimeUnix)), 0) AS busy "
            f"FROM {TABLE} WHERE {NE} AND MetricName = 'node_cpu_seconds_total' AND Attributes['mode'] != 'idle' AND {NOW5} GROUP BY node, cityHash64(Attributes)) GROUP BY node) AS c USING (node)")
def node_totals(metric):
    return (f"SELECT node, sumIf(v, r = 'memory') AS mem, sumIf(v, r = 'cpu') AS cpu FROM (SELECT node, 'memory' AS r, v FROM ({spec('memory', metric)}) "
            f"UNION ALL SELECT node, 'cpu' AS r, v FROM ({spec('cpu', metric)})) GROUP BY node")
b.table("Nodes",
        f"SELECT a.node AS node, a.mem AS memory, r.mem / a.mem AS memory_requested, l.mem / a.mem AS memory_limits, u.mem / a.mem AS memory_used, "
        f"a.cpu AS cores, r.cpu / a.cpu AS cpu_requested, l.cpu / a.cpu AS cpu_limits, u.cpu / a.cpu AS cpu_used FROM ({ALLOC}) AS a "
        f"LEFT JOIN ({node_totals('kube_pod_container_resource_requests')}) AS r USING (node) "
        f"LEFT JOIN ({node_totals('kube_pod_container_resource_limits')}) AS l USING (node) LEFT JOIN ({NODE_USE}) AS u USING (node) ORDER BY node",
        0, y, w=24, h=5, desc="Shares of each node's allocatable memory and CPU. The scheduler places pods by requests; limits over 100% mean the node is overcommitted if pods use their limits",
        overrides=[by_name("memory", [{"id": "unit", "value": "bytes"}]), by_name("cores", [{"id": "decimals", "value": 2}]),
                   *[by_name(n, share_cell(0.9)) for n in ("memory_requested", "memory_used", "cpu_requested", "cpu_used")],
                   *[by_name(n, share_cell(1.0)) for n in ("memory_limits", "cpu_limits")]])
y += 5

for res, use, unit, live, h in (("memory", mem_use, "bytes", MEM_LIVE, 12), ("cpu", cpu_use, "none", CPU_LIVE, 12)):
    title = "Memory" if res == "memory" else "CPU"
    b.row(title, y); y += 1
    cols = ["request", "average", "p95", "peak", "reclaimable"]
    extra = [] if unit == "bytes" else [by_name(n, [{"id": "decimals", "value": 3}]) for n in cols]
    b.table(f"{title} requests against use", per_container(res, use), 0, y, w=16, h=h,
            desc=f"Per replica, over the time range. peak_share above 100% means the container uses more than it requests, so the scheduler "
                 f"underestimates it. reclaimable is the request above 125% of peak, summed over replicas" + ("" if unit == "bytes" else ". CPU in cores"),
            overrides=[*unit_cols(cols, unit), *extra, by_name("peak_share", share_cell(1.0))])
    b.table(f"{title}: no request set", without_request(res, use, live), 16, y, w=8, h=h,
            desc="Running containers without a request. They're scheduled as if they need nothing",
            overrides=[*unit_cols(["average", "p95", "peak"], unit), *([] if unit == "bytes" else [by_name(n, [{"id": "decimals", "value": 3}]) for n in ("average", "p95", "peak")])])
    y += h

write(dashboard("k8s-rightsizing-clickhouse", "Kubernetes / Right-sizing",
                "Resource requests and limits against actual use, per container and per node, from kube-state-metrics, cAdvisor and node-exporter in ClickHouse",
                ["kubernetes", "resources", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
