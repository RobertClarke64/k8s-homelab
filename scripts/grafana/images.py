"""Generates the Kubernetes image freshness dashboard: every running container's image and tag, how long it has run and when it was last rolled out."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

KSM = "ServiceName = 'kube-state-metrics'"
DAY = 86400
# The workload each pod belongs to, as on the right-sizing dashboard
OWNERS = (f"SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, any(multiIf("
          f"Attributes['owner_kind'] = 'ReplicaSet', replaceRegexpOne(Attributes['owner_name'], '-[a-z0-9]+$', ''), "
          f"Attributes['owner_kind'] = 'Job', replaceRegexpOne(Attributes['owner_name'], '-[0-9]{{8,}}$', ''), "
          f"Attributes['owner_kind'] = 'Node', replaceOne(Attributes['pod'], concat('-', Attributes['owner_name']), ''), "
          f"Attributes['owner_name'] IN ('', '<none>'), Attributes['pod'], Attributes['owner_name'])) AS workload "
          f"FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_pod_owner' AND {LATEST} GROUP BY ns, pod")
SPEC = "c.spec"
# The image as written in the pod spec, split into registry, repository and tag
REGISTRY = f"if(position(splitByChar('/', {SPEC})[1], '.') > 0 OR position(splitByChar('/', {SPEC})[1], ':') > 0, splitByChar('/', {SPEC})[1], 'docker.io')"
NAME_PART = f"splitByChar('@', {SPEC})[1]"
LAST = f"arrayElement(splitByChar('/', {NAME_PART}), -1)"
TAG = f"if(position({LAST}, ':') > 0, arrayElement(splitByChar(':', {LAST}), -1), '')"
REPO = f"replaceRegexpOne({NAME_PART}, ':[^:/]+$', '')"
CONTAINERS = (f"SELECT c.ns AS ns, o.workload AS workload, c.container AS container, c.spec AS spec, {REGISTRY} AS registry, {REPO} AS repo, "
              f"{TAG} AS tag, position({SPEC}, '@sha256:') > 0 AS pinned, s.started AS started FROM "
              f"(SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['container'] AS container, any(Attributes['image_spec']) AS spec "
              f"FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_pod_container_info' AND {LATEST} GROUP BY ns, pod, container) AS c "
              f"LEFT JOIN ({OWNERS}) AS o USING (ns, pod) LEFT JOIN "
              f"(SELECT Attributes['namespace'] AS ns, Attributes['pod'] AS pod, Attributes['container'] AS container, max(Value) AS started "
              f"FROM {TABLE} WHERE {KSM} AND MetricName = 'kube_pod_container_state_started' AND {LATEST} GROUP BY ns, pod, container) AS s "
              f"ON s.ns = c.ns AND s.pod = c.pod AND s.container = c.container")
# One row per workload and container, using its longest-running replica
LATEST_RS = (f"SELECT Attributes['namespace'] AS ns, any(o.owner) AS workload, max(Value) AS rolled FROM {TABLE} AS m LEFT JOIN "
             f"(SELECT Attributes['namespace'] AS ns2, Attributes['replicaset'] AS rs, any(Attributes['owner_name']) AS owner FROM {TABLE} WHERE {KSM} "
             f"AND MetricName = 'kube_replicaset_owner' AND {LATEST} GROUP BY ns2, rs) AS o ON o.ns2 = m.Attributes['namespace'] AND o.rs = m.Attributes['replicaset'] "
             f"WHERE {KSM} AND MetricName = 'kube_replicaset_created' AND {LATEST} GROUP BY ns, o.owner")
WORKLOADS = (f"SELECT ns, workload, container, any(spec) AS spec, any(registry) AS registry, any(repo) AS repo, any(tag) AS tag, any(pinned) AS pinned, "
             f"min(started) AS started FROM ({CONTAINERS}) GROUP BY ns, workload, container")
# Tags that point at whatever was pushed last, so the image can change on any restart
MOVING = ("latest", "main", "master", "develop", "dev", "nightly", "edge", "stable")
LOOSE = f"(tag = '' OR tag IN ({', '.join(repr(t) for t in MOVING)})) AND NOT pinned"
AGE = "toUnixTimestamp($__toTime) - started"
AGE_STEPS = steps((None, SERIES[0]), (90 * DAY, WARNING), (365 * DAY, SERIOUS))

b = Builder()
y = 0
hero(b, "Images", f"SELECT uniqExact(spec) FROM ({WORKLOADS})", "none", 0, y, colour=SERIES[0], desc="Distinct images running")
hero(b, "Containers", f"SELECT count() FROM ({CONTAINERS})", "none", 4, y, colour=SERIES[2], desc="Running containers, counting each replica")
hero(b, "Moving or no tag", f"SELECT countIf({LOOSE}) FROM ({WORKLOADS})", "none", 8, y, background=True, thresholds=steps((None, GOOD), (1, WARNING)),
     desc="Images with no tag, or a tag like latest or main that moves. They can change on any restart, and Renovate can't track them")
hero(b, "Pinned by digest", f"SELECT countIf(pinned) FROM ({WORKLOADS})", "none", 12, y, colour=SERIES[6], desc="Images referenced by an exact sha256 digest")
SINCE = "toUnixTimestamp($__toTime) - rolled"
hero(b, "Not updated in 90 days", f"SELECT countIf({SINCE} > {90 * DAY}) FROM ({LATEST_RS})", "none", 16, y, background=True,
     thresholds=steps((None, GOOD), (1, WARNING)), desc="Deployments whose newest ReplicaSet is over 90 days old, so their image hasn't changed in that time")
hero(b, "Oldest rollout", f"SELECT max({SINCE}) FROM ({LATEST_RS})", "s", 20, y, colour=SERIES[4], desc="Time since the least recently updated Deployment changed")
y += 4

b.panels.append({
    "id": b.nid(), "type": "bargauge", "title": "Images by registry", "datasource": DS, "gridPos": {"x": 0, "y": y, "w": 8, "h": 10},
    "targets": [target(f"SELECT registry, uniqExact(spec) AS images FROM ({WORKLOADS}) GROUP BY registry ORDER BY images DESC", 1)],
    "fieldConfig": {"defaults": {"color": fixed(SERIES[0]), "min": 0, "displayName": "${__data.fields.registry}"}, "overrides": []},
    "options": {"orientation": "horizontal", "displayMode": "lcd", "valueMode": "color", "showUnfilled": True, "minVizHeight": 14,
                "reduceOptions": {"values": True, "calcs": [], "fields": ""}, "namePlacement": "left", "sizing": "auto"}})
b.panels.append({
    "id": b.nid(), "type": "barchart", "title": "Time since each Deployment was last updated", "datasource": DS, "gridPos": {"x": 8, "y": y, "w": 16, "h": 10},
    "targets": [target(f"SELECT multiIf(a < {7 * DAY}, 'this week', a < {30 * DAY}, '1–4 weeks', a < {90 * DAY}, '1–3 months', a < {365 * DAY}, '3–12 months', 'over a year') AS age, "
                       f"count() AS deployments, any(o) AS ord FROM (SELECT {SINCE} AS a, multiIf(a < {7 * DAY}, 1, a < {30 * DAY}, 2, a < {90 * DAY}, 3, a < {365 * DAY}, 4, 5) AS o "
                       f"FROM ({LATEST_RS})) GROUP BY age ORDER BY ord", 1)],
    "fieldConfig": {"defaults": {"color": fixed(SERIES[0]), "custom": {"fillOpacity": 90, "lineWidth": 0, "axisBorderShow": False}},
                    "overrides": [by_name("ord", {"id": "custom.hideFrom", "value": {"viz": True, "legend": True, "tooltip": True}})]},
    "options": {"xField": "age", "orientation": "auto", "barWidth": 0.6, "showValue": "always", "legend": {"showLegend": False},
                "xTickLabelRotation": 0, "tooltip": {"mode": "single"}}})
y += 10

b.table("Containers",
        f"SELECT w.ns AS namespace, w.workload AS workload, w.container AS container, w.repo AS image, if(w.pinned, 'digest', if(w.tag = '', '(none)', w.tag)) AS tag, "
        f"if(r.rolled > 0, toUnixTimestamp($__toTime) - r.rolled, NULL) AS unchanged_for, toUnixTimestamp($__toTime) - w.started AS running_for "
        f"FROM ({WORKLOADS}) AS w LEFT JOIN ({LATEST_RS}) AS r ON r.ns = w.ns AND r.workload = w.workload ORDER BY unchanged_for DESC NULLS LAST, running_for DESC",
        0, y, w=24, h=18, desc="unchanged_for is the time since the Deployment's newest ReplicaSet was created; other workload kinds don't have one. "
                               "running_for is how long the longest-running replica has been up",
        overrides=[by_name("unchanged_for", {"id": "unit", "value": "s"}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                           {"id": "color", "value": {"mode": "thresholds"}}, {"id": "thresholds", "value": AGE_STEPS}),
                   by_name("running_for", {"id": "unit", "value": "s"}),
                   by_name("tag", {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                           {"id": "mappings", "value": [{"type": "value", "options": {**{t: {"color": WARNING} for t in MOVING}, "(none)": {"color": WARNING},
                                                                                       "digest": {"color": SERIES[6]}}}]})])

write(dashboard("k8s-images-clickhouse", "Kubernetes / Image freshness", "Every running container's image and tag, how long it has run and when it was last rolled out, from kube-state-metrics",
                ["kubernetes", "images", "clickhouse"], [var_ds()], b.panels, time_from="now-1h"))
