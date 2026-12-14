"""Generates the live service map: where requests come from, the gateway, each app, and where it runs, as a node graph."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

LOGS = "default.otel_logs"
KSM = "ServiceName = 'kube-state-metrics'"
GW = "LogAttributes['job'] = 'kgateway-system/kgateway-proxy' AND isValidJSON(Body) AND JSONHas(Body, 'client') AND $__timeFilter(Timestamp)"
IP, UA = "JSONExtractString(Body, 'client')", "JSONExtractString(Body, 'user_agent')"
BACKEND = "JSONExtractString(Body, 'backendCluster')"
# Apps behind the zimaboard chart's proxies run on other machines; everything else is a namespace in the cluster
OFF_CLUSTER = {"thinkcentre": "ThinkCentre", "homeassistant": "Home Assistant box"}
SECONDS = "greatest(dateDiff('second', $__fromTime, $__toTime), 1)"

# One row per request: where it came from, the app it reached, its status and duration
REQUESTS = (f"SELECT multiIf({UA} LIKE 'Blackbox Exporter%', 'Uptime probes', NOT isIPv4String({IP}), 'Unknown', "
            f"isIPAddressInRange({IP}, '10.0.0.0/8'), 'Cluster', isIPAddressInRange({IP}, '192.168.0.0/16') OR isIPAddressInRange({IP}, '172.16.0.0/12'), "
            f"'Home network', 'Internet') AS source, splitByChar('_', {BACKEND})[2] AS ns, if(ns = 'zimaboard', splitByChar('_', {BACKEND})[3], ns) AS app, "
            f"JSONExtractUInt(Body, 'response_code') AS code, JSONExtractFloat(Body, 'total_duration') AS ms FROM {LOGS} WHERE {GW} AND {BACKEND} != '' "
            # The probes reach every app once a minute, which drowns out real use unless asked for
            f"AND ('${{probes}}' = 'shown' OR {UA} NOT LIKE 'Blackbox Exporter%')")
HOST = (f"multiIf(" + ", ".join(f"app = '{k}', '{v}'" for k, v in OFF_CLUSTER.items()) + ", ns = 'zimaboard', 'Zimaboard', 'cluster')")
# The node each namespace's pods run on
PLACEMENT = (f"SELECT Attributes['namespace'] AS ns, Attributes['node'] AS node, uniqExact(Attributes['pod']) AS pods FROM {TABLE} WHERE {KSM} "
             f"AND MetricName = 'kube_pod_info' AND {LATEST} GROUP BY ns, node")
POSTGRES = f"SELECT DISTINCT Attributes['namespace'] AS ns FROM {TABLE} WHERE MetricName = 'cnpg_collector_up' AND {LATEST}"
RATE = f"concat(toString(round(count() / {SECONDS} * 60, 1)), ' req/min')"

def node(id_, title, subtitle, main, secondary, ok="1", errors="0"):
    return (f"{id_} AS id, {title} AS title, {subtitle} AS subtitle, {main} AS mainstat, {secondary} AS secondarystat, "
            f"toFloat64({ok}) AS arc__ok, toFloat64({errors}) AS arc__errors")

NODES = " UNION ALL ".join([
    f"SELECT {node('concat(' + chr(39) + 'src:' + chr(39) + ', source)', 'source', chr(39) + 'source' + chr(39), RATE, 'concat(toString(uniqExact(app)), ' + chr(39) + ' apps' + chr(39) + ')')} "
    f"FROM ({REQUESTS}) GROUP BY source",
    f"SELECT {node(chr(39) + 'gateway' + chr(39), chr(39) + 'Gateway' + chr(39), chr(39) + 'kgateway' + chr(39), RATE, 'concat(toString(round(quantile(0.95)(ms))), ' + chr(39) + ' ms p95' + chr(39) + ')', 'countIf(code < 500) / count()', 'countIf(code >= 500) / count()')} "
    f"FROM ({REQUESTS})",
    f"SELECT {node('concat(' + chr(39) + 'app:' + chr(39) + ', app)', 'app', 'any(' + HOST + ')', RATE, 'concat(toString(round(quantile(0.95)(ms))), ' + chr(39) + ' ms p95' + chr(39) + ')', 'countIf(code < 500) / count()', 'countIf(code >= 500) / count()')} "
    f"FROM ({REQUESTS}) GROUP BY app",
    f"SELECT {node('concat(' + chr(39) + 'host:' + chr(39) + ', node)', 'node', chr(39) + 'Kubernetes node' + chr(39), 'concat(toString(sum(pods)), ' + chr(39) + ' pods' + chr(39) + ')', chr(39) + chr(39))} "
    f"FROM ({PLACEMENT}) WHERE ns IN (SELECT ns FROM ({REQUESTS})) GROUP BY node",
    f"SELECT {node('concat(' + chr(39) + 'host:' + chr(39) + ', h)', 'h', chr(39) + 'outside the cluster' + chr(39), chr(39) + chr(39), chr(39) + chr(39))} "
    f"FROM (SELECT DISTINCT {HOST} AS h FROM ({REQUESTS}) WHERE ns = 'zimaboard')",
    f"SELECT {node('concat(' + chr(39) + 'pg:' + chr(39) + ', ns)', 'concat(ns, ' + chr(39) + ' Postgres' + chr(39) + ')', chr(39) + 'CloudNativePG' + chr(39), chr(39) + chr(39), chr(39) + chr(39))} "
    # Only the databases of apps on the map, so none float unconnected
    f"FROM ({POSTGRES}) WHERE ns IN (SELECT ns FROM ({REQUESTS}))",
])

def edge(id_, src, dst, main, thickness):
    return f"{id_} AS id, {src} AS source, {dst} AS target, {main} AS mainstat, toFloat64({thickness}) AS thickness"

THICK = f"least(1 + log2(count() / {SECONDS} * 60 + 1), 8)"
EDGES = " UNION ALL ".join([
    f"SELECT {edge('concat(source, ' + chr(39) + '>gateway' + chr(39) + ')', 'concat(' + chr(39) + 'src:' + chr(39) + ', source)', chr(39) + 'gateway' + chr(39), RATE, THICK)} "
    f"FROM ({REQUESTS}) GROUP BY source",
    f"SELECT {edge('concat(' + chr(39) + 'gateway>' + chr(39) + ', app)', chr(39) + 'gateway' + chr(39), 'concat(' + chr(39) + 'app:' + chr(39) + ', app)', RATE, THICK)} "
    f"FROM ({REQUESTS}) GROUP BY app",
    # Each cluster app to the node its pods run on, and the proxied apps to their machines
    f"SELECT {edge('concat(a.app, ' + chr(39) + '>' + chr(39) + ', p.node)', 'concat(' + chr(39) + 'app:' + chr(39) + ', a.app)', 'concat(' + chr(39) + 'host:' + chr(39) + ', p.node)', 'concat(toString(p.pods), ' + chr(39) + ' pods' + chr(39) + ')', '1')} "
    f"FROM (SELECT DISTINCT app, ns FROM ({REQUESTS}) WHERE ns != 'zimaboard') AS a INNER JOIN ({PLACEMENT}) AS p ON p.ns = a.ns",
    f"SELECT {edge('concat(app, ' + chr(39) + '>host' + chr(39) + ')', 'concat(' + chr(39) + 'app:' + chr(39) + ', app)', 'concat(' + chr(39) + 'host:' + chr(39) + ', host)', chr(39) + chr(39), '1')} "
    f"FROM (SELECT DISTINCT app, {HOST} AS host FROM ({REQUESTS}) WHERE ns = 'zimaboard')",
    f"SELECT {edge('concat(a.app, ' + chr(39) + '>pg' + chr(39) + ')', 'concat(' + chr(39) + 'app:' + chr(39) + ', a.app)', 'concat(' + chr(39) + 'pg:' + chr(39) + ', a.ns)', chr(39) + chr(39), '1')} "
    f"FROM (SELECT DISTINCT app, ns FROM ({REQUESTS}) WHERE ns != 'zimaboard') AS a INNER JOIN ({POSTGRES}) AS g ON g.ns = a.ns",
])

PROBES = {"name": "probes", "label": "Uptime probes", "type": "custom", "query": "hidden,shown", "multi": False, "includeAll": False,
          "current": {"text": "hidden", "value": "hidden"}, "options": [{"text": v, "value": v, "selected": v == "hidden"} for v in ("hidden", "shown")],
          "description": "Show the requests Alloy's uptime probes make, which reach every app once a minute"}

b = Builder()
nodes_t, edges_t = target(NODES, 1), target(EDGES, 1)
nodes_t["refId"], edges_t["refId"] = "nodes", "edges"
b.panels.append({
    "id": b.nid(), "type": "nodeGraph", "title": "Service map", "datasource": DS, "gridPos": {"x": 0, "y": 0, "w": 24, "h": 26},
    "description": "Requests through the gateway in the time range: where they come from, which app they reach, and where it runs. "
                   "Edge thickness follows request rate; each app's ring shows the share answered without a server error",
    "targets": [nodes_t, edges_t],
    "fieldConfig": {"defaults": {}, "overrides": [
        by_name("arc__ok", {"id": "color", "value": fixed(GOOD)}, {"id": "displayName", "value": "answered"}),
        by_name("arc__errors", {"id": "color", "value": fixed(CRITICAL)}, {"id": "displayName", "value": "server errors"})]},
    "options": {"layoutAlgorithm": "layered", "zoomMode": "cooperative", "nodes": {}, "edges": {}}})

write(dashboard("service-map", "Services / Service map", "A live map of requests through the gateway to each app and where it runs, from the gateway's access logs and kube-state-metrics",
                ["services", "gateway", "clickhouse"], [var_ds(), PROBES], b.panels, time_from="now-1h"))
