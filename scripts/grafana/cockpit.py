"""Generates the homelab cockpit: one card per question worth asking when something feels off, each linking to its detailed dashboard."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

T = TABLE
NOW = "TimeUnix > now() - INTERVAL 5 MINUTE"
BB = "ServiceName LIKE 'integrations/blackbox/%' AND Attributes['probe'] != ''"
KSM = "ServiceName = 'kube-state-metrics'"
NE = "ServiceName = 'prometheus-node-exporter' AND Attributes['node'] != ''"
HA = "ServiceName = 'homeassistant'"
UP = "ServiceName = 'unpoller'"

DAY = "TimeUnix > toStartOfHour(now()) - INTERVAL 23 HOUR"
HOUR = "toDateTime(toStartOfHour(TimeUnix)) AS h"

def card(key, title, level, headline, detail, link, source, breakdown="''", spark=None):
    """One card: level 0 is fine, 1 needs a look, 2 is a problem. breakdown is shown when the card is opened, and spark is an
    optional (per_hour_sql, kind, unit, label[, dashboard]) sparkline of the last 24 hours; kind fail draws non-zero hours as failures,
    and kind checks takes outage/blip counts from probe_hours. unit is singular|plural, and clicking a bar opens that hour on the
    dashboard, the card's own unless one is given."""
    sql, kind, unit, label, *rest = spark or ("", "", "", "")
    bars = hourly(sql, packed=kind == "checks") if sql else "''"
    spark_link = f"/d/{rest[0] if rest else link}"
    return (f"SELECT '{key}' AS key, '{title}' AS title, toUInt8({level}) AS level, toString({headline}) AS headline, toString({detail}) AS detail, "
            f"'/d/{link}' AS link, toString({breakdown}) AS items, toString({bars}) AS spark, '{kind}' AS kind, '{unit}' AS unit, "
            f"'{label}' AS spark_label, '{spark_link}' AS spark_link FROM ({source})")

def items(rows, links=False):
    """A card's breakdown, from rows of (ord, label, value, level), plus link when links is set, packed into one string: fields
    split by char(31), rows by char(30)."""
    link = "toString(link)" if links else "''"
    return (f"(SELECT arrayStringConcat(arrayMap(r -> concat(r.2, char(31), r.3, char(31), toString(r.4), char(31), r.5), arraySort(r -> r.1, "
            f"groupArray((ord, toString(label), toString(value), toUInt8(level), {link})))), char(30)) FROM ({rows}))")

def hourly(per_hour, packed=False):
    """24 hourly values from rows of (h, v), oldest first and comma-separated, with a blank for an hour with no data. A packed v
    is already a string."""
    at = "toStartOfHour(now()) - toIntervalHour(23 - i)"
    value, cell = ("v", f"m[{at}]") if packed else ("toFloat64(v)", f"toString(round(m[{at}], 2))")
    return (f"(SELECT arrayStringConcat(arrayMap(i -> if(mapContains(m, {at}), {cell}, ''), range(24)), ',') "
            f"FROM (SELECT mapFromArrays(groupArray(h), groupArray({value})) AS m FROM ({per_hour})))")

def probe_hours(where):
    """Failed checks per hour as outage/blips: a failure next to another for the same probe is part of an outage, and one on
    its own is a blip, as in the feed."""
    return (f"SELECT h, concat(toString(countIf(ok = 0 AND (before = 0 OR after = 0))), '/', toString(countIf(ok = 0 AND before != 0 AND after != 0))) AS v "
            f"FROM (SELECT {HOUR}, Value AS ok, lagInFrame(Value, 1, 1) OVER w AS before, leadInFrame(Value, 1, 1) OVER w AS after FROM {T} "
            f"WHERE {BB} AND MetricName = 'probe_success' AND {where} AND {DAY} "
            f"WINDOW w AS (PARTITION BY Attributes['probe'] ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING)) GROUP BY h")

def ago(seconds):
    s = f"toUInt64(greatest(0, {seconds}))"
    return (f"multiIf({s} < 60, 'just now', {s} < 3600, concat(toString(intDiv({s}, 60)), ' min ago'), {s} < 86400, concat(toString(intDiv({s}, 3600)), ' h ago'), "
            f"{s} < 172800, '1 day ago', concat(toString(intDiv({s}, 86400)), ' days ago'))")

PROBES_NOW = f"SELECT Attributes['probe'] AS probe, argMaxIf(Value, TimeUnix, MetricName = 'probe_success') AS up, argMaxIf(Value, TimeUnix, MetricName = 'probe_duration_seconds') AS s FROM {T} WHERE {BB} AND MetricName IN ('probe_success', 'probe_duration_seconds') AND {NOW} GROUP BY probe"
LAST_FAILURE = ago("dateDiff('second', maxIf(TimeUnix, Value = 0), now())")
SPEEDTEST_AGO = ago("toUnixTimestamp(now()) - argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_speedtest_rundate_seconds')")
# Each Postgres cluster's backups, from the Barman Cloud plugin's metrics; has is 0 for a cluster without them. CNPG's own
# backup metrics stay at 0 with the plugin, and its WAL archiver reports success even when there's nowhere to archive to,
# so neither shows whether a cluster is backed up
PG_BACKUPS = (f"SELECT u.ns AS ns, p.has AS has, p.last AS last, p.failed AS failed, p.first AS first, w.f AS f, w.a AS a FROM "
              f"(SELECT DISTINCT Attributes['namespace'] AS ns FROM {T} WHERE MetricName = 'cnpg_collector_up' AND {NOW}) AS u LEFT JOIN "
              f"(SELECT Attributes['namespace'] AS ns, 1 AS has, "
              f"argMaxIf(Value, TimeUnix, MetricName = 'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp') AS last, "
              f"argMaxIf(Value, TimeUnix, MetricName = 'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp') AS failed, "
              f"argMaxIf(Value, TimeUnix, MetricName = 'barman_cloud_cloudnative_pg_io_first_recoverability_point') AS first FROM {T} "
              f"WHERE MetricName LIKE 'barman_cloud_cloudnative_pg_io_%' AND {NOW} GROUP BY ns) AS p USING (ns) LEFT JOIN "
              f"(SELECT Attributes['namespace'] AS ns, argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_failure') AS f, "
              f"argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_archival') AS a FROM {T} "
              f"WHERE MetricName IN ('cnpg_pg_stat_archiver_seconds_since_last_failure', 'cnpg_pg_stat_archiver_seconds_since_last_archival') AND {NOW} GROUP BY ns) AS w USING (ns)")
# A backed-up cluster needs a look when archiving fails, its last backup failed, or the nightly backup is over a day and a half old
PG_PROBLEM = "((f >= 0 AND f < a) OR failed > last OR toUnixTimestamp(now()) - last > 129600)"
# The weekly restore test's latest run and last pass, from the JSON line it logs. Matching on LogAttributeItems uses its
# text index, so only the granules with the job's lines are read; a map lookup like LogAttributes['container'] reads them
# all. Ten days covers the weekly runs and the 8 days after which a test counts as overdue
RESTORE_TEST = ("SELECT argMax(r, t) AS result, argMax(cluster, t) AS cluster, toUnixTimestamp(max(t)) AS at, toUnixTimestamp(maxIf(t, r = 'ok')) AS passed, "
                "argMax(tables, t) AS tables, argMax(seconds, t) AS seconds FROM (SELECT Timestamp AS t, JSONExtractString(Body, 'restore_test') AS r, "
                "JSONExtractString(Body, 'cluster') AS cluster, JSONExtractInt(Body, 'tables') AS tables, JSONExtractInt(Body, 'seconds') AS seconds "
                "FROM default.otel_logs WHERE has(LogAttributeItems, 'namespace=restore-test') AND has(LogAttributeItems, 'container=restore-test') "
                "AND JSONHas(Body, 'restore_test') AND Timestamp > now() - INTERVAL 10 DAY)")
RESTORE_PROBLEM = "(result = 'fail' OR toUnixTimestamp(now()) - passed > 691200)"
CARDS = [
    card("services", "Services", "if(down > 0, 2, 0)", "if(down > 0, concat(toString(down), ' down'), concat('All ', toString(total), ' up'))",
         "if(down > 0, arrayStringConcat(names, ', '), 'Every public address answered its last check')", "services-status",
         f"SELECT countIf(up = 0) AS down, count() AS total, groupArrayIf(probe, up = 0) AS names FROM ({PROBES_NOW}) WHERE probe != 'vpn'",
         breakdown=items(f"SELECT (up, -s) AS ord, probe AS label, if(up = 0, 'Down', concat(toString(round(s * 1000)), ' ms')) AS value, if(up = 0, 2, 0) AS level, "
                         f"concat('/d/services-uptime?var-probe=', encodeURLComponent(probe)) AS link FROM ({PROBES_NOW}) WHERE probe != 'vpn'", links=True),
         spark=(probe_hours("Attributes['probe'] != 'vpn'"), "checks", "failed check|failed checks", "Failed checks, last 24 h", "services-uptime")),
    card("vpn", "VPN tunnel", "if(up = 1, 0, 2)", "if(up = 1, 'Up', 'Down')",
         "if(up = 1, concat('Answered through the tunnel in ', toString(round(s * 1000)), ' ms'), 'Traffic through binhex-qbittorrentvpn is hanging; its WireGuard config may have expired')",
         "services-uptime?var-probe=vpn", f"SELECT any(up) AS up, any(s) AS s FROM ({PROBES_NOW}) WHERE probe = 'vpn'",
         breakdown=items(f"SELECT 1 AS ord, 'Response time' AS label, concat(toString(round(s * 1000)), ' ms') AS value, 0 AS level FROM ({PROBES_NOW}) WHERE probe = 'vpn' UNION ALL "
                         f"SELECT 2, 'Failed checks in 24 h', toString(countIf(Value = 0)), if(countIf(Value = 0) > 0, 1, 0) FROM {T} WHERE {BB} AND MetricName = 'probe_success' AND Attributes['probe'] = 'vpn' AND {DAY} UNION ALL "
                         f"SELECT 3, 'Last failure', if(countIf(Value = 0) = 0, 'None in 24 h', {LAST_FAILURE}), 0 FROM {T} "
                         f"WHERE {BB} AND MetricName = 'probe_success' AND Attributes['probe'] = 'vpn' AND {DAY}"),
         spark=(probe_hours("Attributes['probe'] = 'vpn'"), "checks", "failed check|failed checks", "Failed checks, last 24 h")),
    card("kubernetes", "Kubernetes", "multiIf(not_ready > 0, 2, stuck > 0 OR apps_bad > 0, 1, 0)",
         "multiIf(not_ready > 0, concat(toString(not_ready), ' node(s) not ready'), stuck > 0, concat(toString(stuck), ' pod(s) not running'), apps_bad > 0, concat(toString(apps_bad), ' app(s) need syncing'), 'Healthy')",
         "concat(toString(nodes), ' nodes · ', toString(running), ' pods running · ', toString(apps), ' Argo CD apps')", "k8s-workloads-clickhouse",
         f"SELECT (SELECT countIf(v = 0) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_node_status_condition' AND Attributes['condition'] = 'Ready' AND Attributes['status'] = 'true' AND {NOW} GROUP BY Attributes['node'])) AS not_ready, "
         f"(SELECT uniqExact(Attributes['node']) FROM {T} WHERE {KSM} AND MetricName = 'kube_node_info' AND {NOW}) AS nodes, "
         f"(SELECT countIf(v = 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_pod_status_phase' AND Attributes['phase'] IN ('Pending', 'Failed', 'Unknown') AND {NOW} GROUP BY Attributes['namespace'], Attributes['pod'], Attributes['phase'])) AS stuck, "
         f"(SELECT countIf(v = 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_pod_status_phase' AND Attributes['phase'] = 'Running' AND {NOW} GROUP BY Attributes['namespace'], Attributes['pod'])) AS running, "
         f"(SELECT countIf(h != 'Healthy' OR s != 'Synced') FROM (SELECT argMax(Attributes['health_status'], TimeUnix) AS h, argMax(Attributes['sync_status'], TimeUnix) AS s FROM {T} WHERE MetricName = 'argocd_app_info' AND {NOW} GROUP BY Attributes['name'])) AS apps_bad, "
         f"(SELECT uniqExact(Attributes['name']) FROM {T} WHERE MetricName = 'argocd_app_info' AND {NOW}) AS apps",
         breakdown=items(f"SELECT 1 AS ord, Attributes['node'] AS label, if(argMax(Value, TimeUnix) = 1, 'Ready', 'Not ready') AS value, if(argMax(Value, TimeUnix) = 1, 0, 2) AS level, "
                         f"concat('/d/k8s-nodes-clickhouse?var-node=', encodeURLComponent(label)) AS link FROM {T} "
                         f"WHERE {KSM} AND MetricName = 'kube_node_status_condition' AND Attributes['condition'] = 'Ready' AND Attributes['status'] = 'true' AND {NOW} GROUP BY label UNION ALL "
                         f"SELECT 2, concat(ns, '/', pod), phase, 1, concat('/d/k8s-workloads-clickhouse?var-namespace=', encodeURLComponent(ns)) FROM (SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['phase'] AS phase, argMax(Value, TimeUnix) AS v FROM {T} "
                         f"WHERE {KSM} AND MetricName = 'kube_pod_status_phase' AND Attributes['phase'] IN ('Pending', 'Failed', 'Unknown') AND {NOW} GROUP BY ns, pod, phase) WHERE v = 1 UNION ALL "
                         f"SELECT 3, concat('Argo CD ', name), concat(h, ' · ', s), 1, '' FROM (SELECT Attributes['name'] AS name, argMax(Attributes['health_status'], TimeUnix) AS h, argMax(Attributes['sync_status'], TimeUnix) AS s FROM {T} "
                         f"WHERE MetricName = 'argocd_app_info' AND {NOW} GROUP BY name) WHERE h != 'Healthy' OR s != 'Synced'", links=True),
         spark=(f"SELECT {HOUR}, uniqExactIf((Attributes['namespace'], Attributes['pod']), Value = 1) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_pod_status_phase' "
                f"AND Attributes['phase'] IN ('Pending', 'Failed', 'Unknown') AND {DAY} GROUP BY h", "fail", "pod not running|pods not running", "Pods not running, last 24 h")),
    card("ha-backup", "Home Assistant backups", "if(ha_days > 2, 1, 0)",
         "if(ha_days < 1, concat(toString(round(ha_days * 24)), ' h ago'), concat(toString(round(ha_days)), ' days ago'))",
         "if(ha_days > 2, 'Automatic backups are failing; Settings → System → Logs says why', 'Last automatic backup copied to the NAS')",
         "ha-health-clickhouse",
         f"SELECT (toUnixTimestamp(now()) - argMax(Value, TimeUnix)) / 86400 AS ha_days FROM {T} WHERE {HA} AND MetricName = 'hass_sensor_timestamp_seconds' "
         f"AND Attributes['entity'] = 'sensor.backup_last_successful_automatic_backup' AND {NOW}",
         breakdown=items(f"SELECT r.1 AS ord, r.2 AS label, r.3 AS value, r.4 AS level FROM (SELECT ok, tried, next, mib FROM (SELECT "
                         f"argMaxIf(Value, TimeUnix, e = 'sensor.backup_last_successful_automatic_backup' AND MetricName = 'hass_sensor_timestamp_seconds') AS ok, "
                         f"argMaxIf(Value, TimeUnix, e = 'sensor.backup_last_attempted_automatic_backup' AND MetricName = 'hass_sensor_timestamp_seconds') AS tried, "
                         f"argMaxIf(Value, TimeUnix, e = 'sensor.backup_next_scheduled_automatic_backup' AND MetricName = 'hass_sensor_timestamp_seconds') AS next, "
                         f"argMaxIf(Value, TimeUnix, e = 'sensor.backup_last_successful_automatic_backup_size' AND MetricName = 'hass_sensor_data_size_mib') AS mib "
                         f"FROM (SELECT Attributes['entity'] AS e, * FROM {T} WHERE {HA} AND Attributes['entity'] LIKE 'sensor.backup_%' AND {NOW}))) "
                         f"ARRAY JOIN [(1, 'Last success', {ago('toUnixTimestamp(now()) - ok')}, toUInt8(0)), "
                         f"(2, 'Last attempt', if(tried > ok, concat('Failed, ', {ago('toUnixTimestamp(now()) - tried')}), 'Succeeded'), toUInt8(tried > ok)), "
                         f"(3, 'Next run', if(next > toUnixTimestamp(now()), concat('in ', toString(intDiv(toUInt64(next - toUnixTimestamp(now())), 3600)), ' h'), 'Not scheduled'), toUInt8(next <= toUnixTimestamp(now()))), "
                         f"(4, 'Size', formatReadableSize(mib * 1048576), toUInt8(0))] AS r")),
    card("pg-backup", "Postgres backups", f"if(failing > 0 OR {RESTORE_PROBLEM}, 1, 0)",
         "multiIf(failing > 0, concat(toString(failing), ' failing'), result = 'fail', 'Restore test failed', "
         f"{RESTORE_PROBLEM}, 'Restore test overdue', concat(toString(covered), ' of ', toString(total), ' backed up'))",
         "concat(if(covered > 0, concat('Newest backup ', " + ago("toUnixTimestamp(now()) - newest") + "), 'No backups yet'), "
         "if(passed > 0, concat(' · restore tested ', " + ago("toUnixTimestamp(now()) - passed") + "), ''), "
         "if(empty(uncovered), '', concat(' · ', arrayStringConcat(uncovered, ', '), if(length(uncovered) = 1, ' has', ' have'), ' no backups')))",
         "postgres-clickhouse",
         f"SELECT * FROM (SELECT countIf(has = 1) AS covered, count() AS total, countIf(has = 1 AND {PG_PROBLEM}) AS failing, groupArrayIf(ns, has = 0) AS uncovered, "
         f"max(last) AS newest FROM ({PG_BACKUPS})) AS b CROSS JOIN ({RESTORE_TEST}) AS rt",
         breakdown=items(f"SELECT ns AS ord, ns AS label, multiIf(has = 0, 'Not backed up', f >= 0 AND f < a, concat('WAL archiving failing since ', {ago('f')}), "
                         f"failed > last, concat('Last backup failed ', {ago('toUnixTimestamp(now()) - failed')}), "
                         f"concat('Backed up ', {ago('toUnixTimestamp(now()) - last')}, ' · restorable back to ', formatDateTime(toDateTime(first), '%e %b'))) AS value, "
                         f"if(has = 0 OR {PG_PROBLEM}, 1, 0) AS level, concat('/d/postgres-clickhouse?var-cluster=', encodeURLComponent(ns)) AS link FROM ({PG_BACKUPS}) UNION ALL "
                         # Sorts after the clusters
                         f"SELECT '~' AS ord, 'Restore test' AS label, multiIf(at = 0, 'Not run yet', result = 'fail', concat(cluster, ' failed ', {ago('toUnixTimestamp(now()) - at')}), "
                         f"concat(cluster, ' passed ', {ago('toUnixTimestamp(now()) - at')}, ' · ', toString(tables), ' tables in ', toString(seconds), ' s')) AS value, "
                         f"if({RESTORE_PROBLEM}, 1, 0) AS level, '' AS link FROM ({RESTORE_TEST}) AS rt", links=True),
         spark=(f"SELECT h, sum(d) AS v FROM (SELECT {HOUR}, max(Value) - min(Value) AS d FROM {T} WHERE MetricName = 'cnpg_pg_stat_archiver_archived_count' AND {DAY} "
                f"GROUP BY h, Attributes['namespace']) GROUP BY h", "value", "WAL file archived|WAL files archived", "WAL files archived, last 24 h")),
    card("storage", "Storage", "multiIf(smart_bad > 0, 2, fullest > 0.85 OR hottest > 50, 1, 0)",
         "multiIf(smart_bad > 0, concat(toString(smart_bad), ' disk(s) failing'), fullest > 0.85, concat('A disk is ', toString(round(fullest * 100)), '% full'), hottest > 50, concat('A disk is at ', toString(round(hottest)), '°C'), 'Healthy')",
         "concat('Fullest node disk ', toString(round(fullest * 100)), '% · NAS ', formatReadableSize(nas_free), ' free · ', toString(smart_total), ' disks pass SMART')",
         "zimaboard-clickhouse",
         f"SELECT (SELECT max(1 - a / nullIf(sz, 0)) FROM (SELECT argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') AS a, argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes') AS sz FROM {T} WHERE {NE} AND Attributes['fstype'] IN ('xfs', 'ext4', 'btrfs') AND Attributes['mountpoint'] NOT LIKE '/var/lib/kubelet/%' AND MetricName IN ('node_filesystem_avail_bytes', 'node_filesystem_size_bytes') AND {NOW} GROUP BY Attributes['node'], Attributes['mountpoint'])) AS fullest, "
         f"(SELECT min(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE ServiceName = 'exportarr' AND match(MetricName, '_rootfolder_freespace_bytes$') AND {NOW} GROUP BY MetricName, Attributes['path'])) AS nas_free, "
         f"(SELECT countIf(v < 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE MetricName = 'smartctl_device_smart_status' AND {NOW} GROUP BY Attributes['device'])) AS smart_bad, "
         f"(SELECT count() FROM (SELECT 1 FROM {T} WHERE MetricName = 'smartctl_device_smart_status' AND {NOW} GROUP BY Attributes['device'])) AS smart_total, "
         f"(SELECT max(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE MetricName = 'smartctl_device_temperature' AND Attributes['temperature_type'] IN ('', 'current') AND {NOW} GROUP BY Attributes['device'])) AS hottest",
         breakdown=items(f"SELECT (1, -u) AS ord, concat(node, ' ', mount) AS label, concat(toString(round(u * 100)), '% used') AS value, if(u > 0.85, 1, 0) AS level FROM (SELECT Attributes['node'] AS node, Attributes['mountpoint'] AS mount, "
                         f"1 - argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') / nullIf(argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes'), 0) AS u FROM {T} "
                         f"WHERE {NE} AND Attributes['fstype'] IN ('xfs', 'ext4', 'btrfs') AND Attributes['mountpoint'] NOT LIKE '/var/lib/kubelet/%' AND MetricName IN ('node_filesystem_avail_bytes', 'node_filesystem_size_bytes') AND {NOW} GROUP BY node, mount) UNION ALL "
                         f"SELECT (2, 0), 'NAS media share', concat(formatReadableSize(min(v)), ' free'), 0 FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE ServiceName = 'exportarr' AND match(MetricName, '_rootfolder_freespace_bytes$') AND {NOW} GROUP BY MetricName, Attributes['path']) UNION ALL "
                         f"SELECT (3, -t), concat(d, if(m = '', '', concat(' · ', m))), concat(toString(round(t)), '°C · ', if(ok >= 1, 'SMART OK', 'SMART failing')), multiIf(ok < 1, 2, t > 50, 1, 0) FROM (SELECT Attributes['device'] AS d, "
                         f"anyIf(Attributes['model_name'], Attributes['model_name'] != '') AS m, argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_temperature' AND Attributes['temperature_type'] IN ('', 'current')) AS t, "
                         f"argMaxIf(Value, TimeUnix, MetricName = 'smartctl_device_smart_status') AS ok FROM {T} WHERE MetricName IN ('smartctl_device', 'smartctl_device_temperature', 'smartctl_device_smart_status') AND {NOW} GROUP BY d)"),
         spark=(f"SELECT h, max(v) AS v FROM (SELECT {HOUR}, avg(Value) AS v FROM {T} WHERE MetricName = 'smartctl_device_temperature' AND Attributes['temperature_type'] IN ('', 'current') AND {DAY} "
                f"GROUP BY h, Attributes['device']) GROUP BY h", "value", "°C|°C", "Hottest disk, last 24 h")),
    card("internet", "Internet", "if(avail < 99 OR latency_ms > 100, 1, 0)",
         "concat(toString(round(down_mbps)), ' / ', toString(round(up_mbps)), ' Mbps')",
         "concat('Latency ', toString(round(latency_ms)), ' ms · ', toString(round(avail, 1)), '% of checks OK')", "unifi-clickhouse",
         f"SELECT (SELECT min(v) FROM (SELECT avg(Value) AS v FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_wan_monitor_availability_percent' AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY Attributes['target'])) AS avail, "
         f"(SELECT avg(Value) * 1000 FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_wan_latency_seconds' AND TimeUnix > now() - INTERVAL 10 MINUTE) AS latency_ms, "
         f"(SELECT argMax(Value, TimeUnix) FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_speedtest_download' AND TimeUnix > now() - INTERVAL 1 DAY) AS down_mbps, "
         f"(SELECT argMax(Value, TimeUnix) FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_speedtest_upload' AND TimeUnix > now() - INTERVAL 1 DAY) AS up_mbps",
         breakdown=items(f"SELECT 1 AS ord, 'Speed test' AS label, concat(toString(round(argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_speedtest_download'))), ' / ', "
                         f"toString(round(argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_speedtest_upload'))), ' Mbps · ', {SPEEDTEST_AGO}) AS value, 0 AS level "
                         f"FROM {T} WHERE {UP} AND MetricName IN ('unpoller_device_speedtest_download', 'unpoller_device_speedtest_upload', 'unpoller_device_speedtest_rundate_seconds') AND TimeUnix > now() - INTERVAL 1 DAY UNION ALL "
                         f"SELECT 2, Attributes['target'], concat(toString(round(avgIf(Value, MetricName = 'unpoller_device_wan_monitor_availability_percent'), 1)), '% · ', "
                         f"toString(round(avgIf(Value, MetricName = 'unpoller_device_wan_monitor_latency_average_seconds') * 1000)), ' ms'), if(avgIf(Value, MetricName = 'unpoller_device_wan_monitor_availability_percent') < 99, 1, 0) "
                         f"FROM {T} WHERE {UP} AND MetricName IN ('unpoller_device_wan_monitor_availability_percent', 'unpoller_device_wan_monitor_latency_average_seconds') AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY Attributes['target']"),
         spark=(f"SELECT {HOUR}, avg(Value) * 1000 AS v FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_wan_latency_seconds' AND {DAY} GROUP BY h", "value", "ms|ms", "WAN latency, last 24 h")),
    card("certificates", "Certificates", "multiIf(days < 7, 2, days < 14, 1, 0)", "concat(toString(floor(days)), ' days left')",
         "if(days < 14, 'cert-manager should have renewed by now', 'cert-manager renews them at 15 days')", "certificates-clickhouse",
         f"SELECT (min(v) - toUnixTimestamp(now())) / 86400 AS days FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {BB} AND MetricName = 'probe_ssl_earliest_cert_expiry' "
         f"AND Attributes['certificate'] != 'ignore' AND Value > 0 AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY Attributes['probe'])",
         # One row per certificate, named by the names it covers, as in the certificate alert
         breakdown=items(f"SELECT d AS ord, c.names AS label, concat(formatDateTime(toDateTime(min(e.v)), '%e %b'), ' · ', toString(d), ' days left · ', toString(count()), if(count() = 1, ' site', ' sites')) AS value, "
                         f"multiIf(d < 7, 2, d < 14, 1, 0) AS level, toUInt32(floor((min(e.v) - toUnixTimestamp(now())) / 86400)) AS d FROM "
                         f"(SELECT Attributes['probe'] AS probe, argMax(Value, TimeUnix) AS v FROM {T} WHERE {BB} AND MetricName = 'probe_ssl_earliest_cert_expiry' "
                         f"AND Attributes['certificate'] != 'ignore' AND Value > 0 AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY probe) AS e INNER JOIN "
                         f"(SELECT Attributes['probe'] AS probe, argMax(Attributes['subjectalternative'], TimeUnix) AS names FROM {T} WHERE {BB} AND MetricName = 'probe_ssl_last_chain_info' "
                         f"AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY probe) AS c USING (probe) GROUP BY label")),
    card("router", "Dream Router", "if(mem > 0.9, 1, 0)", "concat('Memory ', toString(round(mem * 100)), '%')",
         "concat('CPU ', toString(round(cpu * 100)), '% · ', toString(clients), ' clients')", "unifi-clickhouse",
         f"SELECT argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_memory_utilization_ratio') AS mem, argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_cpu_utilization_ratio') AS cpu, "
         f"(SELECT uniqExact(Attributes['mac']) FROM {T} WHERE {UP} AND MetricName = 'unpoller_client_uptime_seconds' AND {NOW}) AS clients "
         f"FROM {T} WHERE {UP} AND Attributes['name'] = 'Dream Router' AND MetricName IN ('unpoller_device_memory_utilization_ratio', 'unpoller_device_cpu_utilization_ratio') AND {NOW}",
         breakdown=items(f"SELECT r.1 AS ord, r.2 AS label, r.3 AS value, r.4 AS level FROM (SELECT argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_cpu_utilization_ratio') AS cpu, "
                         f"argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_memory_utilization_ratio') AS mem, argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_temperature_celsius') AS temp, "
                         f"argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_uptime_seconds') AS up FROM {T} WHERE {UP} AND Attributes['name'] = 'Dream Router' "
                         f"AND MetricName IN ('unpoller_device_cpu_utilization_ratio', 'unpoller_device_memory_utilization_ratio', 'unpoller_device_temperature_celsius', 'unpoller_device_uptime_seconds') AND {NOW}) "
                         f"ARRAY JOIN [(1, 'CPU', concat(toString(round(cpu * 100)), '%'), toUInt8(0)), (2, 'Memory', concat(toString(round(mem * 100)), '%'), toUInt8(mem > 0.9)), "
                         f"(3, 'Temperature', concat(toString(round(temp)), '°C'), toUInt8(0)), (4, 'Up for', concat(toString(intDiv(toUInt64(up), 86400)), ' days'), toUInt8(0))] AS r"),
         spark=(f"SELECT {HOUR}, avg(Value) * 100 AS v FROM {T} WHERE {UP} AND Attributes['name'] = 'Dream Router' AND MetricName = 'unpoller_device_cpu_utilization_ratio' AND {DAY} GROUP BY h",
                "value", "% CPU|% CPU", "CPU, last 24 h")),
    card("telemetry", "Telemetry", "if(per_min = 0, 2, 0)", "if(per_min = 0, 'Nothing arriving', concat(toString(round(per_min / 1000)), 'k samples/min'))",
         "concat(toString(round(logs_per_min)), ' log lines/min into ClickHouse')", "observability-health-clickhouse",
         f"SELECT (SELECT count() / 5 FROM {T} WHERE {NOW}) AS per_min, (SELECT count() / 5 FROM default.otel_logs WHERE Timestamp > now() - INTERVAL 5 MINUTE) AS logs_per_min",
         breakdown=items(f"SELECT (1, -n) AS ord, ServiceName AS label, concat(toString(round(n / 5000, 1)), 'k samples/min') AS value, 0 AS level FROM "
                         f"(SELECT ServiceName, count() AS n FROM {T} WHERE {NOW} GROUP BY ServiceName ORDER BY n DESC LIMIT 6) UNION ALL "
                         f"SELECT (2, -n), concat(ns, ' logs'), concat(toString(round(n / 5)), ' lines/min'), 0 FROM (SELECT LogAttributes['namespace'] AS ns, count() AS n FROM default.otel_logs "
                         f"WHERE Timestamp > now() - INTERVAL 5 MINUTE GROUP BY ns ORDER BY n DESC LIMIT 3)"),
         spark=(f"SELECT {HOUR}, count() AS v FROM {T} WHERE {DAY} GROUP BY h", "value", "sample|samples", "Samples per hour, last 24 h")),
]
CARDS_SQL = " UNION ALL ".join(CARDS)

# What changed in the last day, newest first: one row per event, with its time in milliseconds. Alerts firing and
# resolving are added in the browser, from Grafana's alert annotations
# Kubernetes events, matched through LogAttributeItems' text index, like the restore test's results
EVENTS = "default.otel_logs WHERE has(LogAttributeItems, 'job=loki.source.kubernetes_events') AND Timestamp > now() - INTERVAL 1 DAY"
LAST_DAY = "TimeUnix > now() - INTERVAL 1 DAY"
CHANGES = "'/d/k8s-changes-clickhouse'"
UPTIME = "'/d/services-uptime'"
# One probe's view of the uptime dashboard
UPTIME_PROBE = "concat('/d/services-uptime?var-probe=', encodeURLComponent(probe))"
def event(t, kind, title, detail, level, link, source):
    """One kind of feed row. link is an expression for the dashboard to open, which the template opens around the row's time."""
    return (f"SELECT toInt64({t}) AS t, '{kind}' AS kind, toString({title}) AS title, toString({detail}) AS detail, toUInt8({level}) AS level, "
            f"toString({link}) AS link FROM ({source})")

# Each change in a probe's result, with the time of the change before it, so a return to up knows when it went down
PROBE_CHANGES = (f"SELECT probe, t, v, lagInFrame(t, 1, toDateTime(0)) OVER (PARTITION BY probe ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS pt FROM "
                 f"(SELECT probe, t, v FROM (SELECT Attributes['probe'] AS probe, TimeUnix AS t, Value AS v, lagInFrame(Value, 1, -1) OVER "
                 f"(PARTITION BY Attributes['probe'] ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS pv FROM {T} WHERE {BB} "
                 f"AND MetricName = 'probe_success' AND {LAST_DAY}) WHERE pv >= 0 AND v != pv)")
OUTAGES = f"SELECT probe, t, dateDiff('second', pt, t) AS secs FROM ({PROBE_CHANGES}) WHERE v = 1 AND pt > toDateTime(0)"
FEED = [
    event("created * 1000", "Rollout", "concat(ns, '/', if(deployment = '', rs, deployment))", "'New revision rolled out'", 0, CHANGES,
          f"SELECT r.ns AS ns, r.rs AS rs, r.created AS created, o.deployment AS deployment FROM (SELECT Attributes['namespace'] AS ns, Attributes['replicaset'] AS rs, max(Value) AS created FROM {T} WHERE {KSM} AND MetricName = 'kube_replicaset_created' "
          f"AND {NOW} GROUP BY ns, rs HAVING created > toUnixTimestamp(now() - INTERVAL 1 DAY)) AS r LEFT JOIN (SELECT Attributes['namespace'] AS ns, Attributes['replicaset'] AS rs, "
          f"any(Attributes['owner_name']) AS deployment FROM {T} WHERE {KSM} AND MetricName = 'kube_replicaset_owner' AND {NOW} GROUP BY ns, rs) AS o USING (ns, rs)"),
    # Deploying often syncs one app many times in a row, so an app's syncs less than an hour apart share a row, which opens the
    # whole run on the changes dashboard
    event("last * 1000", "Sync", "app",
          "if(n = 1, replaceRegexpAll(latest, '([0-9a-f]{7})[0-9a-f]{33}', '\\\\1'), concat(toString(n), ' syncs over ', "
          "if(last - first < 3600, concat(toString(greatest(1, intDiv(last - first, 60))), ' min'), concat(toString(round((last - first) / 3600, 1)), ' h')), "
          "if(failed > 0, concat(' · ', toString(failed), ' failed'), ''), if(sha = '', '', concat(' · latest ', substring(sha, 1, 7)))))",
          "failed > 0",
          "concat('/d/k8s-changes-clickhouse?from=', toString(first * 1000 - 1800000), '&to=', toString(last * 1000 + 1800000))",
          f"SELECT app, max(ts) AS last, min(ts) AS first, count() AS n, countIf(position(msg, 'succeeded') = 0) AS failed, argMax(msg, ts) AS latest, "
          f"extract(latest, '[0-9a-f]{{40}}') AS sha FROM (SELECT app, ts, msg, sum(starts) OVER (PARTITION BY app ORDER BY ts ROWS UNBOUNDED PRECEDING) AS run FROM "
          f"(SELECT app, ts, msg, if(ts - lagInFrame(ts, 1, 0) OVER (PARTITION BY app ORDER BY ts ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) > 3600, 1, 0) AS starts FROM "
          f"(SELECT LogAttributes['name'] AS app, toUnixTimestamp(Timestamp) AS ts, LogAttributes['msg'] AS msg FROM {EVENTS} "
          f"AND has(LogAttributeItems, 'kind=Application') AND has(LogAttributeItems, 'reason=OperationCompleted')))) GROUP BY app, run"),
    event("toUnixTimestamp(t) * 1000", "Restart", "concat(ns, '/', pod)", "concat(container, ' restarted', if(n > 1, concat(' ', toString(n), ' times'), ''))", 1,
          "concat('/d/k8s-workloads-clickhouse?var-namespace=', encodeURLComponent(ns))",
          f"SELECT TimeUnix AS t, Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['container'] AS container, Value - pv AS n FROM "
          f"(SELECT TimeUnix, Attributes, Value, lagInFrame(Value) OVER w AS pv, lagInFrame(TimeUnix) OVER w AS pt FROM {T} WHERE {KSM} "
          f"AND MetricName = 'kube_pod_container_status_restarts_total' AND {LAST_DAY} "
          f"WINDOW w AS (PARTITION BY cityHash64(Attributes) ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) WHERE pt > toDateTime(0) AND Value > pv"),
    # Warnings come in bursts, such as failed readiness checks while a pod starts, so one row per reason
    event("toUnixTimestamp(last) * 1000", "Warning", "reason", "concat(toString(n), if(n = 1, ' event', ' events'), if(objects > 1, concat(' on ', toString(objects), ' objects'), ''), ' · latest ', latest)", 1, "'/d/k8s-workloads-clickhouse?var-event_type=Warning'",
          f"SELECT LogAttributes['reason'] AS reason, max(Timestamp) AS last, count() AS n, uniqExact(LogAttributes['namespace'], LogAttributes['name']) AS objects, "
          f"argMax(concat(LogAttributes['namespace'], '/', LogAttributes['name']), Timestamp) AS latest FROM {EVENTS} AND has(LogAttributeItems, 'type=Warning') GROUP BY reason"),
    event("toUnixTimestamp(t) * 1000", "Probe", "probe", "concat('Down for ', toString(greatest(1, round(secs / 60))), ' min')", 1, UPTIME_PROBE,
          f"SELECT * FROM ({OUTAGES}) WHERE secs > 90"),
    event("toUnixTimestamp(since) * 1000", "Probe", "probe", "'Down since this time'", 2, UPTIME_PROBE,
          f"SELECT probe, max(t) AS since FROM ({PROBE_CHANGES}) GROUP BY probe HAVING argMax(v, t) = 0"),
    # A probe failing a single check now and then would flood the feed, so those are counted together
    event("toUnixTimestamp(last) * 1000", "Probe", "'Single failed checks'", "concat(toString(n), if(n = 1, ' blip', ' blips'), ' · ', arrayStringConcat(probes, ', '))", 0, UPTIME,
          f"SELECT max(t) AS last, count() AS n, groupUniqArray(probe) AS probes FROM ({OUTAGES}) WHERE secs <= 90 HAVING n > 0"),
]
FEED_SQL = "SELECT * FROM (" + " UNION ALL ".join(FEED) + ") ORDER BY t DESC LIMIT 40"

# The banner's answer for each level, used by the template and again by the alerts strip when an alert raises the level
ANSWERS = ["Yes, all good", "Mostly, a few things to look at", "No, something needs attention"]

HELPERS = f"const answers = {json.dumps(ANSWERS)};" + r"""
const hb = context.handlebars;
hb.registerHelper('word', (l) => ['OK', 'Check', 'Problem'][l] || '?');
hb.registerHelper('answer', (l) => answers[l]);
const when = (t) => new Date(+t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
hb.registerHelper('when', when);
hb.registerHelper('clock', () => when(Date.now()));
// A dashboard link opened on the half hour either side of a time, unless it has its own time range
const around = (link, t) => (link.includes('from=') ? link : `${link}${link.includes('?') ? '&' : '?'}from=${+t - 18e5}&to=${+t + 18e5}`);
hb.registerHelper('around', around);
// An object rather than a number, because Handlebars' with skips its block for 0
hb.registerHelper('worst', (rows) => ({ level: Math.max(0, ...(rows || []).map((r) => r.level)) }));
hb.registerHelper('count', (rows, l) => (rows || []).filter((r) => r.level === l).length);
hb.registerHelper('ordered', (rows) => {
  const order = ['services', 'vpn', 'kubernetes', 'ha-backup', 'pg-backup', 'storage', 'internet', 'certificates', 'router', 'telemetry'];
  return [...(rows || [])].sort((a, b) => b.level - a.level || order.indexOf(a.key) - order.indexOf(b.key));
});
// Unpacks a card's breakdown: fields split by \x1f, rows by \x1e
hb.registerHelper('breakdown', (s) => (s || '').split('\x1e').filter(Boolean).map((r) => {
  const [label, value, level, link] = r.split('\x1f');
  return { label, value, level: +level, link };
}));
const compact = (v) => (v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e4 ? `${Math.round(v / 1e3)}k` : `${Math.round(v * 10) / 10}`);
// 24 hourly bars, oldest first. A fail sparkline draws hours with failures in red and clean hours as a short green tick; a
// checks one draws hours with an outage in red, scaled to the outage's failed checks, and hours with only blips as a short amber mark.
// The last bar is the hour in progress, drawn fainter. Each bar links to its hour on the given dashboard
hb.registerHelper('bars', (s, kind, units, link) => {
  if (!s) return null;
  const [one, many] = units.split('|');
  const checks = kind === 'checks';
  const values = s.split(',').map((v) => (v === '' ? null : checks ? v.split('/').map(Number) : +v));
  const max = Math.max(0, ...values.filter((v) => v !== null).map((v) => (checks ? v[0] : v)));
  const count = (n) => `${compact(n)} ${n === 1 ? one : many}`;
  const hour = new Date();
  hour.setMinutes(0, 0, 0);
  return { bars: values.map((v, i) => {
    const start = hour.getTime() - (23 - i) * 3600e3;
    const at = new Date(start).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const href = `${link}${link.includes('?') ? '&' : '?'}from=${start}&to=${start + 3600e3}`;
    if (v === null) return { href, cls: 'gap', h: 100, tip: `${at} · no data` };
    if (checks) {
      const [outage, blips] = v;
      const also = blips ? `, plus ${blips} single` : '';
      if (outage) return { href, cls: 'bad', h: Math.max(35, (outage / max) * 100), tip: `${at} · outage, ${count(outage)}${also}` };
      return blips ? { href, cls: 'blip', h: 30, tip: `${at} · ${count(blips)}, none in a row` } : { href, cls: 'ok', h: 14, tip: `${at} · none` };
    }
    if (kind === 'fail') return v > 0 ? { href, cls: 'bad', h: Math.max(35, (v / max) * 100), tip: `${at} · ${compact(v)} ${v === 1 ? one : many}` } : { href, cls: 'ok', h: 14, tip: `${at} · none` };
    return { href, cls: 'val', h: max ? Math.max(6, (v / max) * 100) : 6, tip: `${at} · ${compact(v)} ${v === 1 ? one : many}` };
  }).map((b, i, all) => (i === all.length - 1 ? { ...b, cls: `${b.cls} now`, tip: `${b.tip} so far` } : b)) };
});
"""

# The dashboard refreshes every minute, which redraws the cards, so remember which ones were opened or closed. The key
# includes the level, so a card that changes state falls back to its default: open when there's something wrong
KEEP_OPEN = r"""
const store = 'cockpit-open';
const read = () => JSON.parse(sessionStorage.getItem(store) || '{}');
const cards = [...context.element.querySelectorAll('details[data-key]')];
const saved = read();
cards.forEach((d) => {
  const k = `${d.dataset.key}:${d.dataset.level}`;
  if (k in saved) d.open = saved[k];
});
const onToggle = (e) => {
  const d = e.target;
  const s = read();
  s[`${d.dataset.key}:${d.dataset.level}`] = d.open;
  sessionStorage.setItem(store, JSON.stringify(s));
};
cards.forEach((d) => d.addEventListener('toggle', onToggle));
"""

# Firing alerts, fetched from Grafana's Alertmanager with the viewer's own session, each with buttons to silence it. The
# last list is kept on this, which persists between renders, so a refresh doesn't flash "Loading". A firing alert raises
# the banner too: a critical one to a problem, any other to a look
ALERTS = f"const answers = {json.dumps(ANSWERS)};" + r"""
const strip = context.element.querySelector('.alerts');
const hero = context.element.querySelector('.hero');
const api = '/api/alertmanager/grafana/api/v2';
const { notifySuccess, notifyError } = context.grafana;
const self = this;
let alive = true;
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};
const call = async (method, path, body) => {
  const r = await fetch(path, { method, credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const text = await r.text();
  if (!r.ok) {
    let message = text.slice(0, 200);
    try { message = JSON.parse(text).message || message; } catch (e) {}
    throw new Error(`${r.status} ${message}`);
  }
  return text ? JSON.parse(text) : null;
};
const clock = (d) => d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const since = (d) => {
  const m = Math.max(0, Math.round((Date.now() - d) / 60000));
  return m < 60 ? `${m} min` : m < 1440 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} days`;
};
const morning = () => {
  const d = new Date();
  if (d.getHours() >= 9) d.setDate(d.getDate() + 1);
  d.setHours(9, 0, 0, 0);
  return d;
};
const rank = (a) => (a.status.state === 'suppressed' ? 3 : { critical: 0, warning: 1 }[a.labels.severity] ?? 2);

const act = async (verb, done, work) => {
  try {
    await work();
    notifySuccess([done]);
  } catch (e) {
    notifyError([`Couldn't ${verb} the alert`, e.message]);
  }
  load();
};
// Matches every label, so it silences this alert and no other
const silence = (a, until) => act('silence', 'Silenced', async () => {
  self.user = self.user || (await call('GET', '/api/user')).login;
  const matchers = Object.entries(a.labels).map(([name, value]) => ({ name, value, isRegex: false, isEqual: true }));
  await call('POST', `${api}/silences`, { matchers, startsAt: new Date().toISOString(), endsAt: until.toISOString(), createdBy: self.user, comment: 'Silenced from the cockpit' });
});
const unsilence = (a) => act('unsilence', 'Unsilenced', () => Promise.all(a.status.silencedBy.map((id) => call('DELETE', `${api}/silence/${id}`))));

const fact = (name, text, cls = '') => {
  const f = hero && hero.querySelector(`[data-fact="${name}"]`);
  if (!f) return;
  f.className = `fact ${cls}`;
  f.querySelector('.v').textContent = text;
};
const banner = (active, silenced) => {
  if (!hero) return;
  const level = Math.max(+hero.dataset.level, ...active.map((a) => (a.labels.severity === 'critical' ? 2 : 1)));
  hero.className = `hero l${level}`;
  hero.querySelector('.a').textContent = answers[level];
  const quiet = silenced ? ` · ${silenced} silenced` : '';
  fact('alerts', active.length ? `${active.length} firing${quiet}` : `None firing${quiet}`, active.length ? `l${level}` : '');
};

const draw = ({ alerts, ends }) => {
  if (!alive || !strip) return;
  const active = alerts.filter((a) => a.status.state !== 'suppressed');
  const firing = active.length;
  banner(active, alerts.length - firing);
  // The banner says when nothing's firing, so the strip only shows when there's an alert to act on
  strip.hidden = !alerts.length;
  if (!alerts.length) return;
  const head = el('div', 'alerts-head');
  head.append(el('span', '', firing ? `${firing} alert${firing === 1 ? '' : 's'} firing` : 'No alerts firing'), el('span', 'muted', alerts.length > firing ? `${alerts.length - firing} silenced` : ''));
  const rows = alerts.map((a) => {
    const quiet = a.status.state === 'suppressed';
    const row = el('div', `alert ${quiet ? 'quiet' : a.labels.severity || ''}`);
    const text = el('div', 'alert-text');
    text.append(el('div', 'alert-title', a.annotations.summary || a.labels.alertname), el('div', 'alert-desc', a.annotations.description || ''));
    const meta = el('div', 'alert-meta');
    const end = Math.max(0, ...(a.status.silencedBy || []).map((id) => ends[id] || 0));
    meta.append(el('span', 'muted', quiet ? `silenced until ${clock(new Date(end))}` : `for ${since(new Date(a.startsAt))}`));
    const links = [['Open', a.generatorURL], ['Dashboard', a.annotations.dashboard_url]].filter(([, href]) => href);
    links.forEach(([name, href]) => {
      const l = el('a', 'link', name);
      l.href = href;
      meta.append(l);
    });
    const buttons = quiet ? [['Unsilence', () => unsilence(a)]]
      : [['Silence 1 h', () => silence(a, new Date(Date.now() + 3600e3))], [`Until ${clock(morning())}`, () => silence(a, morning())]];
    buttons.forEach(([name, run]) => {
      const btn = el('button', 'btn', name);
      btn.type = 'button';
      btn.addEventListener('click', () => {
        btn.disabled = true;
        run();
      });
      meta.append(btn);
    });
    row.append(el('span', 'dot'), text, meta);
    return row;
  });
  strip.replaceChildren(head, ...rows);
};

const load = async () => {
  try {
    // The heartbeat always fires, to tell healthchecks.io that alerting works, so it isn't a problem to show
    const alerts = (await call('GET', `${api}/alerts?active=true&silenced=true&inhibited=true`))
      .filter((a) => a.status.state !== 'unprocessed' && a.labels.heartbeat !== 'true')
      .sort((x, y) => rank(x) - rank(y) || new Date(x.startsAt) - new Date(y.startsAt));
    const ends = {};
    if (alerts.some((a) => a.status.state === 'suppressed')) {
      (await call('GET', `${api}/silences`)).forEach((s) => { ends[s.id] = new Date(s.endsAt).getTime(); });
    }
    self.alerts = { alerts, ends };
    draw(self.alerts);
  } catch (e) {
    if (!alive || !strip) return;
    strip.hidden = false;
    strip.replaceChildren(el('div', 'alerts-empty', `Couldn't load alerts: ${e.message}`));
    fact('alerts', 'Unavailable');
  }
};
if (self.alerts) draw(self.alerts);
load();
"""

# Alerts firing and resolving, from Grafana's alert annotations, merged into the feed by time. The newest rows stay in
# view and the rest go under Show more
FEED = r"""
const feed = context.element.querySelector('.feed');
const shown = 8;
// The same as the template's when helper, which this code can't reach
const when = (t) => new Date(+t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
const day = (t) => (new Date(+t).toDateString() === new Date().toDateString() ? 'Today' : 'Yesterday');
// A Today or Yesterday heading before each row that starts a new day
const withDays = (rows) => rows.flatMap((r, i) => (i === 0 || day(r.dataset.t) !== day(rows[i - 1].dataset.t) ? [el('div', 'day', day(r.dataset.t)), r] : [r]));
const labelsOf = (text) => {
  const m = /\{(.*)\}/.exec(text || '');
  if (!m) return {};
  return Object.fromEntries(m[1].split(/, (?=[\w.]+=)/).map((p) => [p.slice(0, p.indexOf('=')), p.slice(p.indexOf('=') + 1)]));
};
const alertRows = (notes) => notes
  .filter((n) => n.newState.startsWith('Alerting') || (n.prevState.startsWith('Alerting') && n.newState.startsWith('Normal')))
  .filter((n) => labelsOf(n.text).heartbeat !== 'true')
  .map((n) => {
    const fired = n.newState.startsWith('Alerting');
    const { alertname, grafana_folder, severity, ...rest } = labelsOf(n.text);
    const level = fired ? (severity === 'critical' ? 2 : 1) : 0;
    const row = el('a', `ev l${level} from-alerts`);
    row.dataset.t = n.time;
    row.href = `/alerting/list?search=${encodeURIComponent(n.alertName || alertname || '')}`;
    const extra = Object.values(rest).join(' · ');
    row.append(el('span', 'when', when(n.time)), el('span', 'dot'), el('span', 'kind', 'Alert'), el('span', 'ev-title', n.alertName || alertname || 'Alert'),
      el('span', 'ev-detail', `${fired ? 'Fired' : 'Resolved'}${extra ? ` · ${extra}` : ''}`));
    return row;
  });
const arrange = (notes) => {
  if (!alive || !feed) return;
  feed.querySelectorAll('.ev.from-alerts').forEach((r) => r.remove());
  const rows = [...feed.querySelectorAll('.ev'), ...alertRows(notes)].sort((x, y) => y.dataset.t - x.dataset.t);
  const [list, rest] = feed.querySelectorAll('.feed-list');
  list.replaceChildren(...withDays(rows.slice(0, shown)));
  rest.replaceChildren(...withDays(rows.slice(shown)));
  const more = feed.querySelector('.feed-more');
  more.hidden = rows.length <= shown;
  more.querySelector('summary').textContent = `Show ${rows.length - shown} more`;
  feed.querySelector('.feed-empty').hidden = rows.length > 0;
  if (rows.length) fact('latest', `${when(rows[0].dataset.t)} · ${rows[0].querySelector('.ev-title').textContent}`);
};
const loadFeed = async () => {
  try {
    self.notes = await call('GET', `/api/annotations?type=alert&from=${Date.now() - 864e5}&to=${Date.now()}&limit=500`);
  } catch (e) {
    self.notes = self.notes || [];
  }
  arrange(self.notes);
};
arrange(self.notes || []);
loadFeed();
"""

AFTER_RENDER = KEEP_OPEN + ALERTS + FEED + r"""
return () => {
  alive = false;
  cards.forEach((d) => d.removeEventListener('toggle', onToggle));
};
"""

CONTENT = """<div class="cockpit">
{{#with (worst data.[0])}}<div class="hero l{{level}}" data-level="{{level}}"><div class="ring"></div><div><div class="q">Is everything OK?</div>
<div class="a">{{answer level}}</div></div>
<div class="facts"><div class="fact"><span class="k">Checks</span><span class="v">{{count @root.data.[0] 0}} of {{@root.data.[0].length}} OK</span></div>
<div class="fact" data-fact="alerts"><span class="k">Alerts</span><span class="v">…</span></div>
<div class="fact" data-fact="latest"><span class="k">Latest event</span><span class="v">{{#with @root.data.[1].[0]}}{{when t}} · {{title}}{{else}}None today{{/with}}</span></div>
<div class="fact"><span class="k">Updated</span><span class="v">{{clock}}</span></div></div></div>{{/with}}
<div class="alerts" hidden></div>
<div class="cards">
{{#each (ordered data.[0])}}<details class="card l{{level}}" data-key="{{key}}" data-level="{{level}}"{{#if level}} open{{/if}}>
<summary><div class="top"><span class="title">{{title}}</span><span class="pill">{{word level}}</span></div>
<div class="headline">{{headline}}</div><div class="detail">{{detail}}</div>
<div class="trend">{{#with (bars spark kind unit spark_link)}}<div class="spark">{{#each bars}}<a class="b" href="{{href}}"><span class="fill {{cls}}" style="height: {{h}}%"></span><span class="tip">{{tip}}</span></a>{{/each}}</div>
<div class="axis"><span>{{../spark_label}}</span><span>now</span></div>{{/with}}</div>
<div class="chev"></div></summary>
<div class="body">{{#each (breakdown items)}}<a class="item l{{level}}"{{#if link}} href="{{link}}"{{/if}}><span class="dot"></span><span class="label">{{label}}</span><span class="value">{{value}}</span></a>{{/each}}
<a class="open" href="{{link}}">Open dashboard →</a></div>
</details>
{{/each}}
</div>
<div class="feed"><div class="feed-head">Changed in the last 24 hours</div>
<div class="feed-empty">Nothing changed</div>
<div class="feed-list">{{#each data.[1]}}<a class="ev l{{level}}" data-t="{{t}}" href="{{around link t}}"><span class="when">{{when t}}</span><span class="dot"></span><span class="kind">{{kind}}</span><span class="ev-title">{{title}}</span><span class="ev-detail">{{detail}}</span></a>{{/each}}</div>
<details class="feed-more" data-key="feed-more" data-level="0" hidden><summary></summary><div class="feed-list"></div></details>
</div>
</div>"""

STYLES = f"""
.cockpit {{ max-width: 1800px; margin: 0 auto; padding: 8px 4px 20px; container-type: inline-size; }}
.hero {{ display: flex; flex-wrap: wrap; align-items: center; gap: 22px; padding: 26px 28px; border-radius: 16px; margin-bottom: 18px; border: 1px solid rgba(255,255,255,0.08); }}
.hero.l0 {{ background: radial-gradient(120% 140% at 0% 0%, rgba(12,163,12,0.30), rgba(12,163,12,0.04) 60%); }}
.hero.l1 {{ background: radial-gradient(120% 140% at 0% 0%, rgba(250,178,25,0.28), rgba(250,178,25,0.04) 60%); }}
.hero.l2 {{ background: radial-gradient(120% 140% at 0% 0%, rgba(208,59,59,0.34), rgba(208,59,59,0.05) 60%); }}
.ring {{ width: 46px; height: 46px; border-radius: 50%; flex: none; border: 5px solid; }}
.l0 .ring {{ border-color: {GOOD}; box-shadow: 0 0 24px rgba(12,163,12,0.45); }}
.l1 .ring {{ border-color: {WARNING}; box-shadow: 0 0 24px rgba(250,178,25,0.4); }}
.l2 .ring {{ border-color: {CRITICAL}; box-shadow: 0 0 24px rgba(208,59,59,0.5); animation: glow 1.8s ease-in-out infinite; }}
@keyframes glow {{ 50% {{ box-shadow: 0 0 6px rgba(208,59,59,0.2); }} }}
.q {{ color: #c3c2b7; font-size: 14px; letter-spacing: .02em; }}
.a {{ color: #f0efec; font-size: 26px; font-weight: 650; margin-top: 2px; }}
.facts {{ margin-left: auto; display: flex; flex-wrap: wrap; gap: 14px 36px; }}
.fact {{ display: flex; flex-direction: column; gap: 3px; min-width: 0; }}
.fact .k {{ color: {MUTED}; font-size: 11px; text-transform: uppercase; letter-spacing: .08em; }}
.fact .v {{ color: #f0efec; font-size: 15px; font-weight: 600; font-feature-settings: 'tnum'; max-width: 260px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.fact.l1 .v {{ color: {WARNING}; }}
.fact.l2 .v {{ color: #ff8a8a; }}
/* Ten cards fill rows of five or two evenly, so the column count follows the panel's width rather than fitting as many as it can */
.cards {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; align-items: start; }}
@container (min-width: 1400px) {{ .cards {{ grid-template-columns: repeat(5, minmax(0, 1fr)); }} }}
@container (max-width: 640px) {{ .cards {{ grid-template-columns: minmax(0, 1fr); }} }}
.card {{ border-radius: 14px; background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.07); border-left-width: 4px; }}
.card.l0 {{ border-left-color: {GOOD}; }}
.card.l1 {{ border-left-color: {WARNING}; background: rgba(250,178,25,0.06); }}
.card.l2 {{ border-left-color: {CRITICAL}; background: rgba(208,59,59,0.09); }}
.card summary {{ display: block; list-style: none; cursor: pointer; padding: 18px 20px 12px; border-radius: 14px; transition: background .15s ease; }}
.card summary::-webkit-details-marker {{ display: none; }}
.card summary:hover {{ background: rgba(255,255,255,0.03); }}
.top {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; }}
.title {{ color: #c3c2b7; font-size: 13px; text-transform: uppercase; letter-spacing: .08em; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.pill {{ font-size: 12px; padding: 2px 10px; border-radius: 999px; font-weight: 600; }}
.l0 .pill {{ background: rgba(12,163,12,0.18); color: #5fd35f; }}
.l1 .pill {{ background: rgba(250,178,25,0.18); color: {WARNING}; }}
.l2 .pill {{ background: rgba(208,59,59,0.22); color: #ff8a8a; }}
.headline {{ color: #f0efec; font-size: 24px; font-weight: 600; margin: 10px 0 4px; font-feature-settings: 'tnum'; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.detail {{ color: #a9a89f; font-size: 13px; line-height: 1.45; height: 2.9em; overflow: hidden; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }}
.trend {{ box-sizing: border-box; height: 62px; padding-top: 12px; }}
.spark {{ display: flex; align-items: stretch; gap: 2px; height: 30px; }}
.b {{ flex: 1; position: relative; display: flex; align-items: flex-end; }}
.fill {{ width: 100%; min-height: 2px; border-radius: 2px 2px 0 0; }}
.fill.val {{ background: {SERIES[0]}; opacity: .8; }}
.fill.ok {{ background: {GOOD}; opacity: .55; }}
.fill.bad {{ background: {CRITICAL}; }}
.fill.blip {{ background: {WARNING}; opacity: .7; }}
.fill.gap {{ background: repeating-linear-gradient(135deg, rgba(255,255,255,0.07) 0 2px, transparent 2px 5px); }}
.fill.now {{ opacity: .4; }}
.b:hover .fill {{ opacity: 1; filter: brightness(1.25); }}
.tip {{ display: none; position: absolute; bottom: calc(100% + 6px); left: 50%; transform: translateX(-50%); white-space: nowrap; z-index: 5; pointer-events: none;
  background: #22252b; border: 1px solid rgba(255,255,255,0.14); color: #f0efec; font-size: 11px; padding: 3px 8px; border-radius: 6px; }}
.b:hover .tip {{ display: block; }}
.axis {{ display: flex; justify-content: space-between; color: {MUTED}; font-size: 11px; margin-top: 4px; }}
.chev {{ color: {MUTED}; font-size: 12px; margin-top: 8px; }}
.chev::after {{ content: 'Show details ▾'; }}
details[open] .chev::after {{ content: 'Hide details ▴'; }}
.body {{ padding: 0 20px 16px; }}
.item {{ display: flex; align-items: center; gap: 8px; padding: 5px 0; border-top: 1px solid rgba(255,255,255,0.05); font-size: 13px; color: inherit; text-decoration: none; }}
.item[href]:hover {{ background: rgba(255,255,255,0.04); }}
.item[href] .value::after {{ content: ' →'; color: {MUTED}; }}
.dot {{ width: 7px; height: 7px; border-radius: 50%; flex: none; }}
.item.l0 .dot {{ background: {GOOD}; }}
.item.l1 .dot {{ background: {WARNING}; }}
.item.l2 .dot {{ background: {CRITICAL}; }}
.item .label {{ color: #c3c2b7; flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.item .value {{ color: #f0efec; font-feature-settings: 'tnum'; white-space: nowrap; }}
.open {{ display: inline-block; margin-top: 10px; color: {SERIES[0]}; font-size: 12px; text-decoration: none; }}
.open:hover {{ text-decoration: underline; }}
.alerts {{ margin-bottom: 18px; border-radius: 14px; border: 1px solid rgba(255,255,255,0.07); background: rgba(255,255,255,0.03); overflow: hidden; }}
.alerts-empty {{ padding: 12px 20px; color: {MUTED}; font-size: 13px; }}
.alerts-head {{ display: flex; justify-content: space-between; padding: 12px 20px 8px; color: #c3c2b7; font-size: 13px; text-transform: uppercase; letter-spacing: .08em; }}
.muted {{ color: {MUTED}; }}
.alert {{ display: flex; align-items: center; gap: 12px; padding: 10px 20px; border-top: 1px solid rgba(255,255,255,0.05); }}
.alert .dot {{ background: {MUTED}; }}
.alert.critical {{ background: rgba(208,59,59,0.09); }}
.alert.critical .dot {{ background: {CRITICAL}; }}
.alert.warning .dot {{ background: {WARNING}; }}
.alert.quiet {{ opacity: .6; }}
.alert-text {{ flex: 1; min-width: 0; }}
.alert-title {{ color: #f0efec; font-size: 14px; font-weight: 600; }}
.alert-desc {{ color: #a9a89f; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.alert-meta {{ display: flex; align-items: center; gap: 10px; flex: none; font-size: 12px; }}
.alert-meta .link {{ color: {SERIES[0]}; text-decoration: none; }}
.alert-meta .link:hover {{ text-decoration: underline; }}
.btn {{ font: inherit; font-size: 12px; color: #f0efec; background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.14); border-radius: 8px; padding: 3px 10px; cursor: pointer; }}
.btn:hover {{ background: rgba(255,255,255,0.12); }}
.btn:disabled {{ opacity: .5; cursor: default; }}
.feed {{ margin-top: 18px; border-radius: 14px; border: 1px solid rgba(255,255,255,0.07); background: rgba(255,255,255,0.03); overflow: hidden; }}
.feed-head {{ padding: 12px 20px 8px; color: #c3c2b7; font-size: 13px; text-transform: uppercase; letter-spacing: .08em; }}
.feed-empty {{ padding: 4px 20px 12px; color: {MUTED}; font-size: 13px; }}
.ev {{ display: grid; grid-template-columns: 44px 8px 64px minmax(0, 260px) minmax(0, 1fr); align-items: center; gap: 12px; padding: 7px 20px;
  border-top: 1px solid rgba(255,255,255,0.05); color: inherit; text-decoration: none; font-size: 13px; }}
.ev[href]:hover {{ background: rgba(255,255,255,0.04); }}
.day {{ padding: 10px 20px 4px; color: {MUTED}; font-size: 11px; text-transform: uppercase; letter-spacing: .06em; border-top: 1px solid rgba(255,255,255,0.05); }}
.ev .when {{ color: {MUTED}; font-feature-settings: 'tnum'; white-space: nowrap; }}
.ev .dot {{ background: {MUTED}; }}
.ev.l1 .dot {{ background: {WARNING}; }}
.ev.l2 .dot {{ background: {CRITICAL}; }}
.ev .kind {{ color: {MUTED}; font-size: 11px; text-transform: uppercase; letter-spacing: .06em; }}
.ev-title {{ color: #f0efec; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.ev-detail {{ color: #a9a89f; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
.feed-more summary {{ list-style: none; cursor: pointer; padding: 9px 20px; color: {SERIES[0]}; font-size: 12px; border-top: 1px solid rgba(255,255,255,0.05); }}
.feed-more summary::-webkit-details-marker {{ display: none; }}
.feed-more[open] summary {{ color: {MUTED}; }}
"""

b = Builder()
business_text(b, "", [named(CARDS_SQL, "cards"), named(FEED_SQL, "feed")], CONTENT, STYLES, 0, 0, 24, 48, helpers=HELPERS, after_render=AFTER_RENDER, mode="data",
              empty="No data yet")
d = dashboard("homelab-cockpit", "Overview / Is everything OK?", "One card per thing worth checking when something feels off, each linking to its detailed dashboard",
              ["overview", "clickhouse"], [var_ds()], b.panels, time_from="now-1h")
d["timepicker"] = {"hidden": True}
d["templating"]["list"][0]["hide"] = 2
write(d)
