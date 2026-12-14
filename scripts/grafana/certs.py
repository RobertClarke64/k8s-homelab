"""Generates the certificates dashboard from cert-manager metrics."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

CM = "ServiceName = 'cert-manager'"
DAY = 86400
CERT = "concat(Attributes['exported_namespace'], '/', Attributes['name'])"

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

def per_cert(metric):
    return (f"SELECT {CERT} AS cert, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {CM} AND MetricName = '{metric}' AND {LATEST} GROUP BY cert")

EXPIRY = steps((None, "red"), (7 * DAY, "orange"), (15 * DAY, "green"))

b = Builder()
y = 0
b.row("Certificates", y); y += 1
b.stat("Soonest expiry", f"SELECT min(v) - toUnixTimestamp($__toTime) FROM ({per_cert('certmanager_certificate_expiration_timestamp_seconds')})", "s", 0, y,
       thresholds=EXPIRY, desc="Let's Encrypt certificates last 45 days and cert-manager renews them two thirds of the way through, so this should stay above 15 days")
b.stat("Certificates", f"SELECT count() FROM ({per_cert('certmanager_certificate_expiration_timestamp_seconds')})", "none", 4, y)
b.stat("Not ready",
       f"SELECT countIf(v = 0) FROM (SELECT {CERT} AS cert, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {CM} AND MetricName = 'certmanager_certificate_ready_status' "
       f"AND Attributes['condition'] = 'True' AND {LATEST} GROUP BY cert)", "none", 8, y, thresholds=red_above(1))
b.stat("Issuers ready",
       f"SELECT concat(toString(countIf(v = 1)), ' / ', toString(count())) FROM (SELECT Attributes['name'] AS n, argMax(Value, TimeUnix) AS v FROM {TABLE} "
       f"WHERE {CM} AND MetricName = 'certmanager_clusterissuer_ready_status' AND Attributes['condition'] = 'True' AND {LATEST} GROUP BY n)", "none", 12, y)
b.stat("Sync errors", f"SELECT sum(d) FROM ({range_steps(chr(39).join(['MetricName = ', 'certmanager_controller_sync_error_count', '']), CM)})", "none", 16, y,
       thresholds=red_above(1), desc="Controller sync errors in the time range")
b.stat("ACME errors",
       f"SELECT sum(d) FROM ({range_steps(chr(39).join(['MetricName = ', 'certmanager_http_acme_client_request_count', '']), CM)}) WHERE NOT startsWith(aa['status'], '2')",
       "none", 20, y, thresholds=red_above(1), desc="Requests to Let's Encrypt that didn't return 2xx in the time range")
y += 4
b.table("Certificates",
        f"SELECT Attributes['exported_namespace'] AS namespace, Attributes['name'] AS certificate, any(Attributes['issuer_name']) AS issuer, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'certmanager_certificate_expiration_timestamp_seconds') * 1000 AS expires, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'certmanager_certificate_expiration_timestamp_seconds') - toUnixTimestamp($__toTime) AS expires_in, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'certmanager_certificate_renewal_timestamp_seconds') * 1000 AS renews, "
        f"argMaxIf(Value, TimeUnix, MetricName = 'certmanager_certificate_not_before_timestamp_seconds') * 1000 AS issued "
        f"FROM {TABLE} WHERE {CM} AND MetricName IN ('certmanager_certificate_expiration_timestamp_seconds', 'certmanager_certificate_renewal_timestamp_seconds', "
        f"'certmanager_certificate_not_before_timestamp_seconds') AND {LATEST} GROUP BY namespace, certificate ORDER BY expires_in",
        0, y, w=24, h=7, overrides=[
            *[{"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "dateTimeAsIso"}]} for n in ("expires", "renews", "issued")],
            {"matcher": {"id": "byName", "options": "expires_in"}, "properties": [
                {"id": "unit", "value": "s"}, {"id": "displayName", "value": "expires in"}, {"id": "custom.cellOptions", "value": {"type": "color-background"}},
                {"id": "thresholds", "value": EXPIRY}]}])
y += 7

b.row("Controller", y); y += 1
b.ts("Let's Encrypt requests",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'certmanager_http_acme_client_request_count', '']), 'concat(Attributes[' + chr(39) + 'action' + chr(39) + '], ' + chr(39) + ' ' + chr(39) + ', Attributes[' + chr(39) + 'status' + chr(39) + '])', CM, False)}) GROUP BY t, g ORDER BY t",
     "short", 0, y, bars=True, legend_calcs=("sum",), interval="1h", desc="By action and HTTP status. Activity comes in bursts around renewals")
b.ts("Controller syncs",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'certmanager_controller_sync_call_count', '']), 'Attributes[' + chr(39) + 'controller' + chr(39) + ']', CM)}) GROUP BY t, g ORDER BY t",
     "ops", 12, y, stack=True, interval="5m")

write(dashboard("certificates-clickhouse", "Infrastructure / Certificates", "TLS certificate expiry and renewal from cert-manager, stored in ClickHouse",
                ["cert-manager", "tls", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
