"""Generates the Kubernetes nodes dashboard from node-exporter."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

NE = "ServiceName = 'prometheus-node-exporter' AND Attributes['node'] IN (${node:singlequote})"
NODE = "Attributes['node']"
DISKS = "match(Attributes['device'], '^(sd[a-z]|vd[a-z]|nvme[0-9]+n[0-9]+)$')"
FS = "Attributes['fstype'] IN ('xfs', 'ext4', 'btrfs') AND Attributes['mountpoint'] NOT LIKE '/var/lib/kubelet/%'"
NIC = "Attributes['device'] = 'ens18'"

def cores(node_expr="Attributes['node']"):
    return (f"SELECT Attributes['node'] AS n, uniqExact(Attributes['cpu']) AS c FROM {TABLE} WHERE {NE} AND MetricName = 'node_cpu_seconds_total' AND {LATEST} GROUP BY n")

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

USE = steps((None, "green"), (0.75, "orange"), (0.9, "red"))
PRESSURE = steps((None, "green"), (0.05, "orange"), (0.2, "red"))

b = Builder()
y = 0
b.row("Nodes", y); y += 1
b.table("Nodes",
        f"SELECT n AS node, c AS cores, cpu, mem_used AS memory, mem_used / mem_total AS memory_used, load5 / c AS load_per_core, var_used AS var_disk, uptime FROM ("
        f"SELECT {NODE} AS n, argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemTotal_bytes') AS mem_total, "
        f"mem_total - argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemAvailable_bytes') AS mem_used, argMaxIf(Value, TimeUnix, MetricName = 'node_load5') AS load5, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'node_time_seconds') - argMaxIf(Value, TimeUnix, MetricName = 'node_boot_time_seconds') AS uptime, "
        f"1 - argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes' AND Attributes['mountpoint'] = '/var') / "
        f"nullIf(argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes' AND Attributes['mountpoint'] = '/var'), 0) AS var_used "
        f"FROM {TABLE} WHERE {NE} AND MetricName IN ('node_memory_MemTotal_bytes', 'node_memory_MemAvailable_bytes', 'node_load5', 'node_time_seconds', 'node_boot_time_seconds', "
        f"'node_filesystem_avail_bytes', 'node_filesystem_size_bytes') AND {LATEST} GROUP BY n) AS m "
        f"INNER JOIN ({cores()}) AS k USING (n) LEFT JOIN (SELECT n, sum(busy) / any(c) AS cpu FROM (SELECT {NODE} AS n, (max(Value) - min(Value)) / nullIf(dateDiff('second', min(TimeUnix), max(TimeUnix)), 0) AS busy "
        f"FROM {TABLE} WHERE {NE} AND MetricName = 'node_cpu_seconds_total' AND Attributes['mode'] != 'idle' AND {LATEST} GROUP BY n, cityHash64(Attributes)) AS b INNER JOIN ({cores()}) AS k2 USING (n) GROUP BY n) AS u USING (n) ORDER BY node",
        0, y, w=24, h=5, desc="CPU is averaged over the last 5 minutes. /var is Talos's EPHEMERAL partition, holding images, logs and emptyDir volumes",
        overrides=[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "percentunit"}, {"id": "min", "value": 0}, {"id": "max", "value": 1},
                       {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "thresholds", "value": USE}]} for n in ("cpu", "memory_used", "var_disk")]
                  + [{"matcher": {"id": "byName", "options": "memory"}, "properties": [{"id": "unit", "value": "bytes"}]},
                     {"matcher": {"id": "byName", "options": "uptime"}, "properties": [{"id": "unit", "value": "s"}]},
                     {"matcher": {"id": "byName", "options": "load_per_core"}, "properties": [{"id": "decimals", "value": 2}, {"id": "displayName", "value": "load per core"}]}])
y += 5

b.row("CPU and memory", y); y += 1
b.ts("CPU busy",
     f"SELECT t, g, sum(r) / any(c) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'node_cpu_seconds_total', '']), NODE, NE + ' AND Attributes[' + chr(39) + 'mode' + chr(39) + '] != ' + chr(39) + 'idle' + chr(39))}) AS d "
     f"INNER JOIN ({cores()}) AS k ON k.n = d.g GROUP BY t, g ORDER BY t", "percentunit", 0, y, desc="Share of all cores in use")
b.panels[-1]["fieldConfig"]["defaults"]["max"] = 1
b.ts("Memory used",
     f"SELECT $__timeInterval(TimeUnix) AS t, {NODE} AS g, avgIf(Value, MetricName = 'node_memory_MemTotal_bytes') - avgIf(Value, MetricName = 'node_memory_MemAvailable_bytes') AS value "
     f"FROM {TABLE} WHERE {NE} AND MetricName IN ('node_memory_MemTotal_bytes', 'node_memory_MemAvailable_bytes') AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "bytes", 12, y, desc="Total minus available: what the kernel can't reclaim")
y += 8

b.row("Pressure", y); y += 1
for i, (title, metric, desc) in enumerate([
        ("CPU pressure", "node_pressure_cpu_waiting_seconds_total", "Share of time some tasks waited for a CPU"),
        ("Memory pressure", "node_pressure_memory_stalled_seconds_total", "Share of time all tasks stalled on memory. Talos's OOM controller starts killing pods when this stays high"),
        ("I/O pressure", "node_pressure_io_stalled_seconds_total", "Share of time all tasks stalled on disk I/O")]):
    b.ts(title, rate_sql(metric, NODE, NE), "percentunit", i * 8, y, w=8, desc=desc,
         overrides=[{"matcher": {"id": "byFrameRefID", "options": "A"}, "properties": [{"id": "thresholds", "value": PRESSURE}, {"id": "custom.thresholdsStyle", "value": {"mode": "line+area"}}]}])
y += 8

b.row("Disks and network", y); y += 1
b.ts("Disk reads", rate_sql("node_disk_read_bytes_total", f"concat({NODE}, ' ', Attributes['device'])", f"{NE} AND {DISKS}"), "Bps", 0, y, w=8)
b.ts("Disk writes", rate_sql("node_disk_written_bytes_total", f"concat({NODE}, ' ', Attributes['device'])", f"{NE} AND {DISKS}"), "Bps", 8, y, w=8)
b.ts("Disk busy", rate_sql("node_disk_io_time_seconds_total", f"concat({NODE}, ' ', Attributes['device'])", f"{NE} AND {DISKS}"), "percentunit", 16, y, w=8,
     desc="Share of time each disk had I/O in progress")
b.panels[-1]["fieldConfig"]["defaults"]["max"] = 1
y += 8
b.table("Filesystems",
        f"SELECT {NODE} AS node, Attributes['mountpoint'] AS mountpoint, Attributes['device'] AS device, argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes') AS size, "
        f"size - argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') AS used, used / nullIf(size, 0) AS used_share FROM {TABLE} WHERE {NE} AND {FS} "
        f"AND MetricName IN ('node_filesystem_size_bytes', 'node_filesystem_avail_bytes') AND {LATEST} GROUP BY node, mountpoint, device HAVING size > 0 ORDER BY node, size DESC",
        0, y, w=12, h=8, overrides=[*[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "bytes"}]} for n in ("size", "used")],
            {"matcher": {"id": "byName", "options": "used_share"}, "properties": [{"id": "unit", "value": "percentunit"}, {"id": "displayName", "value": "used %"}, {"id": "min", "value": 0},
                {"id": "max", "value": 1}, {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "thresholds", "value": USE}]}])
b.ts("Network",
     union(rate_sql("node_network_receive_bytes_total", f"concat({NODE}, ' receive')", f"{NE} AND {NIC}", " * 8"),
           rate_sql("node_network_transmit_bytes_total", f"concat({NODE}, ' transmit')", f"{NE} AND {NIC}", " * 8")),
     "bps", 12, y, w=12, desc="The ens18 interface on each node")
y += 8
b.ts("Kernel OOM kills", increase_sql("node_vmstat_oom_kill", NODE, NE), "none", 0, y, w=24, h=6, bars=True, legend_calcs=("sum",), interval="5m",
     desc="Processes the kernel killed for exceeding a memory limit. Kills by Talos's OOM controller under pressure aren't counted here")

node_sql = f"SELECT DISTINCT Attributes['node'] FROM {TABLE} WHERE ServiceName = 'prometheus-node-exporter' AND MetricName = 'node_load1' AND Attributes['node'] != '' AND $__timeFilter(TimeUnix) ORDER BY 1"
write(dashboard("k8s-nodes-clickhouse", "Kubernetes / Nodes", "Host CPU, memory, pressure, disks, filesystems and network of each Talos node, from node-exporter in ClickHouse",
                ["kubernetes", "nodes", "clickhouse"], [var_ds(), var_query("node", node_sql, "Node")], b.panels, time_from="now-6h"))
