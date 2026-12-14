"""Shared builders for ClickHouse-backed Grafana dashboards (OTel metrics stored as gauges)."""
import json, sys

DS = {"type": "grafana-clickhouse-datasource", "uid": "${datasource}"}
TABLE = "default.otel_metrics_gauge"
LATEST = "TimeUnix BETWEEN $__toTime - INTERVAL 5 MINUTE AND $__toTime"

def where(metric, scope):
    return f"MetricName = '{metric}' AND $__timeFilter(TimeUnix) AND {scope}"

def _delta_sql(metric, group, scope, per_second, scale=""):
    """Change of a counter stored as a gauge, per interval, summed by group. Resets count from zero."""
    delta = "if(v >= pv, v - pv, v)" + (" / dateDiff('second', pt, t)" if per_second else "")
    return (
        f"WITH per AS (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, cityHash64(Attributes) AS s, max(Value) AS v "
        f"FROM {TABLE} WHERE {where(metric, scope)} GROUP BY t, g, s) "
        f"SELECT t, g, sum(r){scale} AS value FROM (SELECT t, g, {delta} AS r, pt "
        f"FROM (SELECT t, g, v, lagInFrame(v) OVER w AS pv, lagInFrame(t) OVER w AS pt FROM per "
        f"WINDOW w AS (PARTITION BY s ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW))) "
        f"WHERE pt > toDateTime(0) GROUP BY t, g ORDER BY t"
    )

def rate_sql(metric, group, scope, scale=""):
    return _delta_sql(metric, group, scope, True, scale)

def increase_sql(metric, group, scope):
    return _delta_sql(metric, group, scope, False)

def ratio_sql(sum_metric, count_metric, group, scope):
    """Average of a histogram or summary per interval: increase of its sum over increase of its count."""
    inner = (
        f"WITH per AS (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, MetricName AS m, "
        f"cityHash64(MetricName, mapFilter((k, v) -> k != 'le', Attributes)) AS s, max(Value) AS v "
        f"FROM {TABLE} WHERE MetricName IN ('{sum_metric}', '{count_metric}') AND $__timeFilter(TimeUnix) AND {scope} GROUP BY t, g, m, s) "
        f"SELECT t, g, sumIf(r, m = '{sum_metric}') / nullIf(sumIf(r, m = '{count_metric}'), 0) AS value "
        f"FROM (SELECT t, g, m, if(v >= pv, v - pv, v) AS r, pt FROM (SELECT t, g, m, v, lagInFrame(v) OVER w AS pv, "
        f"lagInFrame(t) OVER w AS pt FROM per WINDOW w AS (PARTITION BY s ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW))) "
        f"WHERE pt > toDateTime(0) GROUP BY t, g ORDER BY t"
    )
    return inner

def gauge_sql(metric, group, scope, agg="sum"):
    """Gauge averaged per series per interval, then combined by group."""
    return (
        f"SELECT t, g, {agg}(v) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, cityHash64(Attributes) AS s, avg(Value) AS v "
        f"FROM {TABLE} WHERE {where(metric, scope)} GROUP BY t, g, s) GROUP BY t, g ORDER BY t"
    )

def total_increase_sql(metric, scope):
    """Total increase of a counter over the whole time range, summing positive steps so resets don't subtract."""
    return (
        f"SELECT sum(if(v >= pv, v - pv, v)) FROM (SELECT Value AS v, lagInFrame(Value) OVER w AS pv, "
        f"lagInFrame(TimeUnix) OVER w AS pt FROM {TABLE} WHERE {where(metric, scope)} "
        f"WINDOW w AS (PARTITION BY cityHash64(Attributes) ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) "
        f"WHERE pt > toDateTime(0)"
    )

def union(*sqls):
    """Several long-format series in one query, sorted by time as Grafana requires."""
    return "SELECT t, g, value FROM (" + " UNION ALL ".join(f"({q})" for q in sqls) + ") ORDER BY t"

def target(sql, fmt=0):
    return {"refId": "A", "datasource": DS, "editorType": "sql", "format": fmt,
            "queryType": "timeseries" if fmt == 0 else "table", "rawSql": sql}

class Builder:
    def __init__(self):
        self.panels, self._id = [], 0

    def nid(self):
        self._id += 1
        return self._id

    def ts(self, title, sql, unit, x, y, w=12, h=8, stack=False, desc="", bars=False, legend_calcs=("mean", "max"),
           interval="1m", overrides=None, decimals=None):
        self.panels.append({
            "id": self.nid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "interval": interval, "targets": [target(sql)],
            "fieldConfig": {"defaults": {"unit": unit, "min": 0, "custom": {
                "drawStyle": "bars" if bars else "line", "lineWidth": 1, "fillOpacity": 80 if bars else (25 if stack else 0),
                "showPoints": "never", "stacking": {"mode": "normal" if (stack or bars) else "none", "group": "A"}},
                "displayName": "${__field.labels.g}", **({"decimals": decimals} if decimals is not None else {})},
                "overrides": overrides or []},
            "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": list(legend_calcs),
                                   "sortBy": "Max", "sortDesc": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}}})

    def stat(self, title, sql, unit, x, y, w=4, h=4, fmt=1, reduce="lastNotNull", desc="", thresholds=None, decimals=None, mappings=None):
        defaults = {"unit": unit, "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "blue", "value": None}]}}
        if decimals is not None:
            defaults["decimals"] = decimals
        if mappings:
            defaults["mappings"] = mappings
        self.panels.append({
            "id": self.nid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "interval": "1m", "targets": [target(sql, fmt)],
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"reduceOptions": {"calcs": [reduce], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "area" if fmt == 0 else "none", "textMode": "value"}})

    def table(self, title, sql, x, y, w=24, h=9, overrides=None, desc="", sort=None):
        self.panels.append({
            "id": self.nid(), "type": "table", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql, 1)],
            "fieldConfig": {"defaults": {"custom": {"filterable": True}}, "overrides": overrides or []},
            "options": {"showHeader": True, "sortBy": sort or []}})

    def row(self, title, y):
        self.panels.append({"id": self.nid(), "type": "row", "title": title, "collapsed": False,
                            "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})

def red_above(n):
    return {"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "red", "value": n}]}

def var_ds():
    return {"name": "datasource", "label": "Data source", "type": "datasource", "query": "grafana-clickhouse-datasource",
            "current": {"text": "clickhouse", "value": "clickhouse"}, "hide": 0}

def var_query(name, sql, label):
    return {"name": name, "label": label, "type": "query", "datasource": DS, "query": sql, "definition": sql,
            "refresh": 2, "multi": True, "includeAll": True, "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            "sort": 1}

def dashboard(uid, title, desc, tags, variables, panels, time_from="now-6h"):
    return {"uid": uid, "title": title, "description": desc, "tags": tags, "editable": True, "graphTooltip": 1,
            "schemaVersion": 41, "time": {"from": time_from, "to": "now"}, "refresh": "1m",
            "templating": {"list": variables}, "annotations": {"list": []}, "panels": panels}

def write(d):
    json.dump(d, sys.stdout, indent=2)
    sys.stdout.write("\n")

def var_custom(name, label, values, multi=True):
    opts = [{"text": v, "value": v, "selected": True} for v in values]
    return {"name": name, "label": label, "type": "custom", "query": ",".join(values), "options": opts, "multi": multi,
            "includeAll": True, "current": {"selected": True, "text": ["All"], "value": ["$__all"]}}

def var_textbox(name, label, desc=""):
    return {"name": name, "label": label, "type": "textbox", "query": "", "current": {"text": "", "value": ""}, "description": desc}

def logs_panel(builder, title, sql, x, y, w=24, h=14, desc=""):
    builder.panels.append({
        "id": builder.nid(), "type": "logs", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [{"refId": "A", "datasource": DS, "editorType": "sql", "format": 2, "queryType": "logs", "rawSql": sql}],
        "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "enableLogDetails": True,
                    "dedupStrategy": "none", "prettifyLogMessage": False, "showLabels": False, "showCommonLabels": False}})

def deltas(metric_cond, group, scope, per_second=True):
    """Per-interval change of counters matching metric_cond, as (t, g, m, r) summed per metric. Resets count from zero."""
    delta = "if(v >= pv, v - pv, v)" + (" / dateDiff('second', pt, t)" if per_second else "")
    return (
        f"SELECT t, g, m, sum(r) AS r FROM (SELECT t, g, m, {delta} AS r, pt FROM (SELECT t, g, m, v, lagInFrame(v) OVER w AS pv, "
        f"lagInFrame(t) OVER w AS pt FROM (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, MetricName AS m, cityHash64(MetricName, Attributes) AS s, "
        f"max(Value) AS v FROM {TABLE} WHERE {metric_cond} AND $__timeFilter(TimeUnix) AND {scope} GROUP BY t, g, m, s) "
        f"WINDOW w AS (PARTITION BY s ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW))) WHERE pt > toDateTime(0) GROUP BY t, g, m"
    )

def range_steps(metric_cond, scope):
    """Positive steps of counters over the whole time range as (mm, aa, d): metric name, attributes and step. Totals ignore resets."""
    return (
        f"SELECT mm, aa, if(v >= pv, v - pv, v) AS d FROM (SELECT MetricName AS mm, Attributes AS aa, Value AS v, "
        f"lagInFrame(Value) OVER w AS pv, lagInFrame(TimeUnix) OVER w AS pt FROM {TABLE} WHERE {metric_cond} AND $__timeFilter(TimeUnix) "
        f"AND {scope} WINDOW w AS (PARTITION BY cityHash64(MetricName, Attributes) ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) "
        f"WHERE pt > toDateTime(0)"
    )

def timeline_panel(builder, title, sql, x, y, w=24, h=8, mappings=None, desc="", interval="5m", thresholds=None):
    builder.panels.append({
        "id": builder.nid(), "type": "state-timeline", "title": title, "description": desc, "datasource": DS, "interval": interval,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql)],
        "fieldConfig": {"defaults": {"displayName": "${__field.labels.g}", "color": {"mode": "thresholds"},
                                     "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "transparent", "value": None}, {"color": "green", "value": 1}]},
                                     "mappings": mappings or [{"type": "value", "options": {"0": {"text": "off"}, "1": {"text": "on"}}}]},
                        "overrides": []},
        "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8, "alignValue": "left",
                    "legend": {"showLegend": False}, "tooltip": {"mode": "single"}}})
