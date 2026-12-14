"""Generates the home climate dashboard from Home Assistant sensors."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
ENT = "Attributes['entity']"
NAME = "Attributes['friendly_name']"
TEMP, HUM = "hass_sensor_temperature_celsius", "hass_sensor_humidity_percent"
THERMO_RE = r"^sensor\\.(.+)_thermometer_(temperature|humidity)$"
ROOM_KEY = f"replaceRegexpOne({ENT}, '{THERMO_RE}', '\\\\1')"
ROOM_NAME = f"replaceRegexpOne({NAME}, ' Thermometer (Temperature|Humidity)$', '')"
THERMOS = f"match({ENT}, '{THERMO_RE}')"
WISER = "climate.wiser_lounge"
FRIDGE = {"sensor.refrigerator_fridge_temperature": "Fridge", "sensor.refrigerator_freezer_temperature": "Freezer"}

def series(metric, cond, label, interval_agg="avg"):
    return (f"SELECT $__timeInterval(TimeUnix) AS t, {label} AS g, {interval_agg}(Value) AS value FROM {TABLE} WHERE {HA} "
            f"AND MetricName = '{metric}' AND {cond} AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t")

def latest_one(metric, cond):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND MetricName = '{metric}' AND {cond} AND {LATEST}"

def colour_steps(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in steps]}

def no_min(panel_title):
    for p in b.panels:
        if p["title"] == panel_title:
            p["fieldConfig"]["defaults"].pop("min", None)

b = Builder()
y = 0
b.row("Rooms", y); y += 1
b.table("Rooms",
        f"SELECT any(name) AS room, argMaxIf(Value, TimeUnix, MetricName = '{TEMP}') AS temperature, "
        f"argMaxIf(Value, TimeUnix, MetricName = '{HUM}') AS humidity, minIf(Value, MetricName = '{TEMP}') AS lowest, "
        f"maxIf(Value, MetricName = '{TEMP}') AS highest FROM (SELECT {ROOM_KEY} AS room_key, {ROOM_NAME} AS name, MetricName, Value, TimeUnix "
        f"FROM {TABLE} WHERE {HA} AND MetricName IN ('{TEMP}', '{HUM}') AND {THERMOS} AND $__timeFilter(TimeUnix)) GROUP BY room_key ORDER BY room",
        0, y, w=10, h=8, desc="Thermometers' latest readings, and the lowest and highest temperature in the time range",
        overrides=[
            {"matcher": {"id": "byName", "options": n}, "properties": [{"id": "unit", "value": "celsius"}, {"id": "decimals", "value": 1}]}
            for n in ("temperature", "lowest", "highest")] + [
            {"matcher": {"id": "byName", "options": "temperature"}, "properties": [
                {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "gradient"}},
                {"id": "thresholds", "value": colour_steps((None, "blue"), (17, "green"), (23, "orange"), (26, "red"))}]},
            {"matcher": {"id": "byName", "options": "humidity"}, "properties": [
                {"id": "unit", "value": "percent"}, {"id": "decimals", "value": 0},
                {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                {"id": "thresholds", "value": colour_steps((None, "orange"), (30, "green"), (60, "orange"), (70, "red"))}]}])
b.ts("Temperature by room",
     union(series(TEMP, THERMOS, ROOM_NAME),
           series("hass_climate_current_temperature_celsius", f"{ENT} = '{WISER}'", "'Lounge thermostat'")),
     "celsius", 10, y, w=14, legend_calcs=("mean", "min", "max"), interval="5m", decimals=1)
no_min("Temperature by room")
y += 8
b.ts("Humidity by room", series(HUM, THERMOS, ROOM_NAME), "percent", 0, y, legend_calcs=("mean", "min", "max"), interval="5m", decimals=0,
     desc="Indoors, 40 to 60% is comfortable. Sustained readings above 60% encourage condensation and mould")
no_min("Humidity by room")
b.ts("Office air pressure", series("hass_sensor_atmospheric_pressure_hpa", f"{ENT} = 'sensor.rob_office_thermometer_pressure'", "'pressure'"),
     "pressurehpa", 12, y, legend_calcs=("mean", "min", "max"), interval="5m", decimals=1,
     desc="Falling pressure often comes before wetter, windier weather")
no_min("Office air pressure")
y += 8

b.row("Heating", y); y += 1
ACTION = f"MetricName = 'hass_climate_action' AND {ENT} = '{WISER}'"
b.stat("Heating now",
       f"SELECT argMax(Attributes['action'], TimeUnix) FROM {TABLE} WHERE {HA} AND {ACTION} AND Value = 1 AND {LATEST}", "none", 0, y,
       mappings=[{"type": "value", "options": {"heating": {"text": "Heating", "color": "orange"}, "preheating": {"text": "Preheating", "color": "orange"},
                                               "idle": {"text": "Idle", "color": "blue"}, "off": {"text": "Off", "color": "text"}}}])
b.stat("Lounge temperature", latest_one("hass_climate_current_temperature_celsius", f"{ENT} = '{WISER}'"), "celsius", 4, y, decimals=1,
       desc="As measured by the Wiser thermostat")
b.stat("Target", latest_one("hass_climate_target_temperature_celsius", f"{ENT} = '{WISER}'"), "celsius", 8, y, decimals=1)
b.stat("Mode",
       f"SELECT concat(argMaxIf(Attributes['mode'], TimeUnix, MetricName = 'hass_climate_mode'), "
       f"if(empty(argMaxIf(Attributes['mode'], TimeUnix, MetricName = 'hass_climate_preset_mode')), '', "
       f"concat(' / ', replaceAll(argMaxIf(Attributes['mode'], TimeUnix, MetricName = 'hass_climate_preset_mode'), '_', ' ')))) FROM {TABLE} WHERE {HA} "
       f"AND MetricName IN ('hass_climate_mode', 'hass_climate_preset_mode') AND {ENT} = '{WISER}' AND Value = 1 AND {LATEST}",
       "none", 12, y, desc="HVAC mode, and the preset when one such as a boost is active")
b.stat("Heating on", f"SELECT avgIf(Value, Attributes['action'] = 'heating') FROM {TABLE} WHERE {HA} AND {ACTION} AND $__timeFilter(TimeUnix)",
       "percentunit", 16, y, decimals=0, desc="Share of the time range the thermostat was calling for heat")
b.stat("Thermostat battery", latest_one("hass_sensor_battery_percent", f"{ENT} = 'sensor.wiser_roomstat_lounge_battery'"), "percent", 20, y,
       thresholds=colour_steps((None, "red"), (10, "orange"), (30, "green")))
y += 4
b.ts("Lounge: temperature and target",
     union(series("hass_climate_current_temperature_celsius", f"{ENT} = '{WISER}'", "'Temperature'"),
           series("hass_climate_target_temperature_celsius", f"{ENT} = '{WISER}'", "'Target'", "max")),
     "celsius", 0, y, w=16, legend_calcs=("mean", "min", "max"), interval="5m", decimals=1,
     overrides=[{"matcher": {"id": "byName", "options": "Target"}, "properties": [
         {"id": "custom.lineInterpolation", "value": "stepAfter"}, {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}]}])
no_min("Lounge: temperature and target")
b.panels.append({
    "id": b.nid(), "type": "state-timeline", "title": "Heating state", "datasource": DS, "interval": "5m",
    "gridPos": {"x": 16, "y": y, "w": 8, "h": 8},
    "targets": [target(f"SELECT $__timeInterval(TimeUnix) AS t, argMax(Attributes['action'], TimeUnix) AS state FROM {TABLE} "
                       f"WHERE {HA} AND {ACTION} AND Value = 1 AND $__timeFilter(TimeUnix) GROUP BY t ORDER BY t", 1)],
    "fieldConfig": {"defaults": {"color": {"mode": "thresholds"}, "displayName": "Lounge",
                                 "mappings": [{"type": "value", "options": {
                                     "heating": {"color": "orange", "text": "Heating"}, "preheating": {"color": "yellow", "text": "Preheating"},
                                     "idle": {"color": "blue", "text": "Idle"}, "off": {"color": "text", "text": "Off"}}}]}, "overrides": []},
    "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8, "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"}}})
y += 8

b.row("Fridge and freezer", y); y += 1
FRIDGE_IN = ", ".join(f"'{e}'" for e in FRIDGE)
FRIDGE_NAME = "multiIf(" + ", ".join(f"{ENT} = '{e}', '{n}'" for e, n in FRIDGE.items()) + ", '')"
b.stat("Fridge", latest_one(TEMP, f"{ENT} = 'sensor.refrigerator_fridge_temperature'"), "celsius", 0, y, w=6, decimals=0,
       thresholds=colour_steps((None, "blue"), (1, "green"), (5, "orange"), (8, "red")), desc="Food is safest at 5°C or below")
b.stat("Freezer", latest_one(TEMP, f"{ENT} = 'sensor.refrigerator_freezer_temperature'"), "celsius", 0, y + 4, w=6, decimals=0,
       thresholds=colour_steps((None, "green"), (-15, "orange"), (-12, "red")), desc="Should stay at -18°C or below")
b.ts("Fridge and freezer temperature", series(TEMP, f"{ENT} IN ({FRIDGE_IN})", FRIDGE_NAME), "celsius", 6, y, w=18,
     legend_calcs=("mean", "min", "max"), interval="5m", decimals=0)
no_min("Fridge and freezer temperature")

write(dashboard("climate-clickhouse", "Home / Climate",
                "Room temperature and humidity, heating, and fridge and freezer from Home Assistant, stored in ClickHouse",
                ["home-assistant", "climate", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
