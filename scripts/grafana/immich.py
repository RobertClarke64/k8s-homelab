"""Generates the Immich dashboard from its own OpenTelemetry metrics (users, jobs, queues, repository timings)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

IM = "ServiceName = 'server' AND Attributes['namespace'] = 'immich'"
REPO_COUNT = "match(MetricName, '^immich_[a-z_]+_repository_[a-z_]+_duration_count$')"
REPO_ANY = "match(MetricName, '^immich_[a-z_]+_repository_[a-z_]+_duration_(sum|count)$')"
REPO = "replaceRegexpOne({m}, '^immich_([a-z_]+?)_repository_.*$', '\\\\1')"
METHOD = "replaceRegexpOne({m}, '^immich_[a-z_]+?_repository_([a-z_]+)_duration_(sum|count)$', '\\\\1')"
JOBS = "match(MetricName, '^immich_jobs_.+_total$')"
JOB = "replaceRegexpOne(MetricName, '^immich_jobs_(.+)_total$', '\\\\1')"
QUEUES = "match(MetricName, '^immich_queues_.+_active$')"
QUEUE = "replaceRegexpOne(MetricName, '^immich_queues_(.+)_active$', '\\\\1')"

def latest(metric, agg="sum"):
    return (f"SELECT {agg}(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {IM} AND MetricName = '{metric}' AND {LATEST} "
            f"GROUP BY cityHash64(Attributes))")

b = Builder()
y = 0
b.row("Overview", y); y += 1
b.stat("Users", latest("immich_users_total", "max"), "none", 0, y)
b.stat("Background tasks running",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {IM} AND {QUEUES} AND {LATEST} GROUP BY MetricName, cityHash64(Attributes))",
       "none", 4, y, desc="Jobs active across all of Immich's queues right now")
b.stat("Jobs completed", f"SELECT sum(d) FROM ({range_steps(JOBS, IM)}) WHERE mm NOT LIKE '%skipped%'", "short", 8, y,
       desc="Successful job runs in the time range")
b.stat("Database calls", f"SELECT sum(d) FROM ({range_steps(REPO_COUNT, IM)})", "short", 12, y, desc="Repository operations in the time range")
b.stat("Memory", latest("process_memory_usage"), "bytes", 16, y, desc="Resident memory of the Immich server and microservices processes")
b.stat("CPU", f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {IM} AND MetricName = 'process_cpu_utilization' AND {LATEST} "
              f"GROUP BY cityHash64(Attributes))", "percentunit", 20, y, decimals=1, desc="Share of one core, across both processes")
y += 4

b.row("Jobs", y); y += 1
b.ts("Active tasks by queue",
     f"SELECT $__timeInterval(TimeUnix) AS t, {QUEUE} AS g, max(Value) AS value FROM {TABLE} WHERE {IM} AND {QUEUES} AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "none", 0, y, stack=True)
b.ts("Jobs by type",
     f"SELECT t, replaceRegexpOne(m, '^immich_jobs_(.+)_total$', '\\\\1') AS g, sum(r) AS value FROM ({deltas(JOBS, chr(39) + chr(39), IM, False)}) GROUP BY t, g ORDER BY t",
     "short", 12, y, bars=True, legend_calcs=("sum",))
y += 8

b.row("Database operations", y); y += 1
b.ts("Operations by repository",
     f"SELECT t, {REPO.format(m='m')} AS g, sum(r) AS value FROM ({deltas(REPO_COUNT, chr(39) + chr(39), IM)}) GROUP BY t, g ORDER BY t",
     "ops", 0, y, stack=True, desc="Calls per second from Immich's code into its repositories, mostly database queries")
b.ts("Average duration by repository",
     f"SELECT t, {REPO.format(m='m')} AS g, sumIf(r, endsWith(m, '_sum')) / nullIf(sumIf(r, endsWith(m, '_count')), 0) AS value "
     f"FROM ({deltas(REPO_ANY, chr(39) + chr(39), IM, False)}) GROUP BY t, g HAVING value IS NOT NULL ORDER BY t",
     "ms", 12, y)
y += 8
b.table("Slowest operations",
        f"SELECT {REPO.format(m='mm')} AS repository, {METHOD.format(m='mm')} AS operation, sumIf(d, endsWith(mm, '_count')) AS calls, "
        f"sumIf(d, endsWith(mm, '_sum')) AS total, total / nullIf(calls, 0) AS average FROM ({range_steps(REPO_ANY, IM)}) "
        f"GROUP BY repository, operation HAVING calls > 0 ORDER BY total DESC LIMIT 25",
        0, y, w=24, h=9, desc="Operations ranked by total time spent in the time range",
        overrides=[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "ms"}, {"id": "decimals", "value": 1}]} for n in ("total", "average")]
                  + [{"matcher": {"id": "byName", "options": "calls"}, "properties": [{"id": "unit", "value": "short"}]}])
y += 9

b.row("Resources", y); y += 1
b.ts("Memory", f"SELECT $__timeInterval(TimeUnix) AS t, Attributes['endpoint'] AS g, avg(Value) AS value FROM {TABLE} WHERE {IM} "
               f"AND MetricName = 'process_memory_usage' AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "bytes", 0, y, stack=True, desc="metrics-api is the API server, metrics-ms the microservices worker")
b.ts("CPU", f"SELECT $__timeInterval(TimeUnix) AS t, concat(Attributes['endpoint'], ' ', Attributes['process_cpu_state']) AS g, avg(Value) AS value FROM {TABLE} "
            f"WHERE {IM} AND MetricName = 'process_cpu_utilization' AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "percentunit", 12, y, stack=True)

write(dashboard("immich-clickhouse", "Apps / Immich", "Immich jobs, queues and database operations from its own metrics, stored in ClickHouse",
                ["immich", "clickhouse"], [var_ds()], b.panels, time_from="now-6h"))
