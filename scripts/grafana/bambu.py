"""Generates the Bambu Lab P1S printer dashboard from its Home Assistant entities."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
P = "bambu_lab_p1s_"

def ent(domain, name):
    return f"Attributes['entity'] = '{domain}.{P}{name}'"

def latest(metric, domain, name):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND MetricName = '{metric}' AND {ent(domain, name)} AND {LATEST}"

def series(metric, pairs, interval_agg="avg"):
    """pairs: (entity name, label)"""
    cond = " OR ".join(f"Attributes['entity'] = 'sensor.{P}{n}'" for n, _ in pairs)
    label = "multiIf(" + ", ".join(f"Attributes['entity'] = 'sensor.{P}{n}', '{l}'" for n, l in pairs) + ", '')"
    return (f"SELECT $__timeInterval(TimeUnix) AS t, {label} AS g, {interval_agg}(Value) AS value FROM {TABLE} WHERE {HA} "
            f"AND MetricName = '{metric}' AND ({cond}) AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t")

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

ONOFF = [{"type": "value", "options": {"1": {"text": "Online", "color": "green"}, "0": {"text": "Offline", "color": "red"}}}]
TEMP = "hass_sensor_temperature_celsius"
HASS = "https://home.robertclarke.co.uk"


def media(title, entity, column, url, x, y, w, h, desc=""):
    """Business Media panel showing an image URL built from an entity's attributes, read through the Home Assistant API.
    The URLs carry Home Assistant's short-lived per-entity token, so the dashboard refresh keeps them current."""
    query = {"refId": "A", "datasource": {"type": "yesoreyeram-infinity-datasource", "uid": "home-assistant"}, "type": "json",
             "source": "url", "format": "table", "parser": "backend", "url": f"{HASS}/api/states/{entity}", "url_options": {"method": "GET"},
             "root_selector": "attributes", "columns": [{"selector": column, "text": "value", "type": "string"}],
             "computed_columns": [{"selector": url, "text": "url", "type": "string"}]}
    b.panels.append({"id": b.nid(), "type": "volkovlabs-image-panel", "title": title, "description": desc,
                     "gridPos": {"x": x, "y": y, "w": w, "h": h}, "datasource": query["datasource"], "targets": [query],
                     "options": {"mediaSources": [{"field": "url", "id": "url", "type": "image", "refId": "A"}],
                                 "toolbar": False, "scale": "auto",
                                 # Fit the height and let the width follow, so the image keeps its aspect ratio
                                 "heightMode": "auto", "widthMode": "original",
                                 "noResultsMessage": "Not available"}})

b = Builder()
y = 0
b.row("Now", y); y += 1
b.stat("Printer", latest("hass_binary_sensor_state", "binary_sensor", "online"), "none", 0, y, w=3, mappings=ONOFF)
b.stat("Progress", f"SELECT ({latest('hass_sensor_unit_percent', 'sensor', 'print_progress')}) / 100", "percentunit", 3, y, w=4, decimals=0,
       thresholds=steps((None, "blue")))
b.stat("Time remaining", f"SELECT ({latest('hass_sensor_duration_h', 'sensor', 'remaining_time')}) * 3600", "s", 7, y, w=4)
b.stat("Layer",
       f"SELECT concat(toString(toUInt32(({latest('hass_sensor_state', 'sensor', 'current_layer')}))), ' / ', "
       f"toString(toUInt32(({latest('hass_sensor_state', 'sensor', 'total_layer_count')}))))", "none", 11, y, w=3)
b.stat("Nozzle", latest(TEMP, "sensor", "nozzle_temperature"), "celsius", 14, y, w=3, decimals=0, thresholds=steps((None, "blue"), (50, "orange"), (180, "red")))
b.stat("Bed", latest(TEMP, "sensor", "bed_temperature"), "celsius", 17, y, w=3, decimals=0, thresholds=steps((None, "blue"), (40, "orange"), (80, "red")))
b.stat("Errors",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND MetricName = 'hass_binary_sensor_state' "
       f"AND Attributes['entity'] IN ('binary_sensor.{P}print_error', 'binary_sensor.{P}hms_errors') AND {LATEST} GROUP BY Attributes['entity'])",
       "none", 20, y, w=4, thresholds=red_above(1), mappings=[{"type": "value", "options": {"0": {"text": "None", "color": "green"}}}],
       desc="Print errors and HMS (health management) alerts")
y += 4
b.stat("Plug power", latest("hass_sensor_power_w", "sensor", "plug_current_consumption"), "watt", 0, y, w=4, decimals=1)
b.stat("Energy this month", latest("hass_sensor_energy_kwh", "sensor", "plug_this_month_s_consumption"), "kwatth", 4, y, w=4, decimals=2)
b.stat("Total print time", f"SELECT ({latest('hass_sensor_duration_h', 'sensor', 'total_usage')}) * 3600", "s", 8, y, w=4,
       desc="Lifetime hours the printer has spent printing")
b.stat("AMS humidity", latest("hass_sensor_humidity_percent", "sensor", "ams_1_humidity"), "percent", 12, y, w=4, decimals=0,
       thresholds=steps((None, "green"), (30, "orange"), (40, "red")), desc="Filament absorbs moisture above about 30%. Swap the desiccant when it climbs")
b.stat("Wi-Fi signal", latest("hass_sensor_signal_strength_dbm", "sensor", "wi_fi_signal"), "dBm", 16, y, w=4, decimals=0,
       thresholds=steps((None, "red"), (-75, "orange"), (-65, "green")))
b.stat("Last print weight", latest("hass_sensor_weight_g", "sensor", "print_weight"), "massg", 20, y, w=4, decimals=1)
y += 4

b.row("Camera", y); y += 1
media("Camera", "camera.bambu_lab_p1s_camera", "access_token",
      f"'{HASS}/api/camera_proxy_stream/camera.bambu_lab_p1s_camera?token=' + value", 0, y, 11, 13,
      desc="Live view through Home Assistant")
media("Current print", "image.bambu_lab_p1s_cover_image", "entity_picture", f"'{HASS}' + value", 11, y, 13, 13,
      desc="Preview of the plate being printed, or the last one")
y += 13

b.row("History", y); y += 1
timeline_panel(b, "Printing",
               f"SELECT $__timeInterval(TimeUnix) AS t, 'printer' AS g, if(max(Value) > 0, 1, 0) AS value FROM {TABLE} WHERE {HA} "
               f"AND MetricName = '{TEMP}' AND {ent('sensor', 'nozzle_target_temperature')} AND $__timeFilter(TimeUnix) GROUP BY t ORDER BY t",
               0, y, h=4, interval="1m", desc="When the nozzle had a target temperature, meaning a print or preheat was running",
               mappings=[{"type": "value", "options": {"1": {"text": "printing", "color": "green"}, "0": {"text": "idle", "color": "transparent"}}}])
y += 4
b.ts("Temperatures",
     series(TEMP, [("nozzle_temperature", "nozzle"), ("nozzle_target_temperature", "nozzle target"), ("bed_temperature", "bed"),
                   ("bed_target_temperature", "bed target"), ("ams_1_temperature", "AMS")]),
     "celsius", 0, y, w=16, interval="1m", decimals=0,
     overrides=[{"matcher": {"id": "byRegexp", "options": ".*target"}, "properties": [
         {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}, {"id": "custom.lineInterpolation", "value": "stepAfter"}]}])
b.ts("Progress", f"SELECT t, g, value / 100 AS value FROM ({series('hass_sensor_unit_percent', [('print_progress', 'progress')], 'max')})",
     "percentunit", 16, y, w=8, interval="1m")
b.panels[-1]["fieldConfig"]["defaults"]["max"] = 1
y += 8
b.ts("Fans",
     f"SELECT t, g, value / 100 AS value FROM ({series('hass_sensor_unit_percent', [('cooling_fan_speed', 'part cooling'), ('aux_fan_speed', 'auxiliary'), ('chamber_fan_speed', 'chamber'), ('heatbreak_fan_speed', 'heatbreak')])})",
     "percentunit", 0, y, w=8, interval="1m")
b.ts("Plug power", series("hass_sensor_power_w", [("plug_current_consumption", "power")]), "watt", 8, y, w=8, interval="1m")
b.ts("AMS humidity", series("hass_sensor_humidity_percent", [("ams_1_humidity", "humidity")]), "percent", 16, y, w=8, interval="5m", decimals=0)
for p in b.panels:
    if p["title"] in ("Temperatures", "AMS humidity"):
        p["fieldConfig"]["defaults"].pop("min", None)

write(dashboard("bambu-p1s-clickhouse", "Home / Bambu Lab P1S", "3D printer status, temperatures, fans, AMS and power from Home Assistant, stored in ClickHouse",
                ["bambu", "home-assistant", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
