"""Generates the UniFi network dashboard from unpoller: console health, internet connection, Wi-Fi and clients."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

UP = "ServiceName = 'unpoller'"
NAME = "Attributes['name']"
ROUTER = "Attributes['name'] = 'Dream Router'"

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

def latest(metric, cond="1"):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {UP} AND MetricName = '{metric}' AND {cond} AND {LATEST}"

def series(metric, label, cond="1", agg="avg", scale=""):
    return (f"SELECT $__timeInterval(TimeUnix) AS t, {label} AS g, {agg}(Value){scale} AS value FROM {TABLE} WHERE {UP} "
            f"AND MetricName = '{metric}' AND {cond} AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t")

def rate(metrics, label, scale=" * 8"):
    """Per-second rate of counters, in bits when scale is * 8."""
    cond = "MetricName IN (" + ", ".join(f"'{m}'" for m in metrics) + ")"
    return f"SELECT t, g, sum(r){scale} AS value FROM ({deltas(cond, label, UP)}) GROUP BY t, g ORDER BY t"

# Latest state of each client, by MAC address, with the labels of its most recent series
CLIENTS = (f"SELECT Attributes['mac'] AS mac, argMax(Attributes['name'], TimeUnix) AS name, argMax(Attributes['wired'], TimeUnix) AS wired, "
           f"argMax(Attributes['ap_name'], TimeUnix) AS ap, argMax(Attributes['essid'], TimeUnix) AS ssid, argMax(Attributes['radio'], TimeUnix) AS radio, "
           f"argMax(Attributes['radio_proto'], TimeUnix) AS proto, argMax(Attributes['network'], TimeUnix) AS network, argMax(Attributes['ip'], TimeUnix) AS ip, "
           f"argMaxIf(Value, TimeUnix, MetricName = 'unpoller_client_uptime_seconds') AS uptime, "
           f"argMaxIf(Value, TimeUnix, MetricName = 'unpoller_client_radio_signal_db') AS signal FROM {TABLE} WHERE {UP} "
           f"AND MetricName IN ('unpoller_client_uptime_seconds', 'unpoller_client_radio_signal_db') AND {LATEST} GROUP BY mac")
BAND = "multiIf(radio = 'ng', '2.4 GHz', radio = 'na', '5 GHz', radio = '6e', '6 GHz', radio)"
SIGNAL = steps((None, "red"), (-75, "orange"), (-67, "green"))

b = Builder()
y = 0
b.row("Dream Router", y); y += 1
b.stat("Memory", latest("unpoller_device_memory_utilization_ratio", ROUTER), "percentunit", 0, y, decimals=0,
       thresholds=steps((None, "green"), (0.75, "orange"), (0.9, "red")),
       desc="The Dream Router's memory use. unpoller once leaked memory inside UniFi OS consoles; a climb over days here would be the first sign")
b.stat("CPU", latest("unpoller_device_cpu_utilization_ratio", ROUTER), "percentunit", 4, y, decimals=0,
       thresholds=steps((None, "green"), (0.7, "orange"), (0.9, "red")))
b.stat("Temperature", f"SELECT max(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {UP} AND MetricName = 'unpoller_device_temperature_celsius' "
       f"AND {ROUTER} AND {LATEST} GROUP BY Attributes['temp_area'])", "celsius", 8, y, decimals=0,
       thresholds=steps((None, "green"), (70, "orange"), (85, "red")))
b.stat("Uptime", latest("unpoller_device_uptime_seconds", ROUTER), "s", 12, y, thresholds=steps((None, "orange"), (86400, "green")))
b.stat("Clients", f"SELECT count() FROM ({CLIENTS})", "none", 16, y, desc="Wired and wireless clients connected now")
b.stat("Updates available", latest("unpoller_controller_update_available"), "none", 20, y,
       thresholds=steps((None, "green"), (1, "orange")), mappings=[{"type": "value", "options": {"0": {"text": "None"}}}])
y += 4
b.ts("Memory used", series("unpoller_device_memory_used_bytes", NAME), "bytes", 0, y, w=12, legend_calcs=("min", "max", "lastNotNull"),
     interval="5m", desc="Look for a steady climb that doesn't come back down")
b.ts("CPU", series("unpoller_device_cpu_utilization_ratio", NAME), "percentunit", 12, y, w=12, legend_calcs=("mean", "max"), interval="5m")
y += 8

b.row("Internet", y); y += 1
b.stat("Download now", f"SELECT ({latest('unpoller_device_wan_receive_rate_bytes', ROUTER)}) * 8", "bps", 0, y)
b.stat("Upload now", f"SELECT ({latest('unpoller_device_wan_transmit_rate_bytes', ROUTER)}) * 8", "bps", 4, y)
b.stat("Latency", latest("unpoller_device_wan_latency_seconds", ROUTER), "s", 8, y, thresholds=steps((None, "green"), (0.03, "orange"), (0.1, "red")))
b.stat("Availability", latest("unpoller_device_wan_availability_percent", ROUTER), "percent", 12, y, decimals=1,
       thresholds=steps((None, "red"), (99, "orange"), (99.9, "green")), desc="As the router's WAN monitors measure it")
b.stat("Speed test download", f"SELECT ({latest('unpoller_device_speedtest_download')}) * 1000000", "bps", 16, y, desc="The router's last speed test")
b.stat("Speed test upload", f"SELECT ({latest('unpoller_device_speedtest_upload')}) * 1000000", "bps", 20, y)
y += 4
b.ts("Internet traffic", rate(("unpoller_device_wan_receive_bytes_total", "unpoller_device_wan_transmit_bytes_total"),
     "if(MetricName LIKE '%receive%', 'download', 'upload')"), "bps", 0, y, w=12, legend_calcs=("mean", "max"), interval="5m")
b.ts("Latency by monitor", series("unpoller_device_wan_monitor_latency_average_seconds", "concat(Attributes['monitor_type'], ' ', Attributes['target'])"),
     "s", 12, y, w=12, legend_calcs=("mean", "max"), interval="5m", desc="The router's WAN monitors: pings and DNS lookups to fixed targets")
y += 8
b.ts("Speed tests", f"SELECT t, g, value * 1000000 AS value FROM ({series('unpoller_device_speedtest_download', chr(39) + 'download' + chr(39))} "
     f"UNION ALL {series('unpoller_device_speedtest_upload', chr(39) + 'upload' + chr(39))}) ORDER BY t".replace(" ORDER BY t UNION ALL", " UNION ALL"),
     "bps", 0, y, w=12, legend_calcs=("min", "mean"), interval="1h")
b.ts("Packets dropped", rate(("unpoller_device_wan_receive_dropped_total", "unpoller_device_wan_transmit_dropped_total"),
     "if(MetricName LIKE '%receive%', 'received', 'sent')", ""), "pps", 12, y, w=12, legend_calcs=("sum",), interval="5m")
y += 8

b.row("Wi-Fi", y); y += 1
b.ts("Clients by access point",
     f"SELECT t, g, count(DISTINCT mac) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, if(Attributes['wired'] = 'true', 'wired', Attributes['ap_name']) AS g, "
     f"Attributes['mac'] AS mac FROM {TABLE} WHERE {UP} AND MetricName = 'unpoller_client_uptime_seconds' AND $__timeFilter(TimeUnix)) GROUP BY t, g ORDER BY t",
     "none", 0, y, w=8, stack=True, legend_calcs=("lastNotNull", "max"), interval="5m")
b.ts("Channel utilisation", series("unpoller_device_radio_channel_utilization_total_ratio",
     "concat(Attributes['name'], ' ', multiIf(Attributes['radio'] = 'ng', '2.4 GHz', Attributes['radio'] = 'na', '5 GHz', Attributes['radio'] = '6e', '6 GHz', Attributes['radio']))"),
     "percentunit", 8, y, w=8, legend_calcs=("mean", "max"), interval="5m", desc="Share of airtime in use on each radio's channel, by any device nearby")
b.ts("Weakest signals", f"SELECT t, g, value FROM ({series('unpoller_client_radio_signal_db', NAME)}) WHERE g IN (SELECT name FROM ({CLIENTS}) "
     f"WHERE wired = 'false' ORDER BY signal LIMIT 6) ORDER BY t", "dB", 16, y, w=8, legend_calcs=("lastNotNull", "min"), interval="5m",
     desc="The six wireless clients with the weakest signal now. Below about -70 dB connections get slow or drop")
y += 8
b.table("Clients",
        f"SELECT c.name AS name, if(c.wired = 'true', 'wired', c.ap) AS connection, c.ssid AS ssid, if(c.wired = 'true', '', {BAND}) AS band, "
        f"c.signal AS signal, c.network AS network, c.ip AS ip, c.uptime AS uptime, t.down AS downloaded, t.up AS uploaded FROM ({CLIENTS}) AS c LEFT JOIN "
        f"(SELECT aa['mac'] AS mac, sumIf(d, mm = 'unpoller_client_transmit_bytes_total') AS down, sumIf(d, mm = 'unpoller_client_receive_bytes_total') AS up "
        f"FROM ({range_steps(chr(39).join(['MetricName IN (', 'unpoller_client_transmit_bytes_total', ', ', 'unpoller_client_receive_bytes_total', ')']), UP)}) "
        f"GROUP BY mac) AS t USING (mac) ORDER BY downloaded DESC",
        0, y, w=24, h=12, desc="Downloaded and uploaded are from the client's point of view, over the time range",
        overrides=[{"matcher": {"id": "byName", "options": "signal"}, "properties": [{"id": "unit", "value": "dB"},
                       {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "thresholds", "value": SIGNAL}]},
                   {"matcher": {"id": "byName", "options": "uptime"}, "properties": [{"id": "unit", "value": "s"}]},
                   *[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "decbytes"}]} for n in ("downloaded", "uploaded")]])

write(dashboard("unifi-clickhouse", "Network / UniFi",
                "Dream Router health, internet connection, Wi-Fi and clients from unpoller, stored in ClickHouse",
                ["network", "unifi", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
