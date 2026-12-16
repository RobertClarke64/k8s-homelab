"""Generates the Grafana alert rule groups as JSON files, one per group, for the grafana chart's alerting folder."""
import json, os, sys

CH = {"type": "grafana-clickhouse-datasource", "uid": "afxo36lbtygaof"}
T = "default.otel_metrics_gauge"
GRAFANA = "https://grafana.robertclarke.co.uk"
KSM = "ServiceName = 'kube-state-metrics'"

def query(sql):
    return {"refId": "A", "datasourceUid": CH["uid"], "relativeTimeRange": {"from": 900, "to": 0},
            "model": {"refId": "A", "datasource": CH, "editorType": "sql", "format": 1, "queryType": "table", "rawSql": sql,
                      "intervalMs": 60000, "maxDataPoints": 43200}}

def threshold(op, value):
    return {"refId": "B", "datasourceUid": "__expr__", "relativeTimeRange": {"from": 0, "to": 0},
            "model": {"refId": "B", "datasource": {"type": "__expr__", "uid": "__expr__"}, "type": "threshold", "expression": "A",
                      "conditions": [{"evaluator": {"type": op, "params": [value]}}]}}

def rule(uid, title, sql, op, value, summary, description, severity, wait="5m", no_data="OK", dashboard=None):
    """Rules whose queries return rows only for problems keep no_data OK, so an empty result means all is well. A query error
    keeps the rule's last state: a ClickHouse restart would otherwise fire every rule with no wait, with no labels or values
    to say what's wrong. A pipeline that stays broken stops the heartbeat, which healthchecks.io notices."""
    r = {"uid": uid, "title": title, "condition": "B", "data": [query(sql), threshold(op, value)], "for": wait,
         "noDataState": no_data, "execErrState": "KeepLast", "labels": {"severity": severity},
         "annotations": {"summary": summary, "description": description}}
    if dashboard:
        # Grafana's own dashboard link needs a panel ID too, which changes whenever a dashboard is regenerated
        r["annotations"]["dashboard_url"] = f"{GRAFANA}/d/{dashboard}"
    return r

GROUPS = {
    "services": [
        rule("service-down", "Service down",
             "SELECT Attributes['probe'] AS probe, max(Value) AS value FROM " + T + " WHERE ServiceName LIKE 'integrations/blackbox/%' "
             "AND MetricName = 'probe_success' AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY probe",
             "lt", 1, "{{ $labels.probe }} is down", "Every probe of {{ $labels.probe }} has failed for 5 minutes: a timeout, a connection or TLS error, or a server error.",
             "critical", wait="0s", dashboard="services-uptime"),
        # A site that's up but failing: server errors the app itself returned (Envoy's response_flags is "-"; restarts and
        # timeouts, where Envoy answers, are the uptime alert's job), far above that site's own normal rate. Grafana's UI
        # makes a steady trickle of 501s, so a fixed threshold would never be quiet. Scanners make some apps answer
        # hundreds of made-up paths with 500, so errors spread over more than 50 paths don't count
        rule("site-errors", "Site returning errors",
             "WITH r AS (SELECT JSONExtractString(Body, 'authority') AS host, Timestamp, JSONExtractString(Body, 'path') AS path, "
             "JSONExtractInt(Body, 'response_code') >= 500 AND JSONExtractString(Body, 'response_flags') = '-' AS failed FROM default.otel_logs "
             "WHERE has(LogAttributeItems, 'job=kgateway-system/kgateway-proxy') AND isValidJSON(Body) AND Timestamp > now() - INTERVAL 7 DAY) "
             # Grafana makes an alert instance per row from one numeric column, with text columns as labels, so the working
             # figures stay in a subquery
             "SELECT host, toFloat64(if(errors >= 10 AND errors >= 0.2 * requests AND errors > 5 * usual AND paths <= 50, errors, 0)) AS value FROM "
             "(SELECT host, countIf(failed AND Timestamp > now() - INTERVAL 10 MINUTE) AS errors, countIf(Timestamp > now() - INTERVAL 10 MINUTE) AS requests, "
             "countIf(failed AND Timestamp <= now() - INTERVAL 10 MINUTE) / 1007 AS usual, uniqExactIf(path, failed AND Timestamp > now() - INTERVAL 10 MINUTE) AS paths "
             # Only our own sites: scanners send any Host header, and each would become an alert instance
             "FROM r WHERE host = 'robertclarke.co.uk' OR endsWith(host, '.robertclarke.co.uk') GROUP BY host HAVING requests > 0)",
             "gt", 0, "{{ $labels.host }} is returning server errors",
             "Over a fifth of its requests in the last 10 minutes failed with errors from the app itself, far more than usual for it. "
             "The Logs dashboard filtered to its namespace shows what it's logging; the gateway dashboard shows which paths fail.",
             "warning", wait="10m", dashboard="gateway-clickhouse"),
        rule("certificate-expiring", "Certificate expiring",
             # One row per certificate, named by the names it covers, from each probe's latest successful TLS check. A failed
             # check reports an expiry of 0, so those are skipped; so are probes marked certificate: ignore, whose
             # certificates aren't ours
             "SELECT c.names AS certificate, (min(e.expiry) - toUnixTimestamp(now())) / 86400 AS value FROM "
             "(SELECT Attributes['probe'] AS probe, argMax(Value, TimeUnix) AS expiry FROM " + T + " WHERE ServiceName LIKE 'integrations/blackbox/%' "
             "AND MetricName = 'probe_ssl_earliest_cert_expiry' AND Attributes['certificate'] != 'ignore' AND Value > 0 "
             "AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY probe) AS e INNER JOIN "
             "(SELECT Attributes['probe'] AS probe, argMax(Attributes['subjectalternative'], TimeUnix) AS names FROM " + T + " "
             "WHERE ServiceName LIKE 'integrations/blackbox/%' AND MetricName = 'probe_ssl_last_chain_info' AND TimeUnix > now() - INTERVAL 10 MINUTE "
             "GROUP BY probe) AS c USING (probe) GROUP BY certificate",
             "lt", 14, "The certificate for {{ $labels.certificate }} expires in {{ printf \"%.0f\" $values.A.Value }} days",
             "cert-manager renews when a third of a certificate's lifetime is left, 15 days for Let's Encrypt's 45-day certificates, "
             "so one this close to expiry means renewal is failing. `kubectl describe certificate -A` shows why.", "warning", wait="1h",
             no_data="Alerting", dashboard="services-uptime"),
    ],
    "kubernetes": [
        rule("node-not-ready", "Node not ready",
             "SELECT Attributes['node'] AS node, argMax(Value, TimeUnix) AS value FROM " + T + " WHERE " + KSM + " AND MetricName = 'kube_node_status_condition' "
             "AND Attributes['condition'] = 'Ready' AND Attributes['status'] = 'true' AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY node",
             "lt", 1, "{{ $labels.node }} is not ready", "The kubelet on {{ $labels.node }} isn't reporting Ready, so its pods may be stopping or unreachable.",
             "critical", dashboard="k8s-nodes-clickhouse"),
        rule("node-disk-filling", "Node disk filling",
             "SELECT Attributes['node'] AS node, Attributes['mountpoint'] AS mountpoint, 1 - argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') "
             "/ nullIf(argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes'), 0) AS value FROM " + T + " WHERE ServiceName = 'prometheus-node-exporter' "
             "AND Attributes['node'] != '' AND Attributes['fstype'] IN ('xfs', 'ext4', 'btrfs') AND Attributes['mountpoint'] NOT LIKE '/var/lib/kubelet/%' "
             "AND MetricName IN ('node_filesystem_avail_bytes', 'node_filesystem_size_bytes') AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY node, mountpoint",
             "gt", 0.85, "{{ $labels.mountpoint }} on {{ $labels.node }} is {{ humanizePercentage $values.A.Value }} full",
             "Free some space or grow the disk before it fills.", "warning", wait="15m", dashboard="k8s-nodes-clickhouse"),
        rule("pod-crash-looping", "Pod crash looping",
             "SELECT Attributes['namespace'] AS namespace, Attributes['pod'] AS pod, Attributes['container'] AS container, max(Value) AS value FROM " + T + " WHERE " + KSM + " "
             "AND MetricName = 'kube_pod_container_status_waiting_reason' AND Attributes['reason'] = 'CrashLoopBackOff' AND TimeUnix > now() - INTERVAL 5 MINUTE "
             "GROUP BY namespace, pod, container HAVING value > 0",
             "gt", 0, "{{ $labels.container }} in {{ $labels.namespace }}/{{ $labels.pod }} is crash looping",
             "The container keeps exiting and Kubernetes is backing off restarting it. Its logs on the Logs dashboard should say why.", "warning", wait="10m",
             dashboard="k8s-workloads-clickhouse"),
        rule("pod-not-running", "Pod not running",
             "SELECT Attributes['namespace'] AS namespace, Attributes['pod'] AS pod, Attributes['phase'] AS phase, argMax(Value, TimeUnix) AS value FROM " + T + " WHERE " + KSM + " "
             "AND MetricName = 'kube_pod_status_phase' AND Attributes['phase'] IN ('Pending', 'Failed', 'Unknown') AND TimeUnix > now() - INTERVAL 5 MINUTE "
             "GROUP BY namespace, pod, phase HAVING value > 0",
             "gt", 0, "{{ $labels.namespace }}/{{ $labels.pod }} is {{ $labels.phase }}",
             "Pending usually means it can't be scheduled, often for lack of memory requests; Failed means it exited and won't be restarted.", "warning", wait="15m",
             dashboard="k8s-workloads-clickhouse"),
        rule("argocd-app-unhealthy", "Argo CD app unhealthy",
             "SELECT Attributes['name'] AS app, argMax(Attributes['health_status'], TimeUnix) AS health, toFloat64(health NOT IN ('Healthy', 'Progressing')) AS value "
             "FROM " + T + " WHERE MetricName = 'argocd_app_info' AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY app HAVING value > 0",
             "gt", 0, "Argo CD app {{ $labels.app }} is {{ $labels.health }}", "One or more of its resources is degraded or missing.", "warning", wait="15m",
             dashboard="k8s-changes-clickhouse"),
        rule("argocd-app-out-of-sync", "Argo CD app out of sync",
             "SELECT Attributes['name'] AS app, argMax(Attributes['sync_status'], TimeUnix) AS sync, toFloat64(sync != 'Synced') AS value "
             "FROM " + T + " WHERE MetricName = 'argocd_app_info' AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY app HAVING value > 0",
             "gt", 0, "Argo CD app {{ $labels.app }} is {{ $labels.sync }}",
             "The cluster doesn't match git and automatic sync hasn't fixed it, often because a sync is failing.", "warning", wait="30m",
             dashboard="k8s-changes-clickhouse"),
        rule("certificate-not-ready", "Certificate not ready",
             "SELECT Attributes['namespace'] AS namespace, Attributes['name'] AS certificate, argMax(Value, TimeUnix) AS value FROM " + T + " "
             "WHERE MetricName = 'certmanager_certificate_ready_status' AND Attributes['condition'] = 'True' AND TimeUnix > now() - INTERVAL 5 MINUTE "
             "GROUP BY namespace, certificate",
             "lt", 1, "Certificate {{ $labels.certificate }} isn't ready",
             "cert-manager couldn't issue or renew it. `kubectl describe certificate {{ $labels.certificate }} -n {{ $labels.namespace }}` shows why.",
             "warning", wait="30m", dashboard="certificates-clickhouse"),
        rule("oom-kill", "Out of memory kill",
             "SELECT Attributes['node'] AS node, max(Value) - min(Value) AS value FROM " + T + " WHERE ServiceName = 'prometheus-node-exporter' AND Attributes['node'] != '' AND MetricName = 'node_vmstat_oom_kill' "
             "AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY node HAVING value > 0",
             "gt", 0, "The kernel on {{ $labels.node }} killed {{ printf \"%.0f\" $values.A.Value }} process(es) for lack of memory",
             "Something on the node used more memory than was available. The right-sizing dashboard shows what has no memory request or limit.",
             "warning", wait="0s", dashboard="k8s-rightsizing-clickhouse"),
        rule("node-memory-low", "Node memory low",
             "SELECT Attributes['node'] AS node, argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemAvailable_bytes') / "
             "nullIf(argMaxIf(Value, TimeUnix, MetricName = 'node_memory_MemTotal_bytes'), 0) AS value FROM " + T + " WHERE ServiceName = 'prometheus-node-exporter' AND Attributes['node'] != '' "
             "AND MetricName IN ('node_memory_MemAvailable_bytes', 'node_memory_MemTotal_bytes') AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY node",
             "lt", 0.1, "{{ $labels.node }} has only {{ humanizePercentage $values.A.Value }} of its memory available",
             "Pods may be evicted or killed soon. Look for containers using more than they request.", "warning", wait="10m",
             dashboard="k8s-nodes-clickhouse"),
        rule("secret-not-syncing", "Secret not syncing",
             "SELECT Attributes['exported_namespace'] AS namespace, Attributes['name'] AS secret, argMax(Value, TimeUnix) AS value FROM " + T + " "
             "WHERE MetricName = 'externalsecret_status_condition' AND Attributes['condition'] = 'Ready' AND Attributes['status'] = 'True' "
             "AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY namespace, secret",
             "lt", 1, "Secret {{ $labels.secret }} in {{ $labels.namespace }} isn't syncing from Infisical",
             "The app keeps its last copy, but changes in Infisical won't reach it, and a new pod may fail to start if the secret was never created. "
             "`kubectl describe externalsecret {{ $labels.secret }} -n {{ $labels.namespace }}` shows the error.", "warning", wait="15m"),
        rule("secret-not-syncing", "Secret not syncing",
             # exported_namespace is the ExternalSecret's own namespace; namespace is the controller's, from the scrape
             "SELECT Attributes['exported_namespace'] AS namespace, Attributes['name'] AS secret, argMax(Value, TimeUnix) AS value FROM " + T + " "
             "WHERE MetricName = 'externalsecret_status_condition' AND Attributes['condition'] = 'Ready' AND Attributes['status'] = 'True' "
             "AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY namespace, secret",
             "lt", 1, "ExternalSecret {{ $labels.secret }} in {{ $labels.namespace }} isn't syncing",
             "It can't fetch its values from Infisical, so the app keeps its last copy and won't pick up changes. "
             "`kubectl describe externalsecret {{ $labels.secret }} -n {{ $labels.namespace }}` shows the error.", "warning", wait="15m"),
        rule("telemetry-stopped", "Telemetry stopped",
             "SELECT toFloat64(count()) AS value FROM " + T + " WHERE TimeUnix > now() - INTERVAL 5 MINUTE",
             "lt", 1, "No metrics have reached ClickHouse for 5 minutes",
             "Alloy, the OTel collector or ClickHouse has stopped, so the other alerts can't see anything either.", "critical", no_data="Alerting",
             dashboard="observability-health-clickhouse"),
    ],
    "data": [
        # A failing drive fails every check, but when the NAS is overloaded smartctl can report a disk as not passing
        # while exiting cleanly, for all disks at once. So it takes half an hour with no passing check at all
        rule("disk-failing", "Disk failing",
             "SELECT Attributes['device'] AS device, max(Value) AS value FROM " + T + " WHERE MetricName = 'smartctl_device_smart_status' "
             "AND TimeUnix > now() - INTERVAL 30 MINUTE GROUP BY device",
             "lt", 1, "Disk {{ $labels.device }} on the Zimaboard is failing its SMART health check",
             "The drive itself is predicting failure. Make sure its data is backed up and plan to replace it.", "critical", wait="30m",
             dashboard="zimaboard-clickhouse"),
        rule("disk-hot", "Disk hot",
             "SELECT Attributes['device'] AS device, argMax(Value, TimeUnix) AS value FROM " + T + " WHERE MetricName = 'smartctl_device_temperature' "
             "AND Attributes['temperature_type'] IN ('', 'current') AND TimeUnix > now() - INTERVAL 15 MINUTE GROUP BY device",
             "gt", 50, "Disk {{ $labels.device }} on the Zimaboard is at {{ printf \"%.0f\" $values.A.Value }}°C",
             "Hard drives wear faster above about 50°C. Check the Zimaboard's airflow.", "warning", wait="30m", dashboard="zimaboard-clickhouse"),
        # The SMART counters that rise weeks before a drive fails its overall check: reallocated, pending and uncorrectable
        # sectors, command timeouts, cable (CRC) errors, and the SSD's program, erase and bad-block counts. They only ever
        # go up, but an overloaded exporter can report 0, so a rise means even the lowest reading of the last hour is above
        # the highest from a day before
        rule("disk-errors-rising", "Disk errors rising",
             "SELECT Attributes['device'] AS device, Attributes['attribute_name'] AS attribute, "
             "if(countIf(TimeUnix < now() - INTERVAL 23 HOUR) = 0 OR countIf(TimeUnix > now() - INTERVAL 1 HOUR) = 0, 0, "
             "minIf(Value, TimeUnix > now() - INTERVAL 1 HOUR) - maxIf(Value, TimeUnix < now() - INTERVAL 23 HOUR)) AS value FROM " + T + " "
             "WHERE MetricName = 'smartctl_device_attribute' AND Attributes['attribute_value_type'] = 'raw' "
             "AND Attributes['attribute_id'] IN ('5', '181', '182', '183', '187', '188', '197', '198', '199') "
             "AND (TimeUnix > now() - INTERVAL 1 HOUR OR TimeUnix BETWEEN now() - INTERVAL 25 HOUR AND now() - INTERVAL 23 HOUR) "
             "GROUP BY device, attribute",
             "gt", 0, "Disk {{ $labels.device }}'s {{ $labels.attribute }} rose by {{ printf \"%.0f\" $values.A.Value }} in the last day",
             "Rising sector or error counts usually come weeks before a drive fails outright, so check its data is backed up and plan "
             "to replace it. A rising CRC count is the cable or SATA adapter rather than the drive: reseat or replace it.", "warning",
             wait="0s", dashboard="zimaboard-clickhouse"),
        rule("ssd-worn", "SSD worn out",
             "SELECT Attributes['device'] AS device, argMax(Value, TimeUnix) AS value FROM " + T + " WHERE MetricName = 'smartctl_device_attribute' "
             "AND Attributes['attribute_name'] = 'Wear_Leveling_Count' AND Attributes['attribute_value_type'] = 'value' "
             "AND Value > 0 AND TimeUnix > now() - INTERVAL 1 HOUR GROUP BY device",
             "lt", 10, "SSD {{ $labels.device }} has {{ printf \"%.0f\" $values.A.Value }}% of its life left",
             "It holds the cache pool and k8s-fast, which has no parity. Plan to replace it before it reaches 0.", "warning",
             wait="1h", dashboard="zimaboard-clickhouse"),
        rule("postgres-down", "Postgres down",
             # Each cluster seen in the last day, so one whose pod has gone entirely, taking its exporter with it, still counts as down
             "SELECT Attributes['namespace'] AS namespace, if(max(TimeUnix) < now() - INTERVAL 5 MINUTE, 0, argMax(Value, TimeUnix)) AS value FROM " + T + " "
             "WHERE MetricName = 'cnpg_collector_up' AND TimeUnix > now() - INTERVAL 1 DAY GROUP BY namespace",
             "lt", 1, "Postgres in {{ $labels.namespace }} is down",
             "CloudNativePG's exporter can't reach the database, or has stopped reporting, so its app is probably failing too.", "critical",
             dashboard="postgres-clickhouse"),
        rule("postgres-archiving-failing", "Postgres backups failing",
             "SELECT Attributes['namespace'] AS namespace, Attributes['pod'] AS pod, toFloat64(argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_failure') >= 0 "
             "AND argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_failure') < "
             "argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_archival')) AS value FROM " + T + " "
             "WHERE MetricName IN ('cnpg_pg_stat_archiver_seconds_since_last_failure', 'cnpg_pg_stat_archiver_seconds_since_last_archival') "
             "AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY namespace, pod HAVING value > 0",
             "gt", 0, "WAL archiving is failing for {{ $labels.namespace }}",
             "Its most recent archive attempt failed after the last success, so point-in-time backups for {{ $labels.pod }} are falling behind.",
             "warning", wait="15m", dashboard="postgres-clickhouse"),
        # Base backups from the Barman Cloud plugin, which runs one a night; CNPG's own backup metrics stay at 0 with the plugin
        rule("postgres-backup-stale", "Postgres backup stale",
             "SELECT ns AS namespace, multiIf(failed > last, 'its last backup failed', toUnixTimestamp(now()) - last > 129600, 'it has had no backup in 36 hours', "
             "'backed up') AS problem, "
             "toFloat64(failed > last OR toUnixTimestamp(now()) - last > 129600) AS value FROM (SELECT Attributes['namespace'] AS ns, "
             "argMaxIf(Value, TimeUnix, MetricName = 'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp') AS last, "
             "argMaxIf(Value, TimeUnix, MetricName = 'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp') AS failed FROM " + T + " "
             "WHERE MetricName LIKE 'barman_cloud_cloudnative_pg_io_%' AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY ns)",
             "gt", 0, "Postgres in {{ $labels.namespace }}: {{ $labels.problem }}",
             "Base backups run every night at 03:00, so restores would need more WAL than usual or fail. `kubectl get backups -n {{ $labels.namespace }}` "
             "shows the latest, and `kubectl describe backup` why one failed.", "warning", wait="30m", no_data="Alerting", dashboard="postgres-clickhouse"),
        # The weekly restore test logs one JSON line per run. A run that fails, or none passing for over a week, means the
        # backups may not be restorable
        rule("postgres-restore-test", "Postgres restore test failing",
             "SELECT multiIf(argMax(r, t) = 'fail', 'the latest test failed', maxIf(t, r = 'ok') < now() - INTERVAL 8 DAY, 'no test has passed in 8 days', "
             "'passing') AS problem, argMax(cluster, t) AS cluster, "
             "toFloat64(argMax(r, t) = 'fail' OR maxIf(t, r = 'ok') < now() - INTERVAL 8 DAY) AS value FROM (SELECT Timestamp AS t, "
             "JSONExtractString(Body, 'restore_test') AS r, JSONExtractString(Body, 'cluster') AS cluster FROM default.otel_logs "
             "WHERE has(LogAttributeItems, 'namespace=restore-test') AND has(LogAttributeItems, 'container=restore-test') AND JSONHas(Body, 'restore_test') "
             "AND Timestamp > now() - INTERVAL 10 DAY)",
             "gt", 0, "Postgres restore test: {{ $labels.problem }}",
             "Each Sunday one cluster is restored from its B2 backups; the last was {{ $labels.cluster }}. `kubectl -n restore-test get jobs` lists the runs, "
             "and their logs say what failed.", "warning", wait="0s", dashboard="postgres-clickhouse"),
    ],
    "media": [
        rule("prowlarr-indexer-unavailable", "Prowlarr indexer unavailable",
             "SELECT Attributes['indexer'] AS indexer, argMax(Value, TimeUnix) AS value FROM " + T + " WHERE ServiceName = 'exportarr' "
             "AND MetricName = 'prowlarr_indexer_unavailable' AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY indexer HAVING value > 0",
             "gt", 0, "Prowlarr indexer {{ $labels.indexer }} is unavailable",
             "Prowlarr has disabled it after repeated failures, so searches skip it until it recovers. Its Indexers page shows the error.",
             "warning", wait="30m", dashboard="arr-stack-clickhouse"),
        rule("arr-indexer-failing", "Indexer failing in an app",
             "SELECT splitByChar('_', MetricName)[1] AS app, Attributes['message'] AS problem, argMax(Value, TimeUnix) AS value FROM " + T + " "
             "WHERE ServiceName = 'exportarr' AND MetricName IN ('sonarr_system_health_issues', 'radarr_system_health_issues', 'lidarr_system_health_issues') "
             "AND startsWith(Attributes['source'], 'Indexer') AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY app, problem HAVING value > 0",
             "gt", 0, "{{ $labels.app }}: {{ $labels.problem }}",
             "The indexers come from Prowlarr, which may still list them as working, for example when they need an indexer proxy to get past Cloudflare.",
             "warning", wait="30m", dashboard="arr-stack-clickhouse"),
        rule("indexer-proxy-down", "Indexer proxy down",
             "SELECT Attributes['message'] AS problem, argMax(Value, TimeUnix) AS value FROM " + T + " WHERE ServiceName = 'exportarr' "
             "AND MetricName = 'prowlarr_system_health_issues' AND Attributes['source'] = 'IndexerProxyStatusCheck' AND TimeUnix > now() - INTERVAL 10 MINUTE "
             "GROUP BY problem HAVING value > 0",
             "gt", 0, "Prowlarr: {{ $labels.problem }}",
             "Indexers behind Cloudflare need the proxy (usually FlareSolverr), so they fail until it's back.", "warning", wait="15m",
             dashboard="arr-stack-clickhouse"),
        rule("arr-health-problem", "Media app health problem",
             "SELECT splitByChar('_', MetricName)[1] AS app, Attributes['source'] AS check, Attributes['message'] AS problem, argMax(Value, TimeUnix) AS value FROM " + T + " "
             "WHERE ServiceName = 'exportarr' AND match(MetricName, '_system_health_issues$') AND NOT startsWith(Attributes['source'], 'Indexer') "
             "AND Attributes['source'] != 'UpdateCheck' AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY app, check, problem HAVING value > 0",
             "gt", 0, "{{ $labels.app }}: {{ $labels.problem }}",
             "From the app's System > Status page ({{ $labels.check }}). Download client, root folder and import problems show up here.",
             "warning", wait="30m", dashboard="arr-stack-clickhouse"),
        rule("arr-app-down", "Media app down",
             # Each app seen in the last day, so one that has stopped reporting counts as down
             "SELECT splitByChar('_', MetricName)[1] AS app, if(max(TimeUnix) < now() - INTERVAL 10 MINUTE, 0, argMax(Value, TimeUnix)) AS value FROM " + T + " "
             "WHERE ServiceName = 'exportarr' AND match(MetricName, '^(sonarr|radarr|lidarr|prowlarr)_system_status$') AND TimeUnix > now() - INTERVAL 1 DAY GROUP BY app",
             "lt", 1, "{{ $labels.app }} isn't responding", "exportarr can't get its status, so the app is down or unreachable on the Zimaboard.",
             "critical", wait="10m", dashboard="arr-stack-clickhouse"),
        rule("qbittorrent-down", "qBittorrent down",
             "SELECT if(max(TimeUnix) < now() - INTERVAL 10 MINUTE, 0, argMax(Value, TimeUnix)) AS value FROM " + T + " WHERE ServiceName = 'qbittorrent_exporter' "
             "AND MetricName = 'qbittorrent_up' AND TimeUnix > now() - INTERVAL 1 DAY",
             "lt", 1, "qBittorrent isn't responding", "Downloads have stopped. Check the qBittorrent container on the Zimaboard.", "critical", wait="10m",
             no_data="Alerting", dashboard="qbittorrent-clickhouse"),
        rule("qbittorrent-disconnected", "qBittorrent disconnected",
             "SELECT argMax(Value, TimeUnix) AS value FROM " + T + " WHERE ServiceName = 'qbittorrent_exporter' AND MetricName = 'qbittorrent_connected' "
             "AND TimeUnix > now() - INTERVAL 10 MINUTE",
             "lt", 1, "qBittorrent has no connection", "It's running but reports no network connection, often because its VPN dropped.", "warning",
             wait="15m", dashboard="qbittorrent-clickhouse"),
        rule("qbittorrent-firewalled", "qBittorrent firewalled",
             "SELECT argMax(Value, TimeUnix) AS value FROM " + T + " WHERE ServiceName = 'qbittorrent_exporter' AND MetricName = 'qbittorrent_firewalled' "
             "AND TimeUnix > now() - INTERVAL 10 MINUTE",
             "gt", 0, "qBittorrent is firewalled", "Peers can't connect in, so downloads and seeding will be slow. Check the listening port is forwarded.",
             "warning", wait="1h", dashboard="qbittorrent-clickhouse"),
        rule("media-space-low", "Media disk space low",
             "SELECT min(v) / 1099511627776 AS value FROM (SELECT argMax(Value, TimeUnix) AS v FROM " + T + " WHERE ServiceName = 'exportarr' "
             "AND match(MetricName, '_rootfolder_freespace_bytes$') AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY MetricName, Attributes['path'])",
             "lt", 1, "Only {{ printf \"%.2f\" $values.A.Value }} TiB free for media",
             "Sonarr, Radarr and Lidarr will stop importing when the array fills.", "warning", wait="1h", no_data="Alerting",
             dashboard="arr-stack-clickhouse"),
    ],
    "home-and-network": [
        rule("router-memory-high", "Router memory high",
             "SELECT argMax(Value, TimeUnix) AS value FROM " + T + " WHERE ServiceName = 'unpoller' AND MetricName = 'unpoller_device_memory_utilization_ratio' "
             "AND Attributes['name'] = 'Dream Router' AND TimeUnix > now() - INTERVAL 10 MINUTE",
             "gt", 0.9, "The Dream Router's memory is {{ humanizePercentage $values.A.Value }} used",
             "Sustained high memory on the router has crashed it before. Check the memory chart for a steady climb.", "warning", wait="30m",
             no_data="Alerting", dashboard="unifi-clickhouse"),
        rule("battery-critical", "Battery critical",
             "SELECT replaceRegexpOne(any(Attributes['friendly_name']), ' Battery$', '') AS device, argMax(Value, TimeUnix) AS value FROM " + T + " "
             "WHERE ServiceName = 'homeassistant' AND MetricName = 'hass_sensor_battery_percent' AND endsWith(Attributes['entity'], '_battery') "
             "AND Value > 0 AND TimeUnix > now() - INTERVAL 30 MINUTE GROUP BY Attributes['entity'] HAVING value < 10",
             "lt", 10, "{{ $labels.device }}'s battery is at {{ printf \"%.0f\" $values.A.Value }}%",
             "Replace it before the device stops reporting.", "warning", wait="1h", dashboard="ha-health-clickhouse"),
        rule("internet-unreliable", "Internet unreliable",
             "SELECT concat(Attributes['monitor_type'], ' ', Attributes['target']) AS monitor, avg(Value) AS value FROM " + T + " WHERE ServiceName = 'unpoller' "
             "AND MetricName = 'unpoller_device_wan_monitor_availability_percent' AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY monitor",
             "lt", 99, "Only {{ printf \"%.1f\" $values.A.Value }}% of {{ $labels.monitor }} checks are succeeding",
             "The Dream Router's WAN monitor is losing pings or DNS lookups, so the connection is dropping out.", "warning", wait="10m",
             dashboard="unifi-clickhouse"),
        rule("internet-slow", "Internet latency high",
             "SELECT avg(Value) * 1000 AS value FROM " + T + " WHERE ServiceName = 'unpoller' AND MetricName = 'unpoller_device_wan_latency_seconds' "
             "AND Attributes['name'] = 'Dream Router' AND TimeUnix > now() - INTERVAL 10 MINUTE",
             "gt", 100, "Internet latency is {{ printf \"%.0f\" $values.A.Value }} ms",
             "It's normally a few milliseconds, so something is saturating the line or the ISP is struggling.", "warning", wait="10m",
             no_data="Alerting", dashboard="unifi-clickhouse"),
        rule("ha-backup-stale", "Home Assistant backup stale",
             "SELECT (toUnixTimestamp(now()) - argMax(Value, TimeUnix)) / 86400 AS value FROM " + T + " WHERE ServiceName = 'homeassistant' "
             "AND MetricName = 'hass_sensor_timestamp_seconds' AND Attributes['entity'] = 'sensor.backup_last_successful_automatic_backup' AND TimeUnix > now() - INTERVAL 10 MINUTE",
             "gt", 2, "Home Assistant's last successful backup was {{ printf \"%.0f\" $values.A.Value }} days ago",
             "Automatic backups run daily, so recent attempts are failing. Home Assistant's backup settings show the error.", "warning", wait="1h",
             no_data="Alerting", dashboard="ha-health-clickhouse"),
    ],
}

def heartbeat():
    """A dead man's switch: fires for as long as metrics keep reaching ClickHouse, and its notifications ping healthchecks.io,
    which raises the alarm when they stop. So a stalled Alloy, ClickHouse, Grafana or alerting pipeline gets noticed. A query
    error or no data stops it rather than firing it, since silence is the signal."""
    r = rule("heartbeat", "Heartbeat", "SELECT count() AS value FROM " + T + " WHERE TimeUnix > now() - INTERVAL 5 MINUTE",
             "gt", 0, "Metrics are arriving and alerting is working",
             "Always firing while all is well; its notifications go to healthchecks.io rather than Fluxer.", "none", wait="0s",
             dashboard="observability-health-clickhouse")
    r["execErrState"] = "OK"
    r["labels"] = {"heartbeat": "true"}
    return r

GROUPS["heartbeat"] = [heartbeat()]

if __name__ == "__main__":
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    for name, rules in GROUPS.items():
        with open(os.path.join(out, f"{name}.json"), "w") as f:
            json.dump(rules, f, indent=2, ensure_ascii=False)
            f.write("\n")
