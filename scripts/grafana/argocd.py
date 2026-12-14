"""Generates the ArgoCD dashboard (ClickHouse, ArgoCD metrics via Alloy)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

APPS = "Attributes['name'] IN (${app:singlequote})"
INFO = f"ServiceName = 'argocd-application-controller-metrics' AND {APPS}"
CTRL = "ServiceName = 'argocd-application-controller-metrics'"
REPO = "ServiceName = 'argocd-repo-server-metrics'"

def latest_info(cond):
    return (f"SELECT uniqExactIf(name, {cond}) FROM (SELECT Attributes['name'] AS name, "
            f"argMax(Attributes['health_status'], TimeUnix) AS health, argMax(Attributes['sync_status'], TimeUnix) AS sync "
            f"FROM {TABLE} WHERE MetricName = 'argocd_app_info' AND {LATEST} AND {INFO} GROUP BY name)")

def status_over_time(label):
    return (f"SELECT $__timeInterval(TimeUnix) AS t, Attributes['{label}'] AS g, uniqExact(Attributes['name']) AS value "
            f"FROM {TABLE} WHERE {where('argocd_app_info', INFO)} GROUP BY t, g ORDER BY t")

def colour_map(field, colours):
    return {"matcher": {"id": "byName", "options": field}, "properties": [
        {"id": "custom.cellOptions", "value": {"type": "color-text"}},
        {"id": "mappings", "value": [{"type": "value", "options": {k: {"color": c, "index": i} for i, (k, c) in enumerate(colours.items())}}]}]}

HEALTH = {"Healthy": "green", "Progressing": "blue", "Suspended": "purple", "Missing": "orange", "Degraded": "red", "Unknown": "orange"}
SYNC = {"Synced": "green", "OutOfSync": "orange", "Unknown": "orange"}
FAILED = "Attributes['phase'] IN ('Failed', 'Error')"

b = Builder()
y = 0
b.row("Applications", y); y += 1
b.stat("Applications", latest_info("1"), "none", 0, y)
b.stat("Healthy", latest_info("health = 'Healthy'"), "none", 4, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}]})
b.stat("Not healthy", latest_info("health != 'Healthy'"), "none", 8, y, thresholds=red_above(1),
       desc="Applications whose health is anything other than Healthy")
b.stat("Out of sync", latest_info("sync != 'Synced'"), "none", 12, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 1}]})
b.stat("Syncs", total_increase_sql("argocd_app_sync_total", INFO), "none", 16, y, desc="Sync operations in the time range")
b.stat("Failed syncs", total_increase_sql("argocd_app_sync_total", f"{INFO} AND {FAILED}"), "none", 20, y,
       thresholds=red_above(1), desc="Sync operations that ended Failed or Error in the time range")
y += 4
b.table("Applications",
        f"SELECT Attributes['name'] AS application, argMax(Attributes['health_status'], TimeUnix) AS health, "
        f"argMax(Attributes['sync_status'], TimeUnix) AS sync, argMax(Attributes['phase'], TimeUnix) AS last_operation, "
        f"argMax(Attributes['autosync_enabled'], TimeUnix) AS auto_sync, argMax(Attributes['dest_namespace'], TimeUnix) AS namespace, "
        f"argMax(Attributes['project'], TimeUnix) AS project "
        f"FROM {TABLE} WHERE MetricName = 'argocd_app_info' AND {LATEST} AND {INFO} GROUP BY application ORDER BY application",
        0, y, h=10, overrides=[colour_map("health", HEALTH), colour_map("sync", SYNC),
                               colour_map("last_operation", {"Succeeded": "green", "Running": "blue", "Failed": "red", "Error": "red", "Terminating": "orange"})])
y += 10
b.ts("Applications by health", status_over_time("health_status"), "none", 0, y, stack=True)
b.ts("Applications by sync status", status_over_time("sync_status"), "none", 12, y, stack=True)
y += 8

b.row("Syncs and reconciliation", y); y += 1
b.ts("Syncs by result", increase_sql("argocd_app_sync_total", "Attributes['phase']", INFO), "none", 0, y, bars=True,
     legend_calcs=("sum",))
b.ts("Syncs by application", increase_sql("argocd_app_sync_total", "Attributes['name']", INFO), "none", 12, y, bars=True,
     legend_calcs=("sum",))
y += 8
b.ts("Time spent syncing by application", increase_sql("argocd_app_sync_duration_seconds_total", "Attributes['name']", INFO), "s", 0, y,
     bars=True, legend_calcs=("sum",), desc="Seconds of sync operations per interval")
b.ts("Average reconcile duration", ratio_sql("argocd_app_reconcile_sum", "argocd_app_reconcile_count", "'reconcile'", CTRL), "s", 12, y,
     desc="Mean time the application controller took to reconcile an application, across all applications")
y += 8

b.row("Controller and cluster", y); y += 1
b.ts("Kubernetes API requests by verb", rate_sql("argocd_app_k8s_request_total", "Attributes['verb']", CTRL), "reqps", 0, y, stack=True)
b.ts("Kubernetes API errors by code",
     rate_sql("argocd_app_k8s_request_total", "Attributes['resource_response_code']",
              f"{CTRL} AND Attributes['resource_response_code'] NOT LIKE '2%'"), "reqps", 12, y,
     desc="Requests the controller made for applications that didn't return 2xx")
y += 8
b.ts("Cluster events by kind", rate_sql("argocd_cluster_events_total", "Attributes['kind']", CTRL), "ops", 0, y, stack=True,
     desc="Watch events from the cluster cache. A spike means many resources changed at once")
b.stat("Cluster cache age", f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE MetricName = 'argocd_cluster_cache_age_seconds' AND {LATEST} AND {CTRL}",
       "s", 12, y, w=4, h=8, desc="Time since the controller's cluster cache last fully resynced")
b.stat("Cluster connection",
       f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE MetricName = 'argocd_cluster_connection_status' AND {LATEST} AND {CTRL}",
       "none", 16, y, w=4, h=8, mappings=[{"type": "value", "options": {"1": {"text": "Connected", "color": "green"}, "0": {"text": "Disconnected", "color": "red"}}}])
b.stat("Tracked resources",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE MetricName = 'argocd_cluster_api_resource_objects' AND {LATEST} AND {CTRL} GROUP BY Attributes['server'])",
       "none", 20, y, w=4, h=8, desc="Kubernetes objects in the controller's cluster cache")
y += 8

b.row("Repo server", y); y += 1
b.ts("Git requests by type", rate_sql("argocd_git_request_total", "Attributes['request_type']", REPO), "reqps", 0, y, stack=True)
b.ts("Average git request duration",
     ratio_sql("argocd_git_request_duration_seconds_sum", "argocd_git_request_duration_seconds_count", "Attributes['request_type']", REPO),
     "s", 12, y)
y += 8
b.ts("Pending manifest requests", gauge_sql("argocd_repo_pending_request_total", "Attributes['repo']", REPO), "none", 0, y,
     desc="Requests waiting for the repo server. Sustained values mean manifest generation is the bottleneck")
b.ts("Redis requests by component",
     rate_sql("argocd_redis_request_total", "concat(Attributes['initiator'], if(Attributes['failed'] = 'true', ' (failed)', ''))",
              "Attributes['namespace'] = 'argocd'"), "reqps", 12, y, stack=True)

app_sql = (f"SELECT DISTINCT Attributes['name'] FROM {TABLE} WHERE MetricName = 'argocd_app_info' AND $__timeFilter(TimeUnix) "
           f"AND ServiceName = 'argocd-application-controller-metrics' ORDER BY 1")
write(dashboard("argocd-clickhouse", "ArgoCD / Overview", "Application health, syncs, controller and repo server, from ArgoCD metrics in ClickHouse",
                ["argocd", "clickhouse"], [var_ds(), var_query("app", app_sql, "Application")], b.panels))
