"""Generates the Zimaboard (Unraid) host dashboard: node_exporter, cadvisor, Intel GPU and S.M.A.R.T metrics."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

NODE = "ServiceName = 'node_exporter' AND Attributes['nodename'] = 'zimaboard'"
CAD = "ServiceName = 'cadvisor' AND Attributes['nodename'] = 'zimaboard' AND Attributes['name'] != '' AND Attributes['name'] IN (${container:singlequote})"
GPU = "ServiceName = 'gpu_exporter'"
SMART = "ServiceName = 'smartctl_exporter'"
DISKS = "match(Attributes['device'], '^sd[a-z]$')"
FILESYSTEMS = "Attributes['fstype'] IN ('xfs', 'btrfs', 'vfat', 'fuse.shfs') AND Attributes['mountpoint'] NOT IN ('/mnt/user0', '/etc/libvirt')"
CORES = f"(SELECT uniqExact(Attributes['cpu']) FROM {TABLE} WHERE {NODE} AND MetricName = 'node_cpu_seconds_total' AND {LATEST})"
GBPS = "bps"

def latest_node(metric, cond="1"):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {NODE} AND MetricName = '{metric}' AND {cond} AND {LATEST}"

def node_pair(expr, label):
    """Time series from two memory gauges combined per interval."""
    return (f"SELECT $__timeInterval(TimeUnix) AS t, '{label}' AS g, {expr} AS value FROM {TABLE} WHERE {NODE} "
            f"AND MetricName IN ('node_memory_MemTotal_bytes', 'node_memory_MemAvailable_bytes') AND $__timeFilter(TimeUnix) GROUP BY t")

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

USAGE = steps((None, "green"), (0.75, "orange"), (0.9, "red"))
CORE_NAME = "if(Attributes['sensor'] = 'temp1', 'Package', concat('Core ', toString(toUInt8(substring(Attributes['sensor'], 5)) - 2)))"
COUNTERS = {"Reallocated_Sector_Ct": "reallocated", "Current_Pending_Sector": "pending", "Offline_Uncorrectable": "uncorrectable",
            "UDMA_CRC_Error_Count": "crc_errors"}

b = Builder()
y = 0
b.row("Overview", y); y += 1
b.stat("CPU", rate_sql("node_cpu_seconds_total", "'cpu'", f"{NODE} AND Attributes['mode'] != 'idle'", f" / {CORES}"), "percentunit", 0, y,
       fmt=0, decimals=0, thresholds=USAGE, desc="Share of all cores busy")
b.stat("Memory",
       f"SELECT 1 - argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemAvailable_bytes') / argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemTotal_bytes') "
       f"FROM {TABLE} WHERE {NODE} AND MetricName IN ('node_memory_MemTotal_bytes', 'node_memory_MemAvailable_bytes') AND {LATEST}",
       "percentunit", 4, y, decimals=0, thresholds=USAGE, desc="Memory in use, not counting cache the kernel can reclaim")
b.stat("Load per core", f"SELECT ({latest_node('node_load5')}) / {CORES}", "none", 8, y, decimals=2,
       thresholds=steps((None, "green"), (0.8, "orange"), (1.5, "red")), desc="5-minute load average divided by the number of cores")
b.stat("CPU temperature", latest_node("node_hwmon_temp_celsius", "Attributes['chip'] = 'platform_coretemp_0' AND Attributes['sensor'] = 'temp1'"),
       "celsius", 12, y, decimals=0, thresholds=steps((None, "green"), (70, "orange"), (85, "red")))
b.stat("Uptime", f"SELECT ({latest_node('node_time_seconds')}) - ({latest_node('node_boot_time_seconds')})", "s", 16, y)
b.stat("Array used",
       f"SELECT 1 - argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') / argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes') "
       f"FROM {TABLE} WHERE {NODE} AND MetricName IN ('node_filesystem_avail_bytes', 'node_filesystem_size_bytes') AND Attributes['mountpoint'] = '/mnt/user' AND {LATEST}",
       "percentunit", 20, y, decimals=0, thresholds=USAGE, desc="The Unraid user share, across all array disks")
y += 4

b.row("CPU and memory", y); y += 1
b.ts("CPU by mode", rate_sql("node_cpu_seconds_total", "Attributes['mode']", f"{NODE} AND Attributes['mode'] != 'idle'", f" / {CORES}"),
     "percentunit", 0, y, stack=True, interval="30s")
for p in b.panels[-1:]:
    p["fieldConfig"]["defaults"]["max"] = 1
b.ts("Memory", union(node_pair("avgIf(Value, MetricName = 'node_memory_MemTotal_bytes') - avgIf(Value, MetricName = 'node_memory_MemAvailable_bytes')", "Used"),
                     node_pair("avgIf(Value, MetricName = 'node_memory_MemAvailable_bytes')", "Available")),
     "bytes", 12, y, stack=True, interval="30s")
y += 8
b.ts("CPU temperature",
     f"SELECT $__timeInterval(TimeUnix) AS t, {CORE_NAME} AS g, avg(Value) AS value FROM {TABLE} WHERE {NODE} AND MetricName = 'node_hwmon_temp_celsius' "
     f"AND Attributes['chip'] = 'platform_coretemp_0' AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "celsius", 0, y, interval="30s", legend_calcs=("mean", "max"), decimals=0)
b.panels[-1]["fieldConfig"]["defaults"].pop("min")
b.ts("Load average",
     union(*[f"SELECT $__timeInterval(TimeUnix) AS t, '{n}' AS g, avg(Value) AS value FROM {TABLE} WHERE {NODE} AND MetricName = 'node_load{m}' "
             f"AND $__timeFilter(TimeUnix) GROUP BY t" for n, m in (("1 minute", 1), ("5 minutes", 5), ("15 minutes", 15))],
           f"SELECT $__timeInterval(TimeUnix) AS t, 'cores' AS g, uniqExact(Attributes['cpu']) AS value FROM {TABLE} WHERE {NODE} "
           f"AND MetricName = 'node_cpu_seconds_total' AND $__timeFilter(TimeUnix) GROUP BY t"),
     "none", 12, y, interval="30s", decimals=2,
     overrides=[{"matcher": {"id": "byName", "options": "cores"}, "properties": [
         {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}])
y += 8

b.row("Storage", y); y += 1
b.table("Filesystems",
        f"SELECT Attributes['mountpoint'] AS mountpoint, Attributes['fstype'] AS type, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes') AS size, "
        f"size - argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') AS used, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') AS free, used / nullIf(size, 0) AS used_share "
        f"FROM {TABLE} WHERE {NODE} AND MetricName IN ('node_filesystem_size_bytes', 'node_filesystem_avail_bytes') AND {FILESYSTEMS} AND {LATEST} "
        f"GROUP BY mountpoint, type ORDER BY size DESC",
        0, y, w=12, h=8, overrides=[
            *[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "bytes"}]} for n in ("size", "used", "free")],
            {"matcher": {"id": "byName", "options": "used_share"}, "properties": [
                {"id": "unit", "value": "percentunit"}, {"id": "displayName", "value": "used %"}, {"id": "min", "value": 0}, {"id": "max", "value": 1},
                {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "thresholds", "value": USAGE}]}])
attr_cols = ", ".join(f"argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_attribute' AND Attributes['attribute_name'] = '{a}' "
                      f"AND Attributes['attribute_value_type'] = 'raw') AS {c}" for a, c in COUNTERS.items())
b.table("Disk health",
        f"SELECT Attributes['device'] AS device, nullIf(anyIf(Attributes['model_name'], MetricName = 'smartctl_device'), '') AS model, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_capacity_bytes') AS capacity, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_temperature' AND Attributes['temperature_type'] = 'current') AS temperature, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_smart_status') AS health, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_power_on_seconds') AS powered_on, {attr_cols} "
        f"FROM {TABLE} WHERE {SMART} AND {LATEST} AND Attributes['device'] != '' GROUP BY device ORDER BY device",
        12, y, w=12, h=8, desc="Any reallocated, pending or uncorrectable sectors mean the disk is starting to fail. CRC errors usually point at a cable",
        overrides=[
            {"matcher": {"id": "byName", "options": "capacity"}, "properties": [{"id": "unit", "value": "bytes"}]},
            {"matcher": {"id": "byName", "options": "temperature"}, "properties": [
                {"id": "unit", "value": "celsius"}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                {"id": "thresholds", "value": steps((None, "green"), (45, "orange"), (55, "red"))}]},
            {"matcher": {"id": "byName", "options": "health"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "Passed", "color": "green"}, "0": {"text": "FAILING", "color": "red"}}}]}]},
            {"matcher": {"id": "byName", "options": "powered_on"}, "properties": [{"id": "unit", "value": "s"}, {"id": "displayName", "value": "powered on"}]},
            *[{"matcher": {"id": "byName", "options": c}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "thresholds", "value": steps((None, "green"), (1, "red"))}]}
              for c in COUNTERS.values()]])
y += 8
b.ts("Disk reads", rate_sql("node_disk_read_bytes_total", "Attributes['device']", f"{NODE} AND {DISKS}"), "Bps", 0, y, w=8, interval="30s")
b.ts("Disk writes", rate_sql("node_disk_written_bytes_total", "Attributes['device']", f"{NODE} AND {DISKS}"), "Bps", 8, y, w=8, interval="30s")
b.ts("Disk busy", rate_sql("node_disk_io_time_seconds_total", "Attributes['device']", f"{NODE} AND {DISKS}"), "percentunit", 16, y, w=8, interval="30s",
     desc="Share of time each disk had I/O in progress")
b.panels[-1]["fieldConfig"]["defaults"]["max"] = 1
y += 8
b.ts("Disk temperature",
     f"SELECT $__timeInterval(TimeUnix) AS t, Attributes['device'] AS g, avg(Value) AS value FROM {TABLE} WHERE {SMART} "
     f"AND MetricName = 'smartctl_device_temperature' AND Attributes['temperature_type'] = 'current' AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "celsius", 0, y, w=12, interval="1m", legend_calcs=("mean", "max"), decimals=0)
b.panels[-1]["fieldConfig"]["defaults"].pop("min")
b.ts("Network (eth0)",
     union(rate_sql("node_network_receive_bytes_total", "'receive'", f"{NODE} AND Attributes['device'] = 'eth0'", " * 8"),
           rate_sql("node_network_transmit_bytes_total", "'transmit'", f"{NODE} AND Attributes['device'] = 'eth0'", " * 8")),
     GBPS, 12, y, w=12, interval="30s")
y += 8

b.row("GPU", y); y += 1
b.ts("GPU engines",
     f"SELECT $__timeInterval(TimeUnix) AS t, replaceRegexpOne(MetricName, '^igpu_engines_(.+)_0_busy$', '\\\\1') AS g, avg(Value) / 100 AS value "
     f"FROM {TABLE} WHERE {GPU} AND match(MetricName, '^igpu_engines_.+_0_busy$') AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "percentunit", 0, y, w=8, interval="30s", desc="Busy share per Intel iGPU engine. Video is hardware transcoding, such as Plex")
b.panels[-1]["fieldConfig"]["defaults"]["max"] = 1
b.ts("GPU power",
     f"SELECT $__timeInterval(TimeUnix) AS t, if(MetricName = 'igpu_power_gpu', 'GPU', 'Package') AS g, avg(Value) AS value FROM {TABLE} "
     f"WHERE {GPU} AND MetricName IN ('igpu_power_gpu', 'igpu_power_package') AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "watt", 8, y, w=8, interval="30s", decimals=1)
b.ts("GPU frequency",
     f"SELECT $__timeInterval(TimeUnix) AS t, if(MetricName = 'igpu_frequency_actual', 'actual', 'requested') AS g, avg(Value) * 1000000 AS value FROM {TABLE} "
     f"WHERE {GPU} AND MetricName IN ('igpu_frequency_actual', 'igpu_frequency_requested') AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "hertz", 16, y, w=8, interval="30s")
y += 8

b.row("Containers", y); y += 1
b.table("Containers",
        f"SELECT Attributes['name'] AS container, any(Attributes['image']) AS image, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'container_memory_working_set_bytes') AS memory, "
        f"(maxIf(Value, MetricName = 'container_cpu_usage_seconds_total') - minIf(Value, MetricName = 'container_cpu_usage_seconds_total')) "
        f"/ nullIf(dateDiff('second', minIf(TimeUnix, MetricName = 'container_cpu_usage_seconds_total'), maxIf(TimeUnix, MetricName = 'container_cpu_usage_seconds_total')), 0) AS cpu "
        f"FROM {TABLE} WHERE {CAD} AND MetricName IN ('container_memory_working_set_bytes', 'container_cpu_usage_seconds_total') AND {LATEST} "
        f"GROUP BY container ORDER BY memory DESC",
        0, y, w=8, h=10, desc="Latest memory, and CPU in cores averaged over the last 5 minutes",
        overrides=[{"matcher": {"id": "byName", "options": "memory"}, "properties": [{"id": "unit", "value": "bytes"}]},
                   {"matcher": {"id": "byName", "options": "cpu"}, "properties": [{"id": "unit", "value": "short"}, {"id": "decimals", "value": 3},
                                                                                {"id": "displayName", "value": "CPU (cores)"}]}])
b.ts("CPU by container", rate_sql("container_cpu_usage_seconds_total", "Attributes['name']", CAD), "short", 8, y, w=8, h=10, stack=True, interval="30s",
     desc="Cores in use")
b.ts("Memory by container", gauge_sql("container_memory_working_set_bytes", "Attributes['name']", CAD), "bytes", 16, y, w=8, h=10, stack=True, interval="30s")

container_sql = (f"SELECT DISTINCT Attributes['name'] FROM {TABLE} WHERE ServiceName = 'cadvisor' AND Attributes['nodename'] = 'zimaboard' "
                 f"AND MetricName = 'container_memory_working_set_bytes' AND Attributes['name'] != '' AND $__timeFilter(TimeUnix) ORDER BY 1")
write(dashboard("zimaboard-clickhouse", "Home / Zimaboard", "Unraid host, disks, GPU and Docker containers on the Zimaboard, stored in ClickHouse",
                ["zimaboard", "unraid", "clickhouse"], [var_ds(), var_query("container", container_sql, "Container")], b.panels, time_from="now-6h"))
