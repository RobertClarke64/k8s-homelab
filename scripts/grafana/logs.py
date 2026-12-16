"""Generates the log explorer dashboard over otel_logs: cluster pods via Alloy and Docker containers pushed from other hosts."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

LOGS = "default.otel_logs"
# Cluster pods carry namespace and container; Docker logs pushed from other hosts carry nodename and container_name
# Plex's log file only carries job and app, so fall back through those before giving up
SOURCE = ("coalesce(nullIf(LogAttributes['namespace'], ''), nullIf(LogAttributes['nodename'], ''), "
          "nullIf(LogAttributes['job'], ''), 'other')")
WORKLOAD = ("coalesce(nullIf(LogAttributes['container'], ''), nullIf(LogAttributes['container_name'], ''), "
            "nullIf(LogAttributes['app'], ''), 'unknown')")
LEVEL = "if(SeverityText = '', 'unknown', lower(SeverityText))"
SEL = (f"{SOURCE} IN (${{source:singlequote}}) AND {WORKLOAD} IN (${{workload:singlequote}}) AND {LEVEL} IN (${{level:singlequote}}) "
       f"AND (empty('${{search}}') OR positionCaseInsensitive(Body, '${{search}}') > 0)")
TF = "$__timeFilter(Timestamp)"
ERROR = "SeverityNumber >= 17"
WARN = "SeverityNumber BETWEEN 13 AND 16"
# Clicking a source or workload in a table reopens this dashboard filtered to it, keeping the time range, severity and
# search. They set the Source and Workload variables, so the dropdowns show the filter and All clears it
KEEP = "${__url_time_range}&${level:queryparam}&${search:queryparam}"
SOURCE_LINK = {"title": "Show only ${__value.text}", "url": "/d/logs-clickhouse?var-source=${__value.raw}&var-workload=$__all&" + KEEP}
WORKLOAD_LINK = {"title": "Show only ${__data.fields.source}/${__value.text}",
                 "url": "/d/logs-clickhouse?var-source=${__data.fields.source}&var-workload=${__value.raw}&" + KEEP}
DRILL = [{"matcher": {"id": "byName", "options": "source"}, "properties": [{"id": "links", "value": [SOURCE_LINK]}]},
         {"matcher": {"id": "byName", "options": "workload"}, "properties": [{"id": "links", "value": [WORKLOAD_LINK]}]}]
LEVEL_COLOURS = {"fatal": "dark-red", "error": "red", "warn": "orange", "info": "green", "debug": "blue", "trace": "purple", "unknown": "text"}

b = Builder()
y = 0
b.row("Sources", y); y += 1
b.table("Log sources",
        f"SELECT {SOURCE} AS source, {WORKLOAD} AS workload, count() AS lines, countIf({ERROR}) AS errors, countIf({WARN}) AS warnings, "
        f"max(Timestamp) AS last_line FROM {LOGS} WHERE {TF} AND {SEL} GROUP BY source, workload ORDER BY lines DESC LIMIT 200",
        0, y, w=24, h=10, desc="Everything that logged in the time range, busiest first. Click a source to see only its workloads and lines, or a "
                               "workload to see only that one; set Source and Workload back to All to return here",
        overrides=DRILL + [
            {"matcher": {"id": "byName", "options": "lines"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}},
                {"id": "min", "value": 0}, {"id": "color", "value": {"mode": "fixed", "fixedColor": "blue"}}, {"id": "unit", "value": "short"}]},
            {"matcher": {"id": "byName", "options": "errors"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "thresholds", "value": red_above(1)}]},
            {"matcher": {"id": "byName", "options": "warnings"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": "orange", "value": 1}]}}]}])
y += 10

b.row("Volume", y); y += 1
b.stat("Lines per minute", f"SELECT count() / greatest(dateDiff('minute', $__fromTime, $__toTime), 1) FROM {LOGS} WHERE {TF} AND {SEL}", "short", 0, y,
       decimals=0, desc="Average over the time range")
b.stat("Errors", f"SELECT countIf({ERROR}) FROM {LOGS} WHERE {TF} AND {SEL}", "short", 4, y, thresholds=red_above(1),
       desc="Lines at error or fatal severity in the time range")
b.stat("Warnings", f"SELECT countIf({WARN}) FROM {LOGS} WHERE {TF} AND {SEL}", "short", 8, y,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 1}]})
b.stat("Error share", f"SELECT countIf({ERROR}) / nullIf(count(), 0) FROM {LOGS} WHERE {TF} AND {SEL}", "percentunit", 12, y, decimals=2,
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 0.01}, {"color": "red", "value": 0.05}]})
b.stat("Sources", f"SELECT uniqExact({SOURCE}, {WORKLOAD}) FROM {LOGS} WHERE {TF} AND {SEL}", "none", 16, y,
       desc="Distinct workloads that logged in the time range")
b.stat("Noisiest workload",
       f"SELECT concat({SOURCE}, '/', {WORKLOAD}) AS w FROM {LOGS} WHERE {TF} AND {SEL} GROUP BY w ORDER BY count() DESC LIMIT 1", "none", 20, y,
       desc="The workload that logged the most lines in the time range")
y += 4
b.ts("Lines by severity", f"SELECT $__timeInterval(Timestamp) AS t, {LEVEL} AS g, count() AS value FROM {LOGS} WHERE {TF} AND {SEL} GROUP BY t, g ORDER BY t",
     "short", 0, y, bars=True, legend_calcs=("sum",),
     overrides=[{"matcher": {"id": "byName", "options": lv}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
                for lv, c in LEVEL_COLOURS.items()])
b.ts("Lines by source",
     f"SELECT $__timeInterval(Timestamp) AS t, concat({SOURCE}, '/', {WORKLOAD}) AS g, count() AS value FROM {LOGS} WHERE {TF} AND {SEL} "
     f"AND concat({SOURCE}, '/', {WORKLOAD}) IN (SELECT concat({SOURCE}, '/', {WORKLOAD}) FROM {LOGS} WHERE {TF} AND {SEL} "
     f"GROUP BY 1 ORDER BY count() DESC LIMIT 10) GROUP BY t, g ORDER BY t",
     "short", 12, y, stack=True, legend_calcs=("sum",), desc="The 10 workloads with the most lines in the time range")
y += 8

b.row("Errors", y); y += 1
b.table("Errors by workload",
        f"SELECT {SOURCE} AS source, {WORKLOAD} AS workload, countIf({ERROR}) AS errors, countIf({WARN}) AS warnings, count() AS lines, "
        f"max(if({ERROR}, Timestamp, NULL)) AS last_error, substring(argMaxIf(Body, Timestamp, {ERROR}), 1, 200) AS last_message "
        f"FROM {LOGS} WHERE {TF} AND {SEL} GROUP BY source, workload HAVING errors + warnings > 0 ORDER BY errors DESC, warnings DESC LIMIT 50",
        0, y, w=24, h=9,
        overrides=DRILL + [{"matcher": {"id": "byName", "options": "errors"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "thresholds", "value": red_above(1)}]},
            {"matcher": {"id": "byName", "options": "last_message"}, "properties": [{"id": "custom.width", "value": 600}]}])
y += 9
b.table("Most frequent errors",
        f"SELECT concat({SOURCE}, '/', {WORKLOAD}) AS workload, "
        f"substring(replaceRegexpAll(Body, '[0-9a-fA-F]{{8}}-[0-9a-fA-F-]{{27}}|[0-9]+', '#'), 1, 180) AS pattern, count() AS lines, "
        f"max(Timestamp) AS last_seen, substring(any(Body), 1, 300) AS example "
        f"FROM {LOGS} WHERE {TF} AND {SEL} AND {ERROR} GROUP BY workload, pattern ORDER BY lines DESC LIMIT 30",
        0, y, w=24, h=9, desc="Error lines grouped by message, with numbers and IDs replaced by #, so repeats of the same error count together",
        overrides=[{"matcher": {"id": "byName", "options": "pattern"}, "properties": [{"id": "custom.width", "value": 600}]}])
y += 9

b.row("Lines", y); y += 1
logs_panel(b, "Log lines",
           f"SELECT Timestamp AS timestamp, Body AS body, {LEVEL} AS level, {SOURCE} AS source, {WORKLOAD} AS workload, "
           f"LogAttributes['pod'] AS pod FROM {LOGS} WHERE {TF} AND {SEL} ORDER BY Timestamp DESC LIMIT 1000",
           0, y, h=18, desc="Newest 1000 lines matching the filters. Use Search to find a word or phrase")

src_sql = f"SELECT DISTINCT {SOURCE} FROM {LOGS} WHERE {TF} ORDER BY 1"
wl_sql = f"SELECT DISTINCT {WORKLOAD} FROM {LOGS} WHERE {TF} AND {SOURCE} IN (${{source:singlequote}}) ORDER BY 1"
write(dashboard("logs-clickhouse", "Observability / Logs", "Logs from cluster pods and Docker hosts, stored in ClickHouse",
                ["logs", "clickhouse"],
                [var_ds(), var_query("source", src_sql, "Source"), var_query("workload", wl_sql, "Workload"),
                 var_custom("level", "Severity", list(LEVEL_COLOURS)), var_textbox("search", "Search", "Case-insensitive text to find in log lines")],
                b.panels, time_from="now-1h"))
