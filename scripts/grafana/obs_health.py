"""Generates the observability stack health dashboard: telemetry pipeline, Alloy, ClickHouse, Grafana."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

ALLOY = "ServiceName = 'alloy'"
GRAFANA = "ServiceName = 'grafana'"
PUSH_RECEIVERS = "MetricName IN ('prometheus_receive_http_request_duration_seconds_count', 'loki_source_api_request_duration_seconds_count')"

def metric_log(expr, label, agg="avg"):
    """One series from system.metric_log, which has a row per second."""
    return (f"SELECT $__timeInterval(event_time) AS t, '{label}' AS g, {agg}({expr}) AS value "
            f"FROM system.metric_log WHERE $__timeFilter(event_time) GROUP BY t ORDER BY t")

def async_metric(metric, label):
    return (f"SELECT $__timeInterval(event_time) AS t, '{label}' AS g, avg(value) AS value FROM system.asynchronous_metric_log "
            f"WHERE metric = '{metric}' AND $__timeFilter(event_time) GROUP BY t ORDER BY t")

def latest(metric, scope, agg="sum"):
    return (f"SELECT {agg}(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE MetricName = '{metric}' "
            f"AND {LATEST} AND {scope} GROUP BY cityHash64(Attributes))")

def latest_async(metric):
    return f"SELECT argMax(value, event_time) FROM system.asynchronous_metric_log WHERE metric = '{metric}' AND event_time > $__toTime - INTERVAL 5 MINUTE"

UP_COLOURS = [{"type": "value", "options": {"1": {"text": "up", "color": "green"}, "0": {"text": "down", "color": "red"}}}]

b = Builder()
y = 0
b.row("Telemetry pipeline", y); y += 1
b.stat("Log lines per minute", f"SELECT count() / 5 FROM default.otel_logs WHERE Timestamp BETWEEN $__toTime - INTERVAL 5 MINUTE AND $__toTime",
       "short", 0, y, decimals=0, desc="Log lines stored in ClickHouse, averaged over the last 5 minutes")
b.stat("Metric points per minute", f"SELECT count() / 5 FROM {TABLE} WHERE {LATEST}", "short", 4, y, decimals=0)
b.stat("Scrape targets down",
       f"SELECT countIf(v = 0) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE MetricName = 'up' AND {LATEST} GROUP BY cityHash64(Attributes))",
       "none", 8, y, thresholds=red_above(1), desc="Targets Alloy scraped whose last scrape failed")
b.stat("Rejected pushes", total_increase_sql("prometheus_receive_http_request_duration_seconds_count",
                                             f"{ALLOY} AND Attributes['status_code'] NOT LIKE '2%'"),
       "none", 12, y, thresholds=red_above(1),
       desc="Prometheus remote-write requests to Alloy that failed in the time range. Their samples are lost")
b.stat("Collector export queue",
       f"SELECT sumIf(v, m = 'otelcol_exporter_queue_size') / nullIf(sumIf(v, m = 'otelcol_exporter_queue_capacity'), 0) FROM "
       f"(SELECT MetricName AS m, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE MetricName IN ('otelcol_exporter_queue_size', 'otelcol_exporter_queue_capacity') "
       f"AND {LATEST} AND {ALLOY} GROUP BY m, cityHash64(Attributes))",
       "percentunit", 16, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 0.5}, {"color": "red", "value": 0.9}]},
       desc="How full Alloy's queue to the OTel collector is. Near 100%, Alloy starts dropping data")
b.stat("Alloy config", latest("alloy_config_last_load_successful", ALLOY, "min"), "none", 20, y,
       mappings=[{"type": "value", "options": {"1": {"text": "Loaded", "color": "green"}, "0": {"text": "Failed", "color": "red"}}}],
       desc="Whether Alloy's last config reload succeeded")
y += 4
b.ts("Rows written to ClickHouse by table",
     "SELECT $__timeInterval(event_time) AS t, table AS g, sum(rows) AS value FROM system.part_log "
     "WHERE event_type = 'NewPart' AND database = 'default' AND $__timeFilter(event_time) GROUP BY t, g ORDER BY t",
     "short", 0, y, bars=True, legend_calcs=("sum",))
b.ts("Sent by Alloy to the collector",
     union(rate_sql("otelcol_exporter_sent_log_records_total", "'log records'", ALLOY),
           rate_sql("otelcol_exporter_sent_metric_points_total", "'metric points'", ALLOY)),
     "short", 12, y, desc="Per second")
y += 8
b.ts("Pushes to Alloy by receiver and status",
     f"WITH per AS (SELECT $__timeInterval(TimeUnix) AS t, concat(if(MetricName LIKE 'loki%', 'Loki', 'Prometheus'), ' ', Attributes['status_code']) AS g, "
     f"cityHash64(MetricName, Attributes) AS s, max(Value) AS v FROM {TABLE} WHERE {PUSH_RECEIVERS} AND $__timeFilter(TimeUnix) AND {ALLOY} GROUP BY t, g, s) "
     f"SELECT t, g, sum(r) AS value FROM (SELECT t, g, if(v >= pv, v - pv, v) / dateDiff('second', pt, t) AS r, pt FROM (SELECT t, g, v, "
     f"lagInFrame(v) OVER w AS pv, lagInFrame(t) OVER w AS pt FROM per WINDOW w AS (PARTITION BY s ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW))) "
     f"WHERE pt > toDateTime(0) GROUP BY t, g ORDER BY t",
     "reqps", 0, y, stack=True,
     desc="Requests from systems outside the cluster that push logs and metrics to Alloy. Anything other than 2xx is data that was dropped")
b.table("Scrape targets",
        f"SELECT ServiceName AS target, Attributes['namespace'] AS namespace, Attributes['pod'] AS pod, argMax(Value, TimeUnix) AS up, "
        f"max(TimeUnix) AS last_scrape FROM {TABLE} WHERE MetricName = 'up' AND {LATEST} GROUP BY target, namespace, pod ORDER BY up, target",
        12, y, w=12, h=8,
        overrides=[{"matcher": {"id": "byName", "options": "up"}, "properties": [
            {"id": "mappings", "value": UP_COLOURS}, {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}])
y += 8

b.row("ClickHouse", y); y += 1
b.stat("Memory of limit",
       "SELECT sumIf(value, metric = 'CGroupMemoryUsed') / nullIf(sumIf(value, metric = 'CGroupMemoryTotal'), 0) FROM "
       "(SELECT metric, argMax(value, event_time) AS value FROM system.asynchronous_metric_log WHERE metric IN ('CGroupMemoryUsed', 'CGroupMemoryTotal') "
       "AND event_time > $__toTime - INTERVAL 5 MINUTE GROUP BY metric)", "percentunit", 0, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 0.8}, {"color": "red", "value": 0.9}]},
       desc="Memory the ClickHouse container uses, against its limit. Near the limit it starts re-reading data from disk")
b.stat("Disk used", "SELECT 1 - sum(free_space) / sum(total_space) FROM system.disks", "percentunit", 4, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 0.75}, {"color": "red", "value": 0.9}]},
       desc="Current usage of the ClickHouse data volume")
b.stat("Data stored", latest_async("TotalBytesOfMergeTreeTables"), "bytes", 8, y, desc="Compressed size of all tables")
b.stat("Active parts", latest_async("TotalPartsOfMergeTreeTables"), "none", 12, y)
b.stat("Max parts in a partition", latest_async("MaxPartCountForPartition"), "none", 16, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 150}, {"color": "red", "value": 300}]},
       desc="ClickHouse delays inserts at 1000 parts in one partition and rejects them at 3000. A climbing value means merges can't keep up")
b.stat("Uptime", latest_async("Uptime"), "s", 20, y)
y += 4
b.ts("Memory", union(metric_log("CurrentMetric_MemoryTracking", "tracked by ClickHouse"),
                     async_metric("CGroupMemoryUsed", "container"), async_metric("CGroupMemoryTotal", "limit")),
     "bytes", 0, y)
b.ts("Rows inserted", metric_log("ProfileEvent_InsertedRows", "rows per second"), "short", 12, y)
y += 8
b.ts("Queries", union(metric_log("ProfileEvent_SelectQuery", "select"), metric_log("ProfileEvent_InsertQuery", "insert"),
                      metric_log("ProfileEvent_FailedQuery", "failed")), "qps", 0, y,
     desc="Per second")
b.ts("Merges and insert back-pressure", union(metric_log("CurrentMetric_Merge", "merges running"),
                                              metric_log("ProfileEvent_DelayedInserts", "delayed inserts", "sum"),
                                              metric_log("ProfileEvent_RejectedInserts", "rejected inserts", "sum")), "short", 12, y,
     desc="Delayed or rejected inserts mean too many parts are waiting to merge")
y += 8
b.table("Storage by table",
        "SELECT database, table, sum(rows) AS rows, sum(bytes_on_disk) AS on_disk, sum(data_uncompressed_bytes) AS uncompressed, "
        "round(uncompressed / nullIf(sum(data_compressed_bytes), 0), 1) AS compression, count() AS parts, min(min_time) AS oldest "
        "FROM system.parts WHERE active GROUP BY database, table ORDER BY on_disk DESC",
        0, y, w=12, h=10, overrides=[
            {"matcher": {"id": "byName", "options": "on_disk"}, "properties": [{"id": "unit", "value": "bytes"}]},
            {"matcher": {"id": "byName", "options": "uncompressed"}, "properties": [{"id": "unit", "value": "bytes"}]},
            {"matcher": {"id": "byName", "options": "rows"}, "properties": [{"id": "unit", "value": "short"}]},
            {"matcher": {"id": "byName", "options": "compression"}, "properties": [{"id": "unit", "value": "x"}]}],
        desc="Current size of each table, not limited to the time range")
b.table("Failed queries",
        "SELECT event_time AS time, user, exception_code AS code, substring(exception, 1, 200) AS error, substring(query, 1, 200) AS query "
        "FROM system.query_log WHERE type IN ('ExceptionBeforeStart', 'ExceptionWhileProcessing') AND $__timeFilter(event_time) "
        "ORDER BY event_time DESC LIMIT 50",
        12, y, w=12, h=10, desc="Most recent 50 in the time range")
y += 10

b.row("Grafana", y); y += 1
b.ts("Requests by status code", rate_sql("grafana_http_request_duration_seconds_count", "Attributes['status_code']", GRAFANA), "reqps", 0, y, stack=True)
b.ts("Average response time by handler",
     ratio_sql("grafana_http_request_duration_seconds_sum", "grafana_http_request_duration_seconds_count", "Attributes['handler']", GRAFANA),
     "s", 12, y)
y += 8
for i, (title, metric) in enumerate([("Active users", "grafana_stat_active_users"), ("Dashboards", "grafana_stat_totals_dashboard"),
                                      ("Data sources", "grafana_stat_totals_datasource"), ("Alert rules", "grafana_stat_totals_alert_rules")]):
    b.stat(title, latest(metric, GRAFANA, "max"), "none", i * 6, y, w=6)

write(dashboard("observability-health-clickhouse", "Observability / Stack health",
                "Telemetry pipeline from Alloy into ClickHouse, ClickHouse itself and Grafana",
                ["observability", "clickhouse", "alloy"], [var_ds()], b.panels, time_from="now-3h"))
