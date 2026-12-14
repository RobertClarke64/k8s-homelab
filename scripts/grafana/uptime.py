"""Generates the uptime dashboard from Alloy's blackbox probes of every public hostname."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

BB = "ServiceName LIKE 'integrations/blackbox/%' AND Attributes['probe'] != '' AND Attributes['probe'] IN (${probe:singlequote})"
PROBE = "Attributes['probe']"
DAY = 86400

def metric(m):
    return f"{BB} AND MetricName = '{m}'"

# Latest reading of each probe. Probes marked certificate: ignore in Alloy's values have no expiry here: the certificate isn't ours
NOW = (f"SELECT {PROBE} AS probe, argMaxIf(Value, TimeUnix, MetricName = 'probe_success') AS up, "
       f"argMaxIf(Value, TimeUnix, MetricName = 'probe_http_status_code') AS code, "
       f"argMaxIf(Value, TimeUnix, MetricName = 'probe_duration_seconds') AS seconds, "
       f"argMaxIf(Value, TimeUnix, MetricName = 'probe_ssl_earliest_cert_expiry' AND Attributes['certificate'] != 'ignore') AS expiry FROM {TABLE} WHERE {BB} "
       f"AND MetricName IN ('probe_success', 'probe_http_status_code', 'probe_duration_seconds', 'probe_ssl_earliest_cert_expiry') "
       f"AND {LATEST} GROUP BY probe")
RANGE = (f"SELECT {PROBE} AS probe, avg(Value) AS availability, countIf(Value = 0) AS failed FROM {TABLE} WHERE {metric('probe_success')} "
         f"AND $__timeFilter(TimeUnix) GROUP BY probe")

b = Builder()
y = 0
hero(b, "Services up", f"SELECT countIf(up = 1) FROM ({NOW})", "none", 0, y, colour=GOOD, desc="Public hostnames answering right now")
hero(b, "Down", f"SELECT countIf(up = 0) FROM ({NOW})", "none", 4, y, background=True, thresholds=steps((None, GOOD), (1, CRITICAL)),
     desc="Timeouts, connection or TLS failures, or server errors")
hero(b, "Availability", f"SELECT avg(Value) FROM {TABLE} WHERE {metric('probe_success')} AND $__timeFilter(TimeUnix)", "percentunit", 8, y,
     decimals=2, thresholds=status_steps(0.99, 0.95, higher_is_worse=False), desc="Share of all probes in the time range that succeeded")
hero(b, "Typical response", f"SELECT median(seconds) FROM ({NOW}) WHERE up = 1", "s", 12, y, colour=SERIES[0],
     desc="Median response time of the services that are up")
hero(b, "Slowest response", f"SELECT max(seconds) FROM ({NOW}) WHERE up = 1", "s", 16, y, thresholds=status_steps(1, 5),
     desc="The slowest service that is up")
hero(b, "Certificate expires in", f"SELECT min(expiry) - toUnixTimestamp($__toTime) FROM ({NOW}) WHERE expiry > 0", "s", 20, y, background=True,
     thresholds=steps((None, CRITICAL), (7 * DAY, WARNING), (14 * DAY, GOOD)), desc="The soonest-expiring TLS certificate. cert-manager renews when a third of its lifetime is left, 15 days for Let's Encrypt's 45-day certificates")
y += 4

strip(b, "Up or down", f"SELECT $__timeInterval(TimeUnix) AS t, {PROBE} AS g, min(Value) AS value FROM {TABLE} WHERE {metric('probe_success')} "
      f"AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t", 0, y, w=14, h=22,
      mappings=[{"type": "value", "options": {"1": {"text": "up", "color": GOOD}, "0": {"text": "down", "color": CRITICAL}}}],
      desc="Red where any probe in the interval failed")
strip(b, "Response time", f"SELECT $__timeInterval(TimeUnix) AS t, {PROBE} AS g, avg(Value) AS value FROM {TABLE} WHERE {metric('probe_duration_seconds')} "
      f"AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t", 14, y, w=10, h=22, thresholds=blue_steps(1), unit="s", legend=True,
      desc="Brighter is slower, up to a second and beyond")
for p in b.panels[-1:]:
    p["options"]["mergeValues"] = False
y += 22

bars(b, "Downtime per day", f"SELECT toStartOfDay(TimeUnix) AS t, 'downtime' AS g, countIf(Value = 0) * 60 AS value FROM {TABLE} "
     f"WHERE {metric('probe_success')} AND $__timeFilter(TimeUnix) GROUP BY t ORDER BY t", "s", 0, y, w=8, h=9, interval="1d",
     overrides=[by_name("downtime", {"id": "color", "value": fixed(CRITICAL)})], desc="Failed probe-minutes, added up across services")
line(b, "Slowest five", f"SELECT $__timeInterval(TimeUnix) AS t, {PROBE} AS g, avg(Value) AS value FROM {TABLE} WHERE {metric('probe_duration_seconds')} "
     f"AND $__timeFilter(TimeUnix) AND {PROBE} IN (SELECT probe FROM ({NOW}) WHERE up = 1 ORDER BY seconds DESC LIMIT 5) GROUP BY t, g ORDER BY t",
     "s", 8, y, w=16, h=9, desc="The five slowest services that are up now")
y += 9

b.table("Services",
        f"SELECT n.probe AS service, n.up AS status, n.code AS http, n.seconds AS response, r.availability AS availability, r.failed AS failed, "
        f"if(n.expiry > 0, n.expiry - toUnixTimestamp($__toTime), NULL) AS certificate FROM ({NOW}) AS n LEFT JOIN ({RANGE}) AS r USING (probe) ORDER BY n.up, r.availability, n.probe",
        0, y, w=24, h=14, desc="failed counts probe minutes that failed in the time range",
        overrides=[by_name("status", *status_cell({"1": ("up", GOOD), "0": ("down", CRITICAL)})),
                   by_name("response", *gauge_cell("s", 0, 1, status_steps(0.5, 2))),
                   by_name("availability", *gauge_cell("percentunit", 0.9, 1, status_steps(0.99, 0.95, higher_is_worse=False))),
                   by_name("certificate", {"id": "unit", "value": "s"}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                           {"id": "color", "value": {"mode": "thresholds"}},
                           {"id": "thresholds", "value": steps((None, CRITICAL), (7 * DAY, WARNING), (14 * DAY, GOOD))})])

probe_sql = f"SELECT DISTINCT Attributes['probe'] FROM {TABLE} WHERE ServiceName LIKE 'integrations/blackbox/%' AND MetricName = 'probe_success' AND $__timeFilter(TimeUnix) ORDER BY 1"
write(dashboard("services-uptime", "Services / Uptime", "Up or down, response time and certificates for every public hostname, from Alloy's blackbox probes",
                ["uptime", "probes", "clickhouse"], [var_ds(), var_query("probe", probe_sql, "Service")], b.panels, time_from="now-24h"))
