"""Generates the gateway traffic dashboard from kgateway's JSON access logs."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

LOGS = "default.otel_logs"
GW = "LogAttributes['job'] = 'kgateway-system/kgateway-proxy' AND isValidJSON(Body)"
HOST = "replaceRegexpOne(JSONExtractString(Body, 'authority'), ':[0-9]+$', '')"
CODE = "JSONExtractUInt(Body, 'response_code')"
DUR = "JSONExtractFloat(Body, 'total_duration') / 1000"
SENT = "JSONExtractUInt(Body, 'bytes_sent')"
APP_NS = "splitByChar('_', JSONExtractString(Body, 'backendCluster'))[2]"
PATH = "splitByChar('?', JSONExtractString(Body, 'path'))[1]"
SEL = f"{GW} AND $__timeFilter(Timestamp) AND {HOST} IN (${{host:singlequote}})"
# WebSocket upgrades (101) and ArgoCD's event streams last as long as the connection, so they'd swamp request latency
TIMED = f"{CODE} != 101 AND {PATH} NOT LIKE '/api/v1/stream/%'"
CLASS = f"concat(toString(intDiv({CODE}, 100)), 'xx')"
CLASS_COLOURS = {"2xx": "green", "3xx": "blue", "4xx": "orange", "5xx": "red", "0xx": "purple", "1xx": "text"}

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

b = Builder()
y = 0
b.row("Traffic", y); y += 1
b.stat("Requests per minute", f"SELECT count() / greatest(dateDiff('minute', $__fromTime, $__toTime), 1) FROM {LOGS} WHERE {SEL}", "short", 0, y, decimals=1)
b.stat("Server errors", f"SELECT countIf({CODE} >= 500) / nullIf(count(), 0) FROM {LOGS} WHERE {SEL}", "percentunit", 4, y, decimals=2,
       thresholds=steps((None, "green"), (0.01, "orange"), (0.05, "red")), desc="Share of responses that were 5xx")
b.stat("Client errors", f"SELECT countIf({CODE} BETWEEN 400 AND 499) / nullIf(count(), 0) FROM {LOGS} WHERE {SEL}", "percentunit", 8, y, decimals=1,
       thresholds=steps((None, "green"), (0.1, "orange"), (0.25, "red")), desc="Share of responses that were 4xx, such as not found or unauthorised")
b.stat("95th percentile latency", f"SELECT quantile(0.95)({DUR}) FROM {LOGS} WHERE {SEL} AND {TIMED}", "s", 12, y, decimals=2,
       thresholds=steps((None, "green"), (1, "orange"), (3, "red")), desc="Time from receiving the request to finishing the response, excluding WebSocket upgrades and event streams")
b.stat("Data sent", f"SELECT sum({SENT}) FROM {LOGS} WHERE {SEL}", "bytes", 16, y, desc="Response bytes in the time range")
b.stat("Hosts", f"SELECT uniqExact({HOST}) FROM {LOGS} WHERE {SEL}", "none", 20, y)
y += 4
b.ts("Requests by host",
     f"SELECT $__timeInterval(Timestamp) AS t, {HOST} AS g, count() / ($__interval_s) AS value FROM {LOGS} WHERE {SEL} "
     f"AND {HOST} IN (SELECT {HOST} FROM {LOGS} WHERE {SEL} GROUP BY 1 ORDER BY count() DESC LIMIT 10) GROUP BY t, g ORDER BY t",
     "reqps", 0, y, stack=True, desc="The 10 busiest hosts in the time range")
b.ts("Responses by status",
     f"SELECT $__timeInterval(Timestamp) AS t, {CLASS} AS g, count() / ($__interval_s) AS value FROM {LOGS} WHERE {SEL} GROUP BY t, g ORDER BY t",
     "reqps", 12, y, stack=True,
     overrides=[{"matcher": {"id": "byName", "options": c}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": col}}]}
                for c, col in CLASS_COLOURS.items()])
y += 8
b.ts("Latency",
     union(*[f"SELECT $__timeInterval(Timestamp) AS t, '{n}' AS g, quantile({q})({DUR}) AS value FROM {LOGS} WHERE {SEL} AND {TIMED} GROUP BY t"
             for n, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))]),
     "s", 0, y, desc="Excluding WebSocket upgrades and event streams")
b.ts("Server errors by host",
     f"SELECT $__timeInterval(Timestamp) AS t, {HOST} AS g, count() AS value FROM {LOGS} WHERE {SEL} AND {CODE} >= 500 GROUP BY t, g ORDER BY t",
     "short", 12, y, bars=True, legend_calcs=("sum",))
y += 8

b.row("By app", y); y += 1
b.table("Hosts",
        f"SELECT {HOST} AS host, any({APP_NS}) AS namespace, count() AS requests, countIf({CODE} BETWEEN 400 AND 499) AS client_errors, "
        f"countIf({CODE} >= 500) AS server_errors, server_errors / requests AS error_share, quantileIf(0.5)({DUR}, {TIMED}) AS p50, "
        f"quantileIf(0.95)({DUR}, {TIMED}) AS p95, sum({SENT}) AS sent FROM {LOGS} WHERE {SEL} GROUP BY host ORDER BY requests DESC",
        0, y, w=24, h=10, desc="Namespace is taken from the backend each host routes to",
        overrides=[
            {"matcher": {"id": "byName", "options": "error_share"}, "properties": [
                {"id": "unit", "value": "percentunit"}, {"id": "decimals", "value": 2}, {"id": "displayName", "value": "5xx share"},
                {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "thresholds", "value": steps((None, "green"), (0.01, "orange"), (0.05, "red"))}]},
            *[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "s"}, {"id": "decimals", "value": 3}]} for n in ("p50", "p95")],
            {"matcher": {"id": "byName", "options": "sent"}, "properties": [{"id": "unit", "value": "bytes"}]},
            {"matcher": {"id": "byName", "options": "server_errors"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "thresholds", "value": red_above(1)}]}],
        sort=[{"displayName": "requests", "desc": True}])
y += 10
b.table("Failing requests",
        f"SELECT {HOST} AS host, JSONExtractString(Body, 'method') AS method, {PATH} AS path, {CODE} AS code, count() AS requests, max(Timestamp) AS last_seen "
        f"FROM {LOGS} WHERE {SEL} AND {CODE} >= 500 GROUP BY host, method, path, code ORDER BY requests DESC LIMIT 30",
        0, y, w=12, h=10, desc="5xx responses, with query strings removed from paths")
b.table("Slowest paths",
        f"SELECT {HOST} AS host, {PATH} AS path, count() AS requests, quantile(0.5)({DUR}) AS p50, quantile(0.95)({DUR}) AS p95 "
        f"FROM {LOGS} WHERE {SEL} AND {TIMED} GROUP BY host, path HAVING requests >= 5 ORDER BY p95 DESC LIMIT 30",
        12, y, w=12, h=10, desc="Paths with at least 5 requests in the time range, by 95th percentile latency",
        overrides=[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "s"}, {"id": "decimals", "value": 3}]} for n in ("p50", "p95")])

host_sql = f"SELECT DISTINCT {HOST} FROM {LOGS} WHERE {GW} AND $__timeFilter(Timestamp) ORDER BY 1"
write(dashboard("gateway-clickhouse", "Observability / Gateway", "Requests through kgateway, from its access logs in ClickHouse",
                ["gateway", "kgateway", "clickhouse"], [var_ds(), var_query("host", host_sql, "Host")], b.panels, time_from="now-6h"))
