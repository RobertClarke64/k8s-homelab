"""Generates the homelab cockpit: one card per question worth asking when something feels off, each linking to its detailed dashboard."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

T = TABLE
NOW = "TimeUnix > now() - INTERVAL 5 MINUTE"
BB = "ServiceName LIKE 'integrations/blackbox/%' AND Attributes['probe'] != ''"
KSM = "ServiceName = 'kube-state-metrics'"
NE = "ServiceName = 'prometheus-node-exporter' AND Attributes['node'] != ''"
HA = "ServiceName = 'homeassistant'"
UP = "ServiceName = 'unpoller'"

def card(key, title, level, headline, detail, link, source):
    """One card: level 0 is fine, 1 needs a look, 2 is a problem."""
    return (f"SELECT '{key}' AS key, '{title}' AS title, toUInt8({level}) AS level, toString({headline}) AS headline, toString({detail}) AS detail, "
            f"'/d/{link}' AS link FROM ({source})")

PROBES_NOW = f"SELECT Attributes['probe'] AS probe, argMaxIf(Value, TimeUnix, MetricName = 'probe_success') AS up, argMaxIf(Value, TimeUnix, MetricName = 'probe_duration_seconds') AS s FROM {T} WHERE {BB} AND MetricName IN ('probe_success', 'probe_duration_seconds') AND {NOW} GROUP BY probe"
CARDS = [
    card("services", "Services", "if(down > 0, 2, 0)", "if(down > 0, concat(toString(down), ' down'), concat('All ', toString(total), ' up'))",
         "if(down > 0, arrayStringConcat(names, ', '), 'Every public address answered its last check')", "services-status",
         f"SELECT countIf(up = 0) AS down, count() AS total, groupArrayIf(probe, up = 0) AS names FROM ({PROBES_NOW}) WHERE probe != 'vpn'"),
    card("vpn", "VPN tunnel", "if(up = 1, 0, 2)", "if(up = 1, 'Up', 'Down')",
         "if(up = 1, concat('Answered through the tunnel in ', toString(round(s * 1000)), ' ms'), 'Traffic through binhex-qbittorrentvpn is hanging; its WireGuard config may have expired')",
         "services-uptime", f"SELECT any(up) AS up, any(s) AS s FROM ({PROBES_NOW}) WHERE probe = 'vpn'"),
    card("kubernetes", "Kubernetes", "multiIf(not_ready > 0, 2, stuck > 0 OR apps_bad > 0, 1, 0)",
         "multiIf(not_ready > 0, concat(toString(not_ready), ' node(s) not ready'), stuck > 0, concat(toString(stuck), ' pod(s) not running'), apps_bad > 0, concat(toString(apps_bad), ' app(s) need syncing'), 'Healthy')",
         "concat(toString(nodes), ' nodes · ', toString(running), ' pods running · ', toString(apps), ' Argo CD apps')", "k8s-workloads-clickhouse",
         f"SELECT (SELECT countIf(v = 0) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_node_status_condition' AND Attributes['condition'] = 'Ready' AND Attributes['status'] = 'true' AND {NOW} GROUP BY Attributes['node'])) AS not_ready, "
         f"(SELECT uniqExact(Attributes['node']) FROM {T} WHERE {KSM} AND MetricName = 'kube_node_info' AND {NOW}) AS nodes, "
         f"(SELECT countIf(v = 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_pod_status_phase' AND Attributes['phase'] IN ('Pending', 'Failed', 'Unknown') AND {NOW} GROUP BY Attributes['namespace'], Attributes['pod'], Attributes['phase'])) AS stuck, "
         f"(SELECT countIf(v = 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {KSM} AND MetricName = 'kube_pod_status_phase' AND Attributes['phase'] = 'Running' AND {NOW} GROUP BY Attributes['namespace'], Attributes['pod'])) AS running, "
         f"(SELECT countIf(h != 'Healthy' OR s != 'Synced') FROM (SELECT argMax(Attributes['health_status'], TimeUnix) AS h, argMax(Attributes['sync_status'], TimeUnix) AS s FROM {T} WHERE MetricName = 'argocd_app_info' AND {NOW} GROUP BY Attributes['name'])) AS apps_bad, "
         f"(SELECT uniqExact(Attributes['name']) FROM {T} WHERE MetricName = 'argocd_app_info' AND {NOW}) AS apps"),
    card("ha-backup", "Home Assistant backups", "if(ha_days > 2, 1, 0)",
         "if(ha_days < 1, concat(toString(round(ha_days * 24)), ' h ago'), concat(toString(round(ha_days)), ' days ago'))",
         "if(ha_days > 2, 'Automatic backups are failing; Settings → System → Logs says why', 'Last automatic backup copied to the NAS')",
         "ha-health-clickhouse",
         f"SELECT (toUnixTimestamp(now()) - argMax(Value, TimeUnix)) / 86400 AS ha_days FROM {T} WHERE {HA} AND MetricName = 'hass_sensor_timestamp_seconds' "
         f"AND Attributes['entity'] = 'sensor.backup_last_successful_automatic_backup' AND {NOW}"),
    card("pg-backup", "Postgres backups", "if(failing > 0, 1, 0)",
         "if(failing > 0, concat(toString(failing), ' failing'), 'Archiving')",
         "if(failing > 0, concat('WAL archiving is failing for ', arrayStringConcat(names, ', ')), concat('WAL archiving is working for all ', toString(total), ' clusters'))",
         "postgres-clickhouse",
         f"SELECT countIf(f >= 0 AND f < a) AS failing, groupArrayIf(ns, f >= 0 AND f < a) AS names, count() AS total FROM (SELECT Attributes['namespace'] AS ns, "
         f"argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_failure') AS f, "
         f"argMaxIf(Value, TimeUnix, MetricName = 'cnpg_pg_stat_archiver_seconds_since_last_archival') AS a FROM {T} "
         f"WHERE MetricName IN ('cnpg_pg_stat_archiver_seconds_since_last_failure', 'cnpg_pg_stat_archiver_seconds_since_last_archival') AND {NOW} GROUP BY ns)"),
    card("storage", "Storage", "multiIf(smart_bad > 0, 2, fullest > 0.85 OR hottest > 50, 1, 0)",
         "multiIf(smart_bad > 0, concat(toString(smart_bad), ' disk(s) failing'), fullest > 0.85, concat('A disk is ', toString(round(fullest * 100)), '% full'), hottest > 50, concat('A disk is at ', toString(round(hottest)), '°C'), 'Healthy')",
         "concat('Fullest node disk ', toString(round(fullest * 100)), '% · NAS ', formatReadableSize(nas_free), ' free · ', toString(smart_total), ' disks pass SMART')",
         "zimaboard-clickhouse",
         f"SELECT (SELECT max(1 - a / nullIf(sz, 0)) FROM (SELECT argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_avail_bytes') AS a, argMaxIf(Value, TimeUnix, MetricName = 'node_filesystem_size_bytes') AS sz FROM {T} WHERE {NE} AND Attributes['fstype'] IN ('xfs', 'ext4', 'btrfs') AND Attributes['mountpoint'] NOT LIKE '/var/lib/kubelet/%' AND MetricName IN ('node_filesystem_avail_bytes', 'node_filesystem_size_bytes') AND {NOW} GROUP BY Attributes['node'], Attributes['mountpoint'])) AS fullest, "
         f"(SELECT min(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE ServiceName = 'exportarr' AND match(MetricName, '_rootfolder_freespace_bytes$') AND {NOW} GROUP BY MetricName, Attributes['path'])) AS nas_free, "
         f"(SELECT countIf(v < 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE MetricName = 'smartctl_device_smart_status' AND {NOW} GROUP BY Attributes['device'])) AS smart_bad, "
         f"(SELECT count() FROM (SELECT 1 FROM {T} WHERE MetricName = 'smartctl_device_smart_status' AND {NOW} GROUP BY Attributes['device'])) AS smart_total, "
         f"(SELECT max(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE MetricName = 'smartctl_device_temperature' AND Attributes['temperature_type'] IN ('', 'current') AND {NOW} GROUP BY Attributes['device'])) AS hottest"),
    card("internet", "Internet", "if(avail < 99 OR latency_ms > 100, 1, 0)",
         "concat(toString(round(down_mbps)), ' / ', toString(round(up_mbps)), ' Mbps')",
         "concat('Latency ', toString(round(latency_ms)), ' ms · ', toString(round(avail, 1)), '% of checks OK')", "unifi-clickhouse",
         f"SELECT (SELECT min(v) FROM (SELECT avg(Value) AS v FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_wan_monitor_availability_percent' AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY Attributes['target'])) AS avail, "
         f"(SELECT avg(Value) * 1000 FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_wan_latency_seconds' AND TimeUnix > now() - INTERVAL 10 MINUTE) AS latency_ms, "
         f"(SELECT argMax(Value, TimeUnix) FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_speedtest_download' AND TimeUnix > now() - INTERVAL 1 DAY) AS down_mbps, "
         f"(SELECT argMax(Value, TimeUnix) FROM {T} WHERE {UP} AND MetricName = 'unpoller_device_speedtest_upload' AND TimeUnix > now() - INTERVAL 1 DAY) AS up_mbps"),
    card("certificates", "Certificates", "multiIf(days < 7, 2, days < 14, 1, 0)", "concat(toString(floor(days)), ' days left')",
         "if(days < 14, 'cert-manager should have renewed by now', 'cert-manager renews them at 15 days')", "certificates-clickhouse",
         f"SELECT (min(v) - toUnixTimestamp(now())) / 86400 AS days FROM (SELECT argMax(Value, TimeUnix) AS v FROM {T} WHERE {BB} AND MetricName = 'probe_ssl_earliest_cert_expiry' "
         f"AND Attributes['certificate'] != 'ignore' AND Value > 0 AND TimeUnix > now() - INTERVAL 10 MINUTE GROUP BY Attributes['probe'])"),
    card("router", "Dream Router", "if(mem > 0.9, 1, 0)", "concat('Memory ', toString(round(mem * 100)), '%')",
         "concat('CPU ', toString(round(cpu * 100)), '% · ', toString(clients), ' clients')", "unifi-clickhouse",
         f"SELECT argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_memory_utilization_ratio') AS mem, argMaxIf(Value, TimeUnix, MetricName = 'unpoller_device_cpu_utilization_ratio') AS cpu, "
         f"(SELECT uniqExact(Attributes['mac']) FROM {T} WHERE {UP} AND MetricName = 'unpoller_client_uptime_seconds' AND {NOW}) AS clients "
         f"FROM {T} WHERE {UP} AND Attributes['name'] = 'Dream Router' AND MetricName IN ('unpoller_device_memory_utilization_ratio', 'unpoller_device_cpu_utilization_ratio') AND {NOW}"),
    card("telemetry", "Telemetry", "if(per_min = 0, 2, 0)", "if(per_min = 0, 'Nothing arriving', concat(toString(round(per_min / 1000)), 'k samples/min'))",
         "concat(toString(round(logs_per_min)), ' log lines/min into ClickHouse')", "observability-health-clickhouse",
         f"SELECT (SELECT count() / 5 FROM {T} WHERE {NOW}) AS per_min, (SELECT count() / 5 FROM default.otel_logs WHERE Timestamp > now() - INTERVAL 5 MINUTE) AS logs_per_min"),
]
CARDS_SQL = " UNION ALL ".join(CARDS)

HELPERS = r"""
const hb = context.handlebars;
hb.registerHelper('word', (l) => ['OK', 'Check', 'Problem'][l] || '?');
// An object rather than a number, because Handlebars' with skips its block for 0
hb.registerHelper('worst', (rows) => ({ level: Math.max(0, ...(rows || []).map((r) => r.level)) }));
hb.registerHelper('count', (rows, l) => (rows || []).filter((r) => r.level === l).length);
hb.registerHelper('ordered', (rows) => {
  const order = ['services', 'vpn', 'kubernetes', 'ha-backup', 'pg-backup', 'storage', 'internet', 'certificates', 'router', 'telemetry'];
  return [...(rows || [])].sort((a, b) => b.level - a.level || order.indexOf(a.key) - order.indexOf(b.key));
});
"""

CONTENT = """<div class="cockpit">
{{#with (worst data)}}<div class="hero l{{level}}"><div class="ring"></div><div><div class="q">Is everything OK?</div>
<div class="a">{{#if (eq level 0)}}Yes, all good{{else}}{{#if (eq level 1)}}Mostly, a few things to look at{{else}}No, something needs attention{{/if}}{{/if}}</div></div></div>{{/with}}
<div class="cards">
{{#each (ordered data)}}<a class="card l{{level}}" href="{{link}}"><div class="top"><span class="title">{{title}}</span><span class="pill">{{word level}}</span></div>
<div class="headline">{{headline}}</div><div class="detail">{{detail}}</div><div class="more">Open dashboard →</div></a>
{{/each}}
</div>
</div>"""

STYLES = f"""
.cockpit {{ max-width: 1200px; margin: 0 auto; padding: 8px 4px 20px; }}
.hero {{ display: flex; align-items: center; gap: 22px; padding: 26px 28px; border-radius: 16px; margin-bottom: 18px; border: 1px solid rgba(255,255,255,0.08); }}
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
.cards {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 14px; }}
.card {{ display: block; text-decoration: none; color: inherit; padding: 18px 20px 16px; border-radius: 14px; background: rgba(255,255,255,0.03);
  border: 1px solid rgba(255,255,255,0.07); border-left-width: 4px; transition: transform .15s ease, background .15s ease, border-color .15s ease; }}
.card:hover {{ transform: translateY(-2px); background: rgba(255,255,255,0.055); }}
.card.l0 {{ border-left-color: {GOOD}; }}
.card.l1 {{ border-left-color: {WARNING}; background: rgba(250,178,25,0.06); }}
.card.l2 {{ border-left-color: {CRITICAL}; background: rgba(208,59,59,0.09); }}
.top {{ display: flex; justify-content: space-between; align-items: center; }}
.title {{ color: #c3c2b7; font-size: 13px; text-transform: uppercase; letter-spacing: .08em; }}
.pill {{ font-size: 12px; padding: 2px 10px; border-radius: 999px; font-weight: 600; }}
.l0 .pill {{ background: rgba(12,163,12,0.18); color: #5fd35f; }}
.l1 .pill {{ background: rgba(250,178,25,0.18); color: {WARNING}; }}
.l2 .pill {{ background: rgba(208,59,59,0.22); color: #ff8a8a; }}
.headline {{ color: #f0efec; font-size: 24px; font-weight: 600; margin: 10px 0 4px; font-feature-settings: 'tnum'; }}
.detail {{ color: #a9a89f; font-size: 13px; line-height: 1.45; min-height: 38px; }}
.more {{ color: {MUTED}; font-size: 12px; margin-top: 10px; opacity: 0; transition: opacity .15s ease; }}
.card:hover .more {{ opacity: 1; }}
"""

b = Builder()
business_text(b, "", [named(CARDS_SQL, "cards")], CONTENT, STYLES, 0, 0, 24, 30, helpers=HELPERS, mode="allRows", empty="No data yet")
d = dashboard("homelab-cockpit", "Overview / Is everything OK?", "One card per thing worth checking when something feels off, each linking to its detailed dashboard",
              ["overview", "clickhouse"], [var_ds()], b.panels, time_from="now-1h")
d["timepicker"] = {"hidden": True}
write(d)
