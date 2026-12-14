"""Generates the home energy dashboard from Home Assistant sensors (Glow smart meter, smart plugs, heating)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
ENT = "Attributes['entity']"
NAME = "Attributes['friendly_name']"
E = "sensor.glow_ihd_smart_meter_electricity_"
G = "sensor.glow_ihd_smart_meter_gas_"
TZ = "'Europe/London'"
# Glow updates gas every 30 minutes, so finer buckets would show gaps and spikes
METER_INTERVAL = "30m"
DEVICES = {  # energy sensor -> device name
    "sensor.refrigerator_energy": "Fridge",
    "sensor.washing_machine_energy": "Washing machine",
    "sensor.logitech_z906_today_s_consumption": "Logitech Z906",
    "sensor.bambu_lab_p1s_plug_today_s_consumption": "Bambu Lab P1S",
}
DEVICE_IN = ", ".join(f"'{e}'" for e in DEVICES)
DEVICE_NAME = "multiIf(" + ", ".join(f"{ENT} = '{e}', '{n}'" for e, n in DEVICES.items()) + ", '')"
FUEL = f"if({ENT} LIKE '%gas%', 'Gas', 'Electricity')"
GBP = "currencyGBP"

def latest(cols):
    """Latest value of several entities as columns: cols maps column name -> (metric, entity)."""
    sel = ", ".join(f"argMaxIf(Value, TimeUnix, MetricName = '{m}' AND {ENT} = '{e}') AS {c}" for c, (m, e) in cols.items())
    ents = ", ".join(sorted({f"'{e}'" for _, e in cols.values()}))
    return (f"SELECT {sel} FROM {TABLE} WHERE {HA} AND {ENT} IN ({ents}) "
            f"AND TimeUnix BETWEEN $__toTime - INTERVAL 10 MINUTE AND $__toTime")

TODAY = {
    "e_kwh": ("hass_sensor_energy_kwh", E + "import_today"), "e_rate": ("hass_sensor_monetary_gbp_per_kwh", E + "import_unit_rate"),
    "e_sc": ("hass_sensor_monetary_gbp", E + "import_standing_charge"),
    "g_kwh": ("hass_sensor_energy_kwh", G + "import_today"), "g_rate": ("hass_sensor_monetary_gbp_per_kwh", G + "import_unit_rate"),
    "g_sc": ("hass_sensor_monetary_gbp", G + "import_standing_charge"),
}
MONTH = {**TODAY, "e_month": ("hass_sensor_energy_kwh", E + "import_this_month"), "g_month": ("hass_sensor_energy_kwh", G + "import_this_month")}

def meter_delta(metric_entities, label_expr):
    """Per-interval increase of cumulative meters, as (t, g, d)."""
    ents = ", ".join(f"'{e}'" for e in metric_entities)
    return (f"SELECT t, g, if(v >= pv, v - pv, v) AS d FROM (SELECT t, g, v, lagInFrame(v) OVER w AS pv, lagInFrame(t) OVER w AS pt "
            f"FROM (SELECT $__timeInterval(TimeUnix) AS t, {label_expr} AS g, {ENT} AS e, max(Value) AS v FROM {TABLE} "
            f"WHERE {HA} AND MetricName = 'hass_sensor_energy_kwh' AND {ENT} IN ({ents}) AND $__timeFilter(TimeUnix) GROUP BY t, g, e) "
            f"WINDOW w AS (PARTITION BY e ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) WHERE pt > toDateTime(0)")

def rates_by_fuel(time_expr="$__timeInterval(TimeUnix)"):
    return (f"SELECT {time_expr} AS t, {FUEL} AS g, avg(Value) AS rate FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_monetary_gbp_per_kwh' "
            f"AND {ENT} IN ('{E}import_unit_rate', '{G}import_unit_rate') AND $__timeFilter(TimeUnix) GROUP BY t, g")

def total_steps(entity_cond, extra_cols=""):
    """Total increase per entity over the time range, summing positive steps so daily resets don't subtract."""
    return (f"SELECT e, sum(if(v >= pv, v - pv, v)) AS kwh FROM (SELECT {ENT} AS e, Value AS v, lagInFrame(Value) OVER w AS pv, "
            f"lagInFrame(TimeUnix) OVER w AS pt FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_energy_kwh' AND {entity_cond} "
            f"AND $__timeFilter(TimeUnix) WINDOW w AS (PARTITION BY e ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)) "
            f"WHERE pt > toDateTime(0) GROUP BY e")

def money(steps=None):
    return {"mode": "absolute", "steps": steps or [{"color": "text", "value": None}]}

b = Builder()
y = 0
b.row("Today", y); y += 1
b.stat("Power now",
       f"SELECT $__timeInterval(TimeUnix) AS t, 'power' AS g, avg(Value) * 1000 AS value FROM {TABLE} WHERE {HA} "
       f"AND MetricName = 'hass_sensor_power_kw' AND {ENT} = '{E}power' AND $__timeFilter(TimeUnix) GROUP BY t ORDER BY t",
       "watt", 0, y, fmt=0, decimals=0, desc="Whole-house electricity draw from the smart meter",
       thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 2000}, {"color": "red", "value": 5000}]})
b.stat("Electricity today", f"SELECT e_kwh FROM ({latest(TODAY)})", "kwatth", 4, y, decimals=1)
b.stat("Electricity cost today", f"SELECT e_kwh * e_rate + e_sc FROM ({latest(TODAY)})", GBP, 8, y, decimals=2,
       desc="Today's import at the current unit rate, plus the daily standing charge")
b.stat("Gas today", f"SELECT g_kwh FROM ({latest(TODAY)})", "kwatth", 12, y, decimals=1)
b.stat("Gas cost today", f"SELECT g_kwh * g_rate + g_sc FROM ({latest(TODAY)})", GBP, 16, y, decimals=2,
       desc="Today's import at the current unit rate, plus the daily standing charge")
b.stat("Total cost today", f"SELECT e_kwh * e_rate + e_sc + g_kwh * g_rate + g_sc FROM ({latest(TODAY)})", GBP, 20, y, decimals=2,
       thresholds={"mode": "absolute", "steps": [{"color": "blue", "value": None}]})
y += 4
b.stat("Month to date (estimate)",
       f"SELECT e_month * e_rate + g_month * g_rate + (e_sc + g_sc) * toDayOfMonth(toTimeZone($__toTime, {TZ})) FROM ({latest(MONTH)})",
       GBP, 0, y, w=6, decimals=2,
       desc="This month's import at today's unit rates, plus a standing charge for each day so far. Rate changes during the month aren't reflected")
b.stat("Electricity this month", f"SELECT e_month FROM ({latest(MONTH)})", "kwatth", 6, y, w=6, decimals=0)
b.stat("Gas this month", f"SELECT g_month FROM ({latest(MONTH)})", "kwatth", 12, y, w=6, decimals=0)
b.table("Tariff",
        f"SELECT fuel, unit_rate, standing_charge FROM (SELECT 'Electricity' AS fuel, e_rate AS unit_rate, e_sc AS standing_charge FROM ({latest(TODAY)}) "
        f"UNION ALL SELECT 'Gas', g_rate, g_sc FROM ({latest(TODAY)})) ORDER BY fuel",
        18, y, w=6, h=4, overrides=[
            {"matcher": {"id": "byName", "options": "unit_rate"}, "properties": [{"id": "unit", "value": GBP}, {"id": "decimals", "value": 4}, {"id": "displayName", "value": "£ per kWh"}]},
            {"matcher": {"id": "byName", "options": "standing_charge"}, "properties": [{"id": "unit", "value": GBP}, {"id": "decimals", "value": 4}, {"id": "displayName", "value": "standing per day"}]}])
y += 4

b.row("Over time", y); y += 1
b.ts("Power: devices and rest of house",
     union(
         f"SELECT $__timeInterval(TimeUnix) AS t, replaceRegexpOne({NAME}, ' (Power|Plug Current consumption|Current consumption)$', '') AS g, "
         f"avg(Value) AS value FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_power_w' "
         f"AND $__timeFilter(TimeUnix) GROUP BY t, g",
         f"SELECT t, 'Rest of house' AS g, greatest(house - devices, 0) AS value FROM "
         f"(SELECT $__timeInterval(TimeUnix) AS t, avg(Value) * 1000 AS house FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_power_kw' "
         f"AND {ENT} = '{E}power' AND $__timeFilter(TimeUnix) GROUP BY t) AS h INNER JOIN "
         f"(SELECT t, sum(v) AS devices FROM (SELECT $__timeInterval(TimeUnix) AS t, {ENT} AS e, avg(Value) AS v FROM {TABLE} WHERE {HA} "
         f"AND MetricName = 'hass_sensor_power_w' AND $__timeFilter(TimeUnix) GROUP BY t, e) GROUP BY t) AS d USING (t)"),
     "watt", 0, y, w=24, stack=True, desc="Smart plugs separately, and the meter's total minus those plugs as the rest of the house")
y += 8
b.ts("Energy per interval",
     f"SELECT t, g, sum(d) AS value FROM ({meter_delta([E + 'import', G + 'import'], FUEL)}) GROUP BY t, g ORDER BY t",
     "kwatth", 0, y, bars=True, legend_calcs=("sum",), interval=METER_INTERVAL)
b.ts("Cost per interval",
     f"SELECT t, g, sum(d * rate) AS value FROM ({meter_delta([E + 'import', G + 'import'], FUEL)}) AS u "
     f"INNER JOIN ({rates_by_fuel()}) AS r USING (t, g) GROUP BY t, g ORDER BY t",
     GBP, 12, y, bars=True, legend_calcs=("sum",), interval=METER_INTERVAL, decimals=2,
     desc="Unit cost only. Standing charges are in the daily view")
y += 8
day = f"toDateTime(toStartOfDay(TimeUnix, {TZ}))"
b.ts("Energy by day",
     f"SELECT {day} AS t, {FUEL} AS g, max(Value) AS value FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_energy_kwh' "
     f"AND {ENT} IN ('{E}import_today', '{G}import_today') AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "kwatth", 0, y, bars=True, legend_calcs=("mean", "sum"), interval="1d",
     desc="From the meter's daily totals. The current day is still in progress")
b.ts("Cost by day",
     f"SELECT t, g, kwh * rate + sc AS value FROM (SELECT {day} AS t, {FUEL} AS g, "
     f"maxIf(Value, MetricName = 'hass_sensor_energy_kwh') AS kwh, avgIf(Value, MetricName = 'hass_sensor_monetary_gbp_per_kwh') AS rate, "
     f"avgIf(Value, MetricName = 'hass_sensor_monetary_gbp') AS sc FROM {TABLE} WHERE {HA} AND $__timeFilter(TimeUnix) AND "
     f"{ENT} IN ('{E}import_today', '{E}import_unit_rate', '{E}import_standing_charge', '{G}import_today', '{G}import_unit_rate', '{G}import_standing_charge') "
     f"GROUP BY t, g) ORDER BY t",
     GBP, 12, y, bars=True, legend_calcs=("mean", "sum"), interval="1d", decimals=2, desc="Unit cost plus the standing charge for each day")
y += 8

b.row("Devices", y); y += 1
b.table("Energy by device",
        f"WITH totals AS ({total_steps(f'{ENT} IN ({DEVICE_IN}, ' + chr(39) + E + 'import' + chr(39) + ')')}), "
        f"rate AS (SELECT avg(Value) AS r FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_monetary_gbp_per_kwh' AND {ENT} = '{E}import_unit_rate' AND $__timeFilter(TimeUnix)) "
        f"SELECT device, kwh, kwh * (SELECT r FROM rate) AS cost, kwh / nullIf((SELECT kwh FROM totals WHERE e = '{E}import'), 0) AS share FROM ("
        f"SELECT {DEVICE_NAME.replace(ENT, 'e')} AS device, kwh FROM totals WHERE e != '{E}import' "
        f"UNION ALL SELECT 'Everything else', greatest((SELECT kwh FROM totals WHERE e = '{E}import') - (SELECT sum(kwh) FROM totals WHERE e != '{E}import'), 0)) "
        f"ORDER BY kwh DESC",
        0, y, w=10, h=8, desc="Electricity in the time range per smart plug, and the rest of the meter's total. Cost uses the average unit rate in the range",
        overrides=[{"matcher": {"id": "byName", "options": "kwh"}, "properties": [{"id": "unit", "value": "kwatth"}, {"id": "decimals", "value": 2}, {"id": "displayName", "value": "energy"}]},
                   {"matcher": {"id": "byName", "options": "cost"}, "properties": [{"id": "unit", "value": GBP}, {"id": "decimals", "value": 2}]},
                   {"matcher": {"id": "byName", "options": "share"}, "properties": [{"id": "unit", "value": "percentunit"},
                       {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "min", "value": 0}, {"id": "max", "value": 1}]}],
        sort=[{"displayName": "energy", "desc": True}])
b.ts("Device energy per interval",
     f"SELECT t, g, sum(d) AS value FROM ({meter_delta(list(DEVICES), DEVICE_NAME)}) GROUP BY t, g ORDER BY t",
     "kwatth", 10, y, w=14, bars=True, legend_calcs=("sum",), interval=METER_INTERVAL, decimals=3)
y += 8

b.row("Heating", y); y += 1
THERMO = f"{ENT} LIKE 'sensor.%_thermometer_temperature'"
HEATING = f"MetricName = 'hass_climate_action' AND {ENT} = 'climate.wiser_lounge' AND Attributes['action'] = 'heating'"
b.ts("Gas use and indoor temperature",
     union(f"SELECT t, 'Gas' AS g, sum(d) AS value FROM ({meter_delta([G + 'import'], chr(39) + 'Gas' + chr(39))}) GROUP BY t, g",
           f"SELECT $__timeInterval(TimeUnix) AS t, 'Average indoor temperature' AS g, avg(Value) AS value FROM {TABLE} WHERE {HA} "
           f"AND MetricName = 'hass_sensor_temperature_celsius' AND {THERMO} AND $__timeFilter(TimeUnix) GROUP BY t"),
     "kwatth", 0, y, w=16, interval=METER_INTERVAL, legend_calcs=("mean", "max"),
     overrides=[{"matcher": {"id": "byRegexp", "options": ".*temperature.*"}, "properties": [
         {"id": "unit", "value": "celsius"}, {"id": "custom.axisPlacement", "value": "right"}, {"id": "custom.drawStyle", "value": "line"},
         {"id": "min", "value": None}]},
                {"matcher": {"id": "byName", "options": "Gas"}, "properties": [{"id": "custom.drawStyle", "value": "bars"}, {"id": "custom.fillOpacity", "value": 80}]}])
b.stat("Heating now", f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND {HEATING} AND {LATEST}", "none", 16, y, w=4,
       mappings=[{"type": "value", "options": {"1": {"text": "On", "color": "orange"}, "0": {"text": "Off", "color": "blue"}}}])
b.stat("Heating on", f"SELECT avg(Value) FROM {TABLE} WHERE {HA} AND {HEATING} AND $__timeFilter(TimeUnix)", "percentunit", 20, y, w=4,
       decimals=0, desc="Share of the time range the lounge thermostat was calling for heat")
b.stat("Average indoor temperature",
       f"SELECT avg(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_temperature_celsius' "
       f"AND {THERMO} AND {LATEST} GROUP BY {ENT})", "celsius", 16, y + 4, w=8, decimals=1)
y += 8
b.ts("Room temperatures",
     f"SELECT $__timeInterval(TimeUnix) AS t, replaceOne({NAME}, ' Thermometer Temperature', '') AS g, avg(Value) AS value FROM {TABLE} "
     f"WHERE {HA} AND MetricName = 'hass_sensor_temperature_celsius' AND {THERMO} AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "celsius", 0, y, w=24, legend_calcs=("mean", "min", "max"), interval="5m", decimals=1)
for p in b.panels:  # temperatures shouldn't be pinned to a zero minimum
    if p["title"] == "Room temperatures":
        p["fieldConfig"]["defaults"].pop("min")

write(dashboard("energy-clickhouse", "Home / Energy", "Electricity, gas, devices and heating from Home Assistant, stored in ClickHouse",
                ["home-assistant", "energy", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
