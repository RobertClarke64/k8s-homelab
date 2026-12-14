"""Generates the Postgres dashboard from CloudNativePG's exporter metrics."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

CL = "Attributes['namespace'] IN (${cluster:singlequote})"
DBS = "Attributes['datname'] NOT IN ('template0', 'template1')"
PG = f"MetricName LIKE 'cnpg%' AND {CL}"

def per_cluster_latest(metric, agg="sum", extra="1"):
    return (f"SELECT Attributes['namespace'] AS c, {agg}(v) AS v FROM (SELECT Attributes, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE MetricName = '{metric}' "
            f"AND {CL} AND {extra} AND {LATEST} GROUP BY Attributes) GROUP BY c")

def m(name):
    return f"MetricName = '{name}'"

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

b = Builder()
y = 0
b.row("Clusters", y); y += 1
b.stat("Clusters up", f"SELECT concat(toString(countIf(v = 1)), ' / ', toString(count())) FROM ({per_cluster_latest('cnpg_collector_up', 'max')})", "none", 0, y)
b.stat("Data stored", f"SELECT sum(v) FROM ({per_cluster_latest('cnpg_pg_database_size_bytes', 'sum', DBS)})", "bytes", 4, y)
b.stat("Connections", f"SELECT sum(v) FROM ({per_cluster_latest('cnpg_backends_total')})", "none", 8, y)
b.stat("Longest transaction", f"SELECT max(v) FROM ({per_cluster_latest('cnpg_backends_max_tx_duration_seconds', 'max')})", "s", 12, y,
       thresholds=steps((None, "green"), (300, "orange"), (3600, "red")), desc="Long-open transactions hold back vacuum and bloat tables")
b.stat("Highest XID age", f"SELECT max(v) FROM ({per_cluster_latest('cnpg_pg_database_xid_age', 'max', DBS)})", "short", 16, y,
       thresholds=steps((None, "green"), (500000000, "orange"), (1500000000, "red")),
       desc="Transactions since the oldest unfrozen row. Postgres forces a shutdown near 2 billion to prevent wraparound")
b.stat("Deadlocks", f"SELECT sum(d) FROM ({range_steps(m('cnpg_pg_stat_database_deadlocks'), CL)})", "none", 20, y, thresholds=red_above(1),
       desc="In the time range")
y += 4
b.table("Clusters",
        f"SELECT u.c AS cluster, u.v AS up, ver.version AS version, sz.v AS size, conn.v AS connections, tx.v AS longest_tx, xid.v AS xid_age, "
        f"wal.v AS wal_files, arch.v AS since_archive FROM ({per_cluster_latest('cnpg_collector_up', 'max')}) AS u "
        f"LEFT JOIN (SELECT Attributes['namespace'] AS c, argMax(Attributes['full'], TimeUnix) AS version FROM {TABLE} WHERE {m('cnpg_collector_postgres_version')} AND {CL} AND {LATEST} GROUP BY c) AS ver ON ver.c = u.c "
        f"LEFT JOIN ({per_cluster_latest('cnpg_pg_database_size_bytes', 'sum', DBS)}) AS sz ON sz.c = u.c "
        f"LEFT JOIN ({per_cluster_latest('cnpg_backends_total')}) AS conn ON conn.c = u.c "
        f"LEFT JOIN ({per_cluster_latest('cnpg_backends_max_tx_duration_seconds', 'max')}) AS tx ON tx.c = u.c "
        f"LEFT JOIN ({per_cluster_latest('cnpg_pg_database_xid_age', 'max', DBS)}) AS xid ON xid.c = u.c "
        f"LEFT JOIN ({per_cluster_latest('cnpg_collector_pg_wal', 'max', chr(39).join(['Attributes[', 'value', '] = ', 'count', '']))}) AS wal ON wal.c = u.c "
        f"LEFT JOIN ({per_cluster_latest('cnpg_pg_stat_archiver_seconds_since_last_archival', 'max')}) AS arch ON arch.c = u.c ORDER BY cluster",
        0, y, w=24, h=8, overrides=[
            {"matcher": {"id": "byName", "options": "up"}, "properties": [{"id": "custom.cellOptions", "value": {"type": "color-background"}},
                {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "up", "color": "green"}, "0": {"text": "down", "color": "red"}}}]}]},
            {"matcher": {"id": "byName", "options": "size"}, "properties": [{"id": "unit", "value": "bytes"}]},
            {"matcher": {"id": "byName", "options": "longest_tx"}, "properties": [{"id": "unit", "value": "s"}, {"id": "displayName", "value": "longest transaction"}]},
            {"matcher": {"id": "byName", "options": "xid_age"}, "properties": [{"id": "unit", "value": "short"}, {"id": "displayName", "value": "XID age"}]},
            {"matcher": {"id": "byName", "options": "wal_files"}, "properties": [{"id": "displayName", "value": "WAL files"}]},
            {"matcher": {"id": "byName", "options": "since_archive"}, "properties": [{"id": "unit", "value": "s"}, {"id": "displayName", "value": "since last WAL archive"}]}])
y += 8

b.row("Activity", y); y += 1
b.ts("Transactions per second",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(m('cnpg_pg_stat_database_xact_commit'), chr(39).join(['Attributes[', 'namespace', ']']), f'{CL} AND {DBS}')}) GROUP BY t, g ORDER BY t",
     "ops", 0, y, stack=True, desc="Committed transactions")
b.ts("Rows changed per second",
     f"SELECT t, replaceRegexpOne(m, '^cnpg_pg_stat_database_tup_', '') AS g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName IN (', 'cnpg_pg_stat_database_tup_inserted', ', ', 'cnpg_pg_stat_database_tup_updated', ', ', 'cnpg_pg_stat_database_tup_deleted', ')']), chr(39) + chr(39), f'{CL} AND {DBS}')}) GROUP BY t, g ORDER BY t",
     "ops", 12, y, stack=True)
y += 8
b.ts("Cache hit ratio",
     f"SELECT t, g, sumIf(r, m = 'cnpg_pg_stat_database_blks_hit') / nullIf(sum(r), 0) AS value FROM ({deltas(chr(39).join(['MetricName IN (', 'cnpg_pg_stat_database_blks_hit', ', ', 'cnpg_pg_stat_database_blks_read', ')']), chr(39).join(['Attributes[', 'namespace', ']']), f'{CL} AND {DBS}', False)}) "
     f"GROUP BY t, g HAVING sum(r) > 0 ORDER BY t",
     "percentunit", 0, y, desc="Share of block reads served from shared buffers rather than disk. Below about 99% the database may need more memory")
b.panels[-1]["fieldConfig"]["defaults"].pop("min")
b.panels[-1]["fieldConfig"]["defaults"]["max"] = 1
b.ts("Connections by state",
     f"SELECT t, g, sum(v) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, concat(Attributes['namespace'], ' ', Attributes['state']) AS g, cityHash64(Attributes) AS s, "
     f"avg(Value) AS v FROM {TABLE} WHERE {m('cnpg_backends_total')} AND {CL} AND $__timeFilter(TimeUnix) GROUP BY t, g, s) GROUP BY t, g HAVING value > 0 ORDER BY t",
     "none", 12, y, stack=True)
y += 8

b.row("Storage", y); y += 1
b.ts("Database size",
     f"SELECT $__timeInterval(TimeUnix) AS t, concat(Attributes['namespace'], '/', Attributes['datname']) AS g, avg(Value) AS value FROM {TABLE} "
     f"WHERE {m('cnpg_pg_database_size_bytes')} AND {CL} AND {DBS} AND Attributes['datname'] != 'postgres' AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "bytes", 0, y, w=8, interval="5m")
b.ts("WAL written",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(m('cnpg_collector_wal_bytes'), chr(39).join(['Attributes[', 'namespace', ']']), CL)}) GROUP BY t, g ORDER BY t",
     "Bps", 8, y, w=8, stack=True)
b.ts("Temporary files written",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(m('cnpg_pg_stat_database_temp_bytes'), chr(39).join(['Attributes[', 'namespace', ']']), f'{CL} AND {DBS}')}) GROUP BY t, g ORDER BY t",
     "Bps", 16, y, w=8, stack=True, desc="Queries spilling to disk because work_mem was too small")

cluster_sql = f"SELECT DISTINCT Attributes['namespace'] FROM {TABLE} WHERE MetricName = 'cnpg_collector_up' AND $__timeFilter(TimeUnix) ORDER BY 1"
write(dashboard("postgres-clickhouse", "Infrastructure / Postgres", "CloudNativePG clusters: health, activity and storage, stored in ClickHouse",
                ["postgres", "cloudnativepg", "clickhouse"], [var_ds(), var_query("cluster", cluster_sql, "Cluster")], b.panels, time_from="now-6h"))
