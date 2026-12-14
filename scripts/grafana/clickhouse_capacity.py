"""Generates the ClickHouse capacity dashboard: how full its disk is, how fast each table grows, where it will settle once
retention starts deleting old data, and which sources send the most."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

DAY = 86400
ASYNC = "system.asynchronous_metric_log"
# Each table's size, how many days of data it holds, and how many days its TTL keeps. Log tables partition by day and
# record times; ClickHouse's own system tables partition by month and record only dates
TABLES = ("SELECT p.database AS db, p.table AS tbl, sum(p.bytes_on_disk) AS bytes, sum(p.rows) AS rows, "
          "round(sum(p.data_uncompressed_bytes) / nullIf(sum(p.data_compressed_bytes), 0), 1) AS compression, "
          "greatest(1, dateDiff('second', if(min(p.min_time) > toDateTime(0), min(p.min_time), toDateTime(min(p.min_date))), "
          "if(max(p.max_time) > toDateTime(0), max(p.max_time), toDateTime(max(p.max_date) + 1))) / 86400) AS held_days, "
          r"any(toUInt32OrZero(extract(t.create_table_query, 'toIntervalDay\\((\\d+)\\)'))) AS ttl_days "
          "FROM system.parts AS p LEFT JOIN system.tables AS t ON t.database = p.database AND t.name = p.table WHERE p.active GROUP BY db, tbl")
# What each table will hold once its TTL has a full period of data to delete: its daily rate times the days it keeps.
# A table without a TTL keeps everything, so it's counted at its current size
STEADY = f"SELECT *, bytes / held_days AS per_day, if(ttl_days > 0, greatest(toFloat64(bytes), per_day * ttl_days), toFloat64(bytes)) AS steady FROM ({TABLES})"

def latest_async(metric):
    return f"SELECT argMax(value, event_time) FROM {ASYNC} WHERE metric = '{metric}' AND event_time > now() - INTERVAL 5 MINUTE"

USED, AVAILABLE, TOTAL = (latest_async(m) for m in ("FilesystemMainPathUsedBytes", "FilesystemMainPathAvailableBytes", "FilesystemMainPathTotalBytes"))
# The disk holds more than ClickHouse's tables, so the steady state is the rest of the disk plus each table at its steady size
AT_STEADY = f"(({USED}) - (SELECT sum(bytes) FROM ({TABLES})) + (SELECT sum(steady) FROM ({STEADY}))) / ({TOTAL})"

b = Builder()
y = 0
hero(b, "Disk used", f"SELECT ({USED}) / ({TOTAL})", "percentunit", 0, y, thresholds=status_steps(0.7, 0.85), background=True,
     desc="Of the filesystem ClickHouse stores its data on, which other local-path volumes share")
hero(b, "Free", AVAILABLE, "bytes", 4, y, colour=SERIES[0])
hero(b, "Added per day", f"SELECT sum(per_day) FROM ({STEADY})", "bytes", 8, y, colour=SERIES[2],
     desc="Every table's size divided by the days of data it holds, so compression and merges are already counted")
hero(b, "Size once retention settles", f"SELECT sum(steady) FROM ({STEADY})", "bytes", 12, y, colour=SERIES[6],
     desc="Each table's daily rate times the days its TTL keeps. Tables stop growing there, as old data is deleted as fast as new arrives")
hero(b, "Disk used then", f"SELECT {AT_STEADY}", "percentunit", 16, y, thresholds=status_steps(0.7, 0.85), background=True,
     desc="The disk's use once every table has reached its settled size, at today's rates")
hero(b, "Kept longest", f"SELECT max(ttl_days) * {DAY} FROM ({TABLES})", "s", 20, y, colour=SERIES[4],
     desc="The longest any table's TTL keeps data, and so how long the settled size takes to reach")
y += 4

line(b, "Disk used over time", f"SELECT $__timeInterval(event_time) AS t, if(metric = 'FilesystemMainPathUsedBytes', 'used', 'size') AS g, avg(value) AS value "
     f"FROM {ASYNC} WHERE metric IN ('FilesystemMainPathUsedBytes', 'FilesystemMainPathTotalBytes') AND $__timeFilter(event_time) GROUP BY t, g ORDER BY t",
     "bytes", 0, y, w=12, h=9, interval="1h", legend=("lastNotNull",), names=["used", "size"],
     overrides=[by_name("size", {"id": "custom.fillOpacity", "value": 0}, {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 6]}})],
     desc="ClickHouse samples its filesystem every second; it keeps 30 days of these")
bars(b, "Data kept per day, by table", "SELECT toDateTime(toDate(partition)) AS t, table AS g, sum(bytes_on_disk) AS value FROM system.parts "
     "WHERE active AND match(partition, '^[0-9]{4}-[0-9]{2}-[0-9]{2}$') AND $__timeFilter(t) GROUP BY t, g ORDER BY t",
     "bytes", 12, y, w=12, h=9, interval="1d", legend=("mean", "lastNotNull"),
     desc="Compressed size on disk of each day's data, for the tables that partition by day. The current day is still filling")
y += 9

def senders(title, sql, x, desc):
    b.panels.append({
        "id": b.nid(), "type": "bargauge", "title": title, "description": desc, "datasource": DS, "gridPos": {"x": x, "y": y, "w": 12, "h": 10},
        "targets": [target(sql, 1)],
        "fieldConfig": {"defaults": {"unit": "bytes", "color": fixed(SERIES[0]), "min": 0}, "overrides": []},
        "options": {"orientation": "horizontal", "displayMode": "lcd", "valueMode": "color", "showUnfilled": True, "minVizHeight": 14,
                    "reduceOptions": {"values": True, "calcs": [], "fields": ""}, "namePlacement": "left", "sizing": "auto"}})
    b.panels[-1]["fieldConfig"]["defaults"]["displayName"] = "${__data.fields.source}"

# A source's share of a table's rows, times the table's size per row, estimates what it costs on disk
def per_row(table):
    return f"(SELECT sum(bytes) / sum(rows) FROM system.parts WHERE active AND database = 'default' AND table = '{table}')"

senders("Metrics by source, last day", f"SELECT ServiceName AS source, count() * {per_row('otel_metrics_gauge')} AS bytes FROM default.otel_metrics_gauge "
        "WHERE TimeUnix > now() - INTERVAL 1 DAY GROUP BY source ORDER BY bytes DESC LIMIT 12", 0,
        "Estimated from each source's share of the day's rows. Compression varies by source, so read these as proportions")
senders("Logs by namespace, last day", f"SELECT if(LogAttributes['namespace'] = '', '(none)', LogAttributes['namespace']) AS source, count() * {per_row('otel_logs')} AS bytes "
        "FROM default.otel_logs WHERE Timestamp > now() - INTERVAL 1 DAY GROUP BY source ORDER BY bytes DESC LIMIT 12", 12,
        "Estimated from each namespace's share of the day's log lines")
y += 10

b.table("Tables",
        f"SELECT concat(db, '.', tbl) AS table, bytes AS size, rows, compression, held_days * {DAY} AS holds, ttl_days * {DAY} AS keeps, per_day, steady AS settles_at, "
        f"steady / (SELECT sum(steady) FROM ({STEADY})) AS share FROM ({STEADY}) ORDER BY steady DESC",
        0, y, w=24, h=10, desc="holds is how much data a table has now and keeps is its TTL. A table settles at its daily rate times the days it keeps",
        overrides=[by_name("size", {"id": "unit", "value": "bytes"}), by_name("per_day", {"id": "unit", "value": "bytes"}),
                   by_name("settles_at", {"id": "unit", "value": "bytes"}), by_name("rows", {"id": "unit", "value": "short"}),
                   by_name("holds", {"id": "unit", "value": "s"}), by_name("keeps", {"id": "unit", "value": "s"}),
                   by_name("compression", {"id": "unit", "value": "suffix:×"}),
                   by_name("share", *gauge_cell("percentunit", 0, 1, steps((None, SERIES[0]))))])

write(dashboard("clickhouse-capacity", "Observability / ClickHouse capacity",
                "How full ClickHouse's disk is, how fast each table grows, where it settles once retention deletes old data, and which sources send the most",
                ["clickhouse", "capacity", "observability"], [var_ds()], b.panels, time_from="now-30d"))
