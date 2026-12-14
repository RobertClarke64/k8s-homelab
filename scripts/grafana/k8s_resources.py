"""Generates the Kubernetes resources dashboard (ClickHouse, cAdvisor metrics via Alloy)."""
import json, sys

DS = {"type": "grafana-clickhouse-datasource", "uid": "${datasource}"}
TABLE = "default.otel_metrics_gauge"
CADVISOR = "ServiceName = 'cadvisor_k8s_pods'"
SEL = "Attributes['namespace'] IN (${namespace:singlequote}) AND Attributes['pod'] IN (${pod:singlequote})"
CONTAINER = "Attributes['container'] NOT IN ('', 'POD')"
NETWORK = "Attributes['pod'] != '' AND Attributes['interface'] != 'lo'"

def where(metric, scope):
    return f"{CADVISOR} AND MetricName = '{metric}' AND $__timeFilter(TimeUnix) AND {scope} AND {SEL}"

def rate_sql(metric, group, scope=CONTAINER, scale=""):
    """Per-second rate of a counter stored as a gauge, summed by group. Resets count from zero."""
    return (
        f"WITH per AS (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, cityHash64(Attributes) AS s, max(Value) AS v "
        f"FROM {TABLE} WHERE {where(metric, scope)} GROUP BY t, g, s) "
        f"SELECT t, g, sum(r){scale} AS value FROM (SELECT t, g, if(v >= pv, v - pv, v) / dateDiff('second', pt, t) AS r, pt "
        f"FROM (SELECT t, g, v, lagInFrame(v) OVER w AS pv, lagInFrame(t) OVER w AS pt FROM per "
        f"WINDOW w AS (PARTITION BY s ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW))) "
        f"WHERE pt > toDateTime(0) GROUP BY t, g ORDER BY t"
    )

def gauge_sql(metric, group, scope=CONTAINER):
    """Gauge averaged per series per interval, summed by group."""
    return (
        f"SELECT t, g, sum(v) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, cityHash64(Attributes) AS s, avg(Value) AS v "
        f"FROM {TABLE} WHERE {where(metric, scope)} GROUP BY t, g, s) GROUP BY t, g ORDER BY t"
    )

def target(sql, fmt=0):
    return {"refId": "A", "datasource": DS, "editorType": "sql", "format": fmt,
            "queryType": "timeseries" if fmt == 0 else "table", "rawSql": sql}

_id = [0]
def nid():
    _id[0] += 1
    return _id[0]

def ts(title, sql, unit, x, y, w=12, h=8, stack=True, desc=""):
    return {"id": nid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "interval": "1m", "targets": [target(sql)],
            "fieldConfig": {"defaults": {"unit": unit, "min": 0, "custom": {
                "drawStyle": "line", "lineWidth": 1, "fillOpacity": 25 if stack else 0, "showPoints": "never",
                "stacking": {"mode": "normal" if stack else "none", "group": "A"}},
                "displayName": "${__field.labels.g}"}, "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["mean", "max"],
                                   "sortBy": "Max", "sortDesc": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}}}

def stat(title, sql, unit, x, y, w=4, h=4, fmt=0, reduce="lastNotNull", desc="", thresholds=None):
    return {"id": nid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "interval": "1m", "targets": [target(sql, fmt)],
            "fieldConfig": {"defaults": {"unit": unit, "decimals": 2,
                "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "blue", "value": None}]}}, "overrides": []},
            "options": {"reduceOptions": {"calcs": [reduce], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "area", "textMode": "value"}}

def table(title, sql, x, y, w=24, h=9, overrides=None, desc="", sort=None):
    return {"id": nid(), "type": "table", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql, 1)],
            "fieldConfig": {"defaults": {"custom": {"filterable": True}}, "overrides": overrides or []},
            "options": {"showHeader": True, "sortBy": sort or []}}

def row(title, y):
    return {"id": nid(), "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []}

def unit_override(field, unit, extra=None):
    props = [{"id": "unit", "value": unit}] + (extra or [])
    return {"matcher": {"id": "byName", "options": field}, "properties": props}

NS = "Attributes['namespace']"
POD = "concat(Attributes['namespace'], '/', Attributes['pod'])"
TOTAL = "'total'"
# Node capacity metrics are only exported now and then, so look back a day for the latest value
CAPACITY = (f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {CADVISOR} AND MetricName = '{{m}}' "
            f"AND TimeUnix BETWEEN $__toTime - INTERVAL 1 DAY AND $__toTime GROUP BY Attributes['node'])")
LATEST = f"TimeUnix BETWEEN $__toTime - INTERVAL 5 MINUTE AND $__toTime"

panels = []
y = 0
panels.append(row("Overview", y)); y += 1
panels += [
    stat("CPU used", rate_sql("container_cpu_usage_seconds_total", TOTAL), "short", 0, y, desc="Cores in use by containers in the selected namespaces and pods"),
    stat("CPU capacity", CAPACITY.format(m="machine_cpu_cores"), "short", 4, y, fmt=1, desc="Cores on the nodes cAdvisor reports from"),
    stat("Memory used", gauge_sql("container_memory_working_set_bytes", TOTAL), "bytes", 8, y, desc="Working set of containers in the selected namespaces and pods"),
    stat("Memory capacity", CAPACITY.format(m="machine_memory_bytes"), "bytes", 12, y, fmt=1),
    stat("Pods", f"SELECT uniqExact(Attributes['namespace'], Attributes['pod']) FROM {TABLE} WHERE {CADVISOR} "
                 f"AND MetricName = 'container_memory_working_set_bytes' AND {LATEST} AND {CONTAINER} AND {SEL}",
         "none", 16, y, fmt=1, desc="Pods with a running container in the last 5 minutes"),
    stat("OOM kills", f"SELECT sum(d) FROM (SELECT max(Value) - min(Value) AS d FROM {TABLE} WHERE {where('container_oom_events_total', CONTAINER)} "
                      f"GROUP BY cityHash64(Attributes))", "none", 20, y, fmt=1,
         desc="Out-of-memory kills inside containers during the time range. Kills by the Talos OOM controller of a whole pod don't count here",
         thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "red", "value": 1}]}),
]
y += 4

panels.append(row("CPU", y)); y += 1
panels += [
    ts("CPU by namespace", rate_sql("container_cpu_usage_seconds_total", NS), "short", 0, y),
    ts("CPU by pod", rate_sql("container_cpu_usage_seconds_total", POD), "short", 12, y, stack=False),
]
y += 8
panels += [ts("CPU throttling by pod", rate_sql("container_cpu_cfs_throttled_seconds_total", POD), "s", 0, y, w=24, stack=False,
              desc="Seconds per second a pod's containers were held back by their CPU limit")]
y += 8

panels.append(row("Memory", y)); y += 1
panels += [
    ts("Memory by namespace", gauge_sql("container_memory_working_set_bytes", NS), "bytes", 0, y),
    ts("Memory by pod", gauge_sql("container_memory_working_set_bytes", POD), "bytes", 12, y, stack=False),
]
y += 8
panels += [table(
    "Memory against limits",
    f"SELECT Attributes['namespace'] AS namespace, Attributes['pod'] AS pod, Attributes['container'] AS container, "
    f"argMaxIf(Value, TimeUnix, MetricName = 'container_memory_working_set_bytes') AS working_set, "
    f"argMaxIf(Value, TimeUnix, MetricName = 'container_spec_memory_limit_bytes') AS lim, "
    f"if(lim > 0, working_set / lim, NULL) AS of_limit "
    f"FROM {TABLE} WHERE {CADVISOR} AND MetricName IN ('container_memory_working_set_bytes', 'container_spec_memory_limit_bytes') "
    f"AND {LATEST} AND {CONTAINER} AND {SEL} GROUP BY namespace, pod, container ORDER BY working_set DESC",
    0, y, h=10,
    desc="Latest working set per container. An empty limit means the container has none and can use any free memory on the node",
    overrides=[unit_override("working_set", "bytes"),
               {"matcher": {"id": "byName", "options": "lim"}, "properties": [{"id": "unit", "value": "bytes"}, {"id": "displayName", "value": "limit"},
                                                                              {"id": "noValue", "value": "none"}]},
               unit_override("of_limit", "percentunit", [
                   {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "max", "value": 1}, {"id": "min", "value": 0},
                   {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 0.8}, {"color": "red", "value": 0.95}]}}])],
    sort=[{"displayName": "working_set", "desc": True}])]
y += 10

panels.append(row("Pressure", y)); y += 1
panels += [
    ts("I/O stall by pod", rate_sql("container_pressure_io_stalled_seconds_total", POD), "percentunit", 0, y, stack=False,
       desc="Share of time all of a pod's tasks were stalled on I/O. Sustained high values slow the pod and can push the node into memory pressure"),
    ts("Memory stall by pod", rate_sql("container_pressure_memory_stalled_seconds_total", POD), "percentunit", 12, y, stack=False,
       desc="Share of time all of a pod's tasks were stalled waiting for memory, including re-reading evicted pages. A pod near its memory limit shows up here first"),
]
y += 8

panels.append(row("Disk and network", y)); y += 1
panels += [
    ts("Disk reads by namespace", rate_sql("container_fs_reads_bytes_total", NS), "Bps", 0, y),
    ts("Disk writes by namespace", rate_sql("container_fs_writes_bytes_total", NS), "Bps", 12, y),
]
y += 8
panels += [
    ts("Network receive by namespace", rate_sql("container_network_receive_bytes_total", NS, scope=NETWORK), "Bps", 0, y),
    ts("Network transmit by namespace", rate_sql("container_network_transmit_bytes_total", NS, scope=NETWORK), "Bps", 12, y),
]

def var_query(name, sql, label, depends=False):
    return {"name": name, "label": label, "type": "query", "datasource": DS, "query": sql, "definition": sql,
            "refresh": 2, "multi": True, "includeAll": True, "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            "sort": 1}

ns_sql = (f"SELECT DISTINCT Attributes['namespace'] FROM {TABLE} WHERE {CADVISOR} AND MetricName = 'container_memory_working_set_bytes' "
          f"AND $__timeFilter(TimeUnix) AND Attributes['namespace'] != '' ORDER BY 1")
pod_sql = (f"SELECT DISTINCT Attributes['pod'] FROM {TABLE} WHERE {CADVISOR} AND MetricName = 'container_memory_working_set_bytes' "
           f"AND $__timeFilter(TimeUnix) AND Attributes['namespace'] IN (${{namespace:singlequote}}) AND Attributes['pod'] != '' ORDER BY 1")

dashboard = {
    "uid": "k8s-resources-clickhouse",
    "title": "Kubernetes / Resources",
    "description": "Container CPU, memory, pressure, disk and network from cAdvisor, stored in ClickHouse",
    "tags": ["kubernetes", "clickhouse"],
    "editable": True,
    "graphTooltip": 1,
    "schemaVersion": 41,
    "time": {"from": "now-3h", "to": "now"},
    "refresh": "1m",
    "templating": {"list": [
        {"name": "datasource", "label": "Data source", "type": "datasource", "query": "grafana-clickhouse-datasource",
         "current": {"text": "clickhouse", "value": "clickhouse"}, "hide": 0},
        var_query("namespace", ns_sql, "Namespace"),
        var_query("pod", pod_sql, "Pod"),
    ]},
    "annotations": {"list": []},
    "panels": panels,
}
json.dump(dashboard, sys.stdout, indent=2)
sys.stdout.write("\n")
