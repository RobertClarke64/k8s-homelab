"""Generates the Kubernetes API server dashboard."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

AS = "ServiceName = 'apiserver'"
# Watches and proxied connections stay open, so their durations aren't request latency
SHORT = "Attributes['verb'] NOT IN ('WATCH', 'CONNECT')"
REQ = "MetricName = 'apiserver_request_total'"
DUR = "MetricName IN ('apiserver_request_duration_seconds_sum', 'apiserver_request_duration_seconds_count')"

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

def avg_latency(group, scope=f"{AS} AND {SHORT}"):
    return (f"SELECT t, g, sumIf(r, endsWith(m, '_sum')) / nullIf(sumIf(r, endsWith(m, '_count')), 0) AS value FROM ({deltas(DUR, group, scope, False)}) "
            f"GROUP BY t, g HAVING value IS NOT NULL ORDER BY t")

def range_total(cond, scope=AS):
    return f"SELECT sum(d) FROM ({range_steps(REQ, scope)}) WHERE {cond}"

CODE = "toUInt16OrZero(aa['code'])"
b = Builder()
y = 0
b.row("Overview", y); y += 1
b.stat("Requests per second", f"SELECT sum(r) FROM ({deltas(REQ, chr(39) + chr(39), AS)}) WHERE t = (SELECT max(t) FROM ({deltas(REQ, chr(39) + chr(39), AS)}))", "reqps", 0, y, decimals=1)
b.stat("Server errors", f"SELECT ({range_total(f'{CODE} >= 500')}) / nullIf(({range_total('1')}), 0)", "percentunit", 4, y, decimals=3,
       thresholds=steps((None, "green"), (0.001, "orange"), (0.01, "red")), desc="Share of requests that returned 5xx in the time range")
b.stat("Throttled", f"{range_total(f'{CODE} = 429').replace('SELECT sum(d)', 'SELECT coalesce(sum(d), 0)')}", "none", 8, y,
       thresholds=red_above(1), desc="Requests rejected with 429 by API priority and fairness")
b.stat("Average latency",
       f"SELECT sumIf(d, endsWith(mm, '_sum')) / nullIf(sumIf(d, endsWith(mm, '_count')), 0) FROM ({range_steps(DUR, AS + ' AND ' + SHORT)})", "s", 12, y, decimals=3,
       thresholds=steps((None, "green"), (0.1, "orange"), (0.5, "red")), desc="Excluding watches and proxied connections")
b.stat("In-flight requests",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {AS} AND MetricName = 'apiserver_current_inflight_requests' AND {LATEST} GROUP BY Attributes['request_kind'])",
       "none", 16, y)
b.stat("Objects stored",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {AS} AND MetricName = 'apiserver_storage_objects' AND {LATEST} GROUP BY Attributes['resource'])",
       "short", 20, y, desc="Objects in etcd across all resource types")
y += 4

b.row("Requests", y); y += 1
b.ts("Requests by verb", f"SELECT t, g, sum(r) AS value FROM ({deltas(REQ, chr(39).join(['Attributes[', 'verb', ']']), AS)}) GROUP BY t, g ORDER BY t", "reqps", 0, y, stack=True)
b.ts("Responses by code",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(REQ, 'concat(substring(Attributes[' + chr(39) + 'code' + chr(39) + '], 1, 1), ' + chr(39) + 'xx' + chr(39) + ')', AS)}) GROUP BY t, g ORDER BY t",
     "reqps", 12, y, stack=True,
     overrides=[{"matcher": {"id": "byName", "options": c}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": col}}]}
                for c, col in (("2xx", "green"), ("3xx", "blue"), ("4xx", "orange"), ("5xx", "red"))])
y += 8
b.ts("Average latency by verb", avg_latency("Attributes['verb']"), "s", 0, y, desc="Excluding watches and proxied connections")
b.ts("Average etcd latency by operation",
     f"SELECT t, g, sumIf(r, endsWith(m, '_sum')) / nullIf(sumIf(r, endsWith(m, '_count')), 0) AS value FROM "
     f"({deltas(chr(39).join(['MetricName IN (', 'etcd_request_duration_seconds_sum', ', ', 'etcd_request_duration_seconds_count', ')']), chr(39).join(['Attributes[', 'operation', ']']), AS, False)}) "
     f"GROUP BY t, g HAVING value IS NOT NULL ORDER BY t", "s", 12, y, desc="Time the API server waits for etcd. Slow etcd slows every request")
y += 8
b.table("Busiest resources",
        f"SELECT concat(if(aa['group'] = '', 'core', aa['group']), '/', aa['resource']) AS resource, aa['verb'] AS verb, sumIf(d, mm = 'apiserver_request_total') AS requests, "
        f"sumIf(d, mm = 'apiserver_request_total' AND toUInt16OrZero(aa['code']) >= 400) AS errors FROM ({range_steps(REQ, AS)}) GROUP BY resource, verb "
        f"ORDER BY requests DESC LIMIT 25", 0, y, w=12, h=10, desc="Requests and 4xx/5xx responses in the time range")
b.table("Slowest resources",
        f"SELECT concat(if(aa['group'] = '', 'core', aa['group']), '/', aa['resource']) AS resource, aa['verb'] AS verb, sumIf(d, endsWith(mm, '_count')) AS requests, "
        f"sumIf(d, endsWith(mm, '_sum')) / nullIf(requests, 0) AS average FROM ({range_steps(DUR, AS + ' AND ' + SHORT)}) GROUP BY resource, verb HAVING requests >= 10 "
        f"ORDER BY average DESC LIMIT 25", 12, y, w=12, h=10, desc="Resources with at least 10 requests in the time range, by average latency",
        overrides=[{"matcher": {"id": "byName", "options": "average"}, "properties": [{"id": "unit", "value": "s"}, {"id": "decimals", "value": 3}]}])
y += 10

b.row("Storage", y); y += 1
b.ts("In-flight requests",
     f"SELECT $__timeInterval(TimeUnix) AS t, Attributes['request_kind'] AS g, max(Value) AS value FROM {TABLE} WHERE {AS} AND MetricName = 'apiserver_current_inflight_requests' "
     f"AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t", "none", 0, y, w=8)
b.table("Objects by resource",
        f"SELECT Attributes['resource'] AS resource, argMax(Value, TimeUnix) AS objects FROM {TABLE} WHERE {AS} AND MetricName = 'apiserver_storage_objects' AND {LATEST} "
        f"GROUP BY resource HAVING objects > 0 ORDER BY objects DESC LIMIT 20", 8, y, w=16, h=8,
        overrides=[{"matcher": {"id": "byName", "options": "objects"}, "properties": [{"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}]}])

write(dashboard("k8s-apiserver-clickhouse", "Kubernetes / API server", "API server request rate, errors, latency and etcd, stored in ClickHouse",
                ["kubernetes", "apiserver", "clickhouse"], [var_ds()], b.panels, time_from="now-6h"))
