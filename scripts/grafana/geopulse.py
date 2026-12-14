"""Generates the Geopulse dashboard from its Quarkus/Micrometer metrics."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

GP = "ServiceName = 'geopulse-backend'"
# Probes and Alloy's scrapes would dominate the request charts
APP_URI = "Attributes['uri'] NOT IN ('/system/health', '/api/prometheus/metrics', '/q/health', '/q/metrics')"

def latest(metric, agg="sum"):
    return (f"SELECT {agg}(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {GP} AND MetricName = '{metric}' AND {LATEST} "
            f"GROUP BY cityHash64(Attributes))")

def avg_seconds(base, group, scope=GP):
    return (f"SELECT t, g, sumIf(r, endsWith(m, '_sum')) / nullIf(sumIf(r, endsWith(m, '_count')), 0) AS value FROM "
            f"({deltas(f'MetricName IN ({chr(39)}{base}_sum{chr(39)}, {chr(39)}{base}_count{chr(39)})', group, scope, False)}) "
            f"GROUP BY t, g HAVING value IS NOT NULL ORDER BY t")

b = Builder()
y = 0
b.row("Overview", y); y += 1
b.stat("Users", latest("users_total", "max"), "none", 0, y)
b.stat("Active in 24 hours", latest("users_active_last_24h", "max"), "none", 4, y)
b.stat("GPS points in 24 hours", latest("gps_points_last_24h", "max"), "short", 8, y)
b.stat("GPS points stored", latest("gps_points_total", "max"), "short", 12, y)
b.stat("Last GPS point", f"SELECT toUnixTimestamp($__toTime) - ({latest('gps_last_timestamp', 'max')})", "s", 16, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 3600}, {"color": "red", "value": 21600}]},
       desc="Time since the newest GPS point arrived")
b.stat("Queued work",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {GP} AND MetricName IN ('geopulse_map_matching_queue_depth', "
       f"'geopulse_weather_queue_depth') AND Attributes['status'] IN ('PENDING', 'IN_PROGRESS') AND {LATEST} GROUP BY MetricName, cityHash64(Attributes))", "none", 20, y,
       desc="Items waiting for map matching and weather lookups")
y += 4

b.row("Ingestion and timeline", y); y += 1
b.ts("GPS points ingested",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'geopulse_gps_ingest_points_total', '']), 'concat(Attributes[' + chr(39) + 'source' + chr(39) + '], ' + chr(39) + ' ' + chr(39) + ', Attributes[' + chr(39) + 'result' + chr(39) + '])', GP, False)}) GROUP BY t, g ORDER BY t",
     "short", 0, y, bars=True, legend_calcs=("sum",), interval="5m", desc="By source and result")
b.ts("Ingestion time by stage", avg_seconds("geopulse_gps_ingest_stage_duration_seconds", "Attributes['stage']"), "s", 12, y, interval="5m")
y += 8
b.ts("Timeline regenerations",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'geopulse_timeline_regeneration_runs_total', '']), 'concat(Attributes[' + chr(39) + 'trigger' + chr(39) + '], ' + chr(39) + ' ' + chr(39) + ', Attributes[' + chr(39) + 'result' + chr(39) + '])', GP, False)}) GROUP BY t, g ORDER BY t",
     "short", 0, y, bars=True, legend_calcs=("sum",), interval="5m", desc="By trigger and result")
b.ts("Regeneration time", avg_seconds("geopulse_timeline_regeneration_duration_seconds", "Attributes['trigger']"), "s", 12, y, interval="5m")
y += 8
b.ts("Queues",
     f"SELECT $__timeInterval(TimeUnix) AS t, concat(replaceRegexpOne(MetricName, '^geopulse_(.+)_queue_depth$', '\\\\1'), ' ', Attributes['status']) AS g, "
     f"max(Value) AS value FROM {TABLE} WHERE {GP} AND match(MetricName, '^geopulse_.+_queue_depth$') AND Attributes['status'] IN ('PENDING', 'IN_PROGRESS', 'FAILED') "
     f"AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "none", 0, y, w=24, h=6, desc="Pending, in progress and failed items. The metric also counts completed and skipped ones, which aren't waiting")
y += 6

b.row("HTTP and runtime", y); y += 1
b.ts("Requests by endpoint",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'http_server_requests_seconds_count', '']), 'concat(Attributes[' + chr(39) + 'method' + chr(39) + '], ' + chr(39) + ' ' + chr(39) + ', Attributes[' + chr(39) + 'uri' + chr(39) + '])', f'{GP} AND {APP_URI}')}) GROUP BY t, g ORDER BY t",
     "reqps", 0, y, stack=True, desc="Excluding health checks and metrics scrapes")
b.ts("Average response time by endpoint", avg_seconds("http_server_requests_seconds", "Attributes['uri']", f"{GP} AND {APP_URI}"), "s", 12, y)
y += 8
b.ts("Error responses",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'http_server_requests_seconds_count', '']), 'concat(Attributes[' + chr(39) + 'status' + chr(39) + '], ' + chr(39) + ' ' + chr(39) + ', Attributes[' + chr(39) + 'uri' + chr(39) + '])', GP + ' AND toUInt16OrZero(Attributes[' + chr(39) + 'status' + chr(39) + ']) >= 400', False)}) GROUP BY t, g ORDER BY t",
     "short", 0, y, w=8, bars=True, legend_calcs=("sum",))
b.ts("Database connections",
     union(gauge_sql("agroal_active_count", "'active'", GP), gauge_sql("agroal_available_count", "'available'", GP)),
     "none", 8, y, w=8, stack=True)
b.ts("JVM heap",
     f"SELECT t, 'used' AS g, sum(v) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, cityHash64(Attributes) AS s, avg(Value) AS v "
     f"FROM {TABLE} WHERE {GP} AND MetricName = 'jvm_memory_used_bytes' AND Attributes['area'] = 'heap' AND $__timeFilter(TimeUnix) GROUP BY t, s) GROUP BY t ORDER BY t",
     "bytes", 16, y, w=8)

write(dashboard("geopulse-clickhouse", "Apps / Geopulse", "GeoPulse ingestion, timeline processing, HTTP and runtime from its own metrics, stored in ClickHouse",
                ["geopulse", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
