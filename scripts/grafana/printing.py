"""Generates the 3D printing history dashboard: prints, jobs, status over time and printer hours.

Print history comes from Home Assistant's own recorder through the home-assistant Infinity datasource, so it reaches back
as far as Home Assistant keeps history (10 days by default), not just to when ClickHouse started collecting.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

HAS = {"type": "yesoreyeram-infinity-datasource", "uid": "home-assistant"}
HIST = "https://home.robertclarke.co.uk/api/history/period/${__from:date:iso}?minimal_response&no_attributes&end_time=${__to:date:iso}&filter_entity_id="
P = "sensor.bambu_lab_p1s_"
HA = "ServiceName = 'homeassistant'"

def history(entity, selector="$[0]", columns=None, ref="A"):
    """Home Assistant history for one entity, as rows of time and state."""
    t = {"refId": ref, "datasource": HAS, "type": "json", "source": "url", "format": "table", "parser": "backend",
         "url": HIST + P + entity, "url_options": {"method": "GET"}, "root_selector": selector}
    if columns:
        t["columns"] = [{"selector": s, "text": n, "type": ty} for s, n, ty in columns]
    return t

def ha_stat(title, tgt, unit, x, y, w=4, colour=None, thresholds=None, desc="", calc="lastNotNull", background=False, decimals=None):
    hero(b, title, "SELECT 1", unit, x, y, w=w, colour=colour, thresholds=thresholds, desc=desc, background=background, decimals=decimals)
    p = b.panels[-1]
    p["datasource"], p["targets"] = HAS, [tgt]
    p["options"]["reduceOptions"]["calcs"] = [calc]

STATES = {"running": ("printing", SERIES[0]), "prepare": ("preparing", SERIES[2]), "pause": ("paused", WARNING),
          "finish": ("finished", GOOD), "failed": ("failed", CRITICAL), "idle": ("idle", "transparent"),
          "offline": ("off", "#2c2c2a"), "unavailable": ("off", "#2c2c2a"), "unknown": ("off", "#2c2c2a")}
REAL = '$[0][state != "unavailable" and state != "unknown"]'

b = Builder()
y = 0
ha_stat("Prints finished", history("print_status", '$append([], {"value": $count($[0][state = "finish"])})'), "none", 0, y, colour=GOOD,
        desc="In the time range, as far back as Home Assistant keeps history")
ha_stat("Prints failed", history("print_status", '$append([], {"value": $count($[0][state = "failed"])})'), "none", 4, y, background=True,
        thresholds=steps((None, GOOD), (1, CRITICAL)))
ha_stat("Printing time", history("total_usage", REAL, [("last_changed", "time", "timestamp"), ("state", "hours", "number")]), "h", 8, y,
        colour=SERIES[0], calc="range", decimals=1, desc="Rise in the printer's lifetime hours over the time range")
hero(b, "Lifetime hours", f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND Attributes['entity'] = '{P}total_usage' "
     f"AND MetricName = 'hass_sensor_duration_h' AND Value > 0 AND {LATEST}", "h", 12, y, colour=SERIES[6], decimals=0)
hero(b, "Last print", f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND Attributes['entity'] = '{P}print_weight' "
     f"AND MetricName = 'hass_sensor_weight_g' AND Value > 0 AND {LATEST}", "massg", 16, y, colour=SERIES[1], decimals=1, desc="Filament weight of the most recent job")
hero(b, "Energy this month", f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND Attributes['entity'] = '{P}plug_this_month_s_consumption' "
     f"AND MetricName = 'hass_sensor_energy_kwh' AND {LATEST}", "kwatth", 20, y, colour=SERIES[3], decimals=1, desc="The printer's smart plug")
y += 4

b.panels.append({
    "id": b.nid(), "type": "state-timeline", "title": "What the printer was doing", "datasource": HAS, "gridPos": {"x": 0, "y": y, "w": 24, "h": 5},
    "targets": [history("print_status", columns=[("last_changed", "time", "timestamp"), ("state", "status", "string")])],
    "fieldConfig": {"defaults": {"color": {"mode": "thresholds"}, "thresholds": steps((None, "transparent")), "custom": {"fillOpacity": 90, "lineWidth": 0},
                                 "mappings": [{"type": "value", "options": {k: {"text": t, "color": c} for k, (t, c) in STATES.items()}}]},
                    "overrides": []},
    "options": {"showValue": "auto", "mergeValues": True, "rowHeight": 0.8, "alignValue": "center",
                "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "single"}}})
y += 5

b.panels.append({
    "id": b.nid(), "type": "timeseries", "title": "Lifetime printer hours", "datasource": HAS, "gridPos": {"x": 0, "y": y, "w": 12, "h": 9},
    "description": "Each step up is a print",
    "targets": [history("total_usage", REAL, [("last_changed", "time", "timestamp"), ("state", "hours", "number")])],
    "fieldConfig": {"defaults": {"unit": "h", "color": fixed(SERIES[0]), "decimals": 1,
                                 "custom": {"drawStyle": "line", "lineInterpolation": "stepAfter", "lineWidth": 2, "fillOpacity": 18,
                                            "gradientMode": "opacity", "showPoints": "never", "axisBorderShow": False}}, "overrides": []},
    "options": {"legend": {"showLegend": False}, "tooltip": {"mode": "single"}}})
b.panels.append({
    "id": b.nid(), "type": "table", "title": "Jobs", "datasource": HAS, "gridPos": {"x": 12, "y": y, "w": 12, "h": 9},
    "targets": [history("task_name", '$[0][state != "unknown" and state != "unavailable" and state != ""]',
                        [("last_changed", "started", "timestamp"), ("state", "job", "string")])],
    "fieldConfig": {"defaults": {"noValue": "No jobs in this time range"}, "overrides": [by_name("started", {"id": "custom.width", "value": 170})]},
    "options": {"showHeader": True, "sortBy": [{"displayName": "started", "desc": True}], "cellHeight": "sm"},
    "description": "Each job the printer started, newest first"})
y += 9

line(b, "Nozzle and bed during prints", f"SELECT $__timeInterval(TimeUnix) AS t, if(Attributes['entity'] LIKE '%nozzle%', 'nozzle', 'bed') AS g, max(Value) AS value "
     f"FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_temperature_celsius' AND Attributes['entity'] IN ('{P}nozzle_temperature', '{P}bed_temperature') "
     f"AND Value > 0 AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t", "celsius", 0, y, w=12, h=9, names=["nozzle", "bed"], interval="5m",
     legend=("max",), desc="From ClickHouse, so only since it started collecting")
line(b, "AMS humidity", f"SELECT $__timeInterval(TimeUnix) AS t, 'AMS' AS g, avg(Value) AS value FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_humidity_percent' "
     f"AND Attributes['entity'] = '{P}ams_1_humidity' AND Value > 0 AND $__timeFilter(TimeUnix) GROUP BY t ORDER BY t", "percent", 12, y, w=12, h=9,
     names=["AMS"], interval="30m", legend=("lastNotNull", "max"), fill=20,
     desc="Filament absorbs moisture above about 30%. Swap the desiccant when it climbs",
     overrides=[{"matcher": {"id": "byName", "options": "AMS"}, "properties": [{"id": "custom.thresholdsStyle", "value": {"mode": "line"}},
                {"id": "thresholds", "value": steps((None, "transparent"), (30, WARNING))}]}])

write(dashboard("home-printing", "Home / 3D printing", "Prints, jobs, printer status and hours from Home Assistant's history and ClickHouse",
                ["home-assistant", "bambu", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
