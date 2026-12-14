"""Generates the home appliances dashboard: washing machine and dishwasher cycles, energy, water and alerts from Home Assistant."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
ENT = "Attributes['entity']"
NAME = "Attributes['friendly_name']"
TZ = "Europe/London"
PROGRESS = "sensor.kitchen_washing_machine_progress"
REMAINING, DURATION = "sensor.dishwasher_remaining_time", "sensor.dishwasher_duration"
ENERGY, WATER = "sensor.washing_machine_energy", "sensor.washing_machine_water_consumption"
RATE = "sensor.glow_ihd_smart_meter_electricity_import_unit_rate"
DOOR = "binary_sensor.dishwasher_door_is_open"
ALERTS = ("binary_sensor.dishwasher_no_salt", "binary_sensor.dishwasher_no_rinse_aid", "binary_sensor.dishwasher_check_the_filter",
          "binary_sensor.dishwasher_no_water", "binary_sensor.dishwasher_call_service", "binary_sensor.dishwasher_door_is_open")
# Home Assistant briefly reports every sensor as 0 when it restarts or reconnects. No reading used here is genuinely 0, so those samples are dropped
REAL = "Value > 0"

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

# Each entity also has metadata series (last updated, availability), so queries pick the value's own metric
METRIC = {PROGRESS: "hass_sensor_unit_percent", ENERGY: "hass_sensor_energy_kwh", WATER: "hass_sensor_water_l",
          RATE: "hass_sensor_monetary_gbp_per_kwh", "sensor.dishwasher_rinse_aid_level": "hass_sensor_homewhiz__dishwasher_rinse_aid_level_None"}

def latest(entity):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND {ENT} = '{entity}' AND MetricName = '{METRIC[entity]}' AND {REAL} AND {LATEST}"

# Whether each appliance was running, per minute. The washing machine's progress rests at 1% between washes; the dishwasher's
# remaining time rests at the programme's length and counts down while it runs
RUNNING = (f"SELECT toStartOfMinute(TimeUnix) AS t, if({ENT} = '{PROGRESS}', 'Washing machine', 'Dishwasher') AS g, "
           f"if(g = 'Washing machine', maxIf(Value, {ENT} = '{PROGRESS}') BETWEEN 2 AND 99, "
           f"minIf(Value, {ENT} = '{REMAINING}') < maxIf(Value, {ENT} = '{DURATION}')) AS running FROM {TABLE} "
           f"WHERE {HA} AND {ENT} IN ('{PROGRESS}', '{REMAINING}', '{DURATION}') AND MetricName IN ('hass_sensor_unit_percent', 'hass_sensor_duration_min') "
           f"AND {REAL} AND $__timeFilter(TimeUnix) GROUP BY t, g")
# Starts of runs: a running minute after one that wasn't
STARTS = (f"SELECT t, g, running AND NOT lagInFrame(running, 1, 0) OVER (PARTITION BY g ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS start "
          f"FROM ({RUNNING})")

def increase(entity, bucket=None):
    """Rise of a lifetime counter over the time range, or per bucket"""
    grp = f"{bucket} AS t, " if bucket else ""
    return (f"SELECT {grp}sum(greatest(Value - pv, 0)) AS v FROM (SELECT TimeUnix, Value, lagInFrame(Value) OVER (ORDER BY TimeUnix "
            f"ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS pv, lagInFrame(TimeUnix) OVER (ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS pt "
            f"FROM {TABLE} WHERE {HA} AND {ENT} = '{entity}' AND MetricName = '{METRIC[entity]}' AND {REAL} AND $__timeFilter(TimeUnix)) WHERE pt > toDateTime(0)"
            + (" GROUP BY t ORDER BY t" if bucket else ""))

def count_starts(app):
    return f"SELECT countIf(start) FROM ({STARTS}) WHERE g = '{app}'"

def hours_running(app):
    return f"SELECT countIf(running) / 60 FROM ({RUNNING}) WHERE g = '{app}'"

IDLE = [{"type": "value", "options": {"1": {"text": "Idle", "color": "text"}, "-1": {"text": "Idle", "color": "text"}}}]
DAY = f"toStartOfDay(TimeUnix, '{TZ}')"

b = Builder()
y = 0
b.row("Now", y); y += 1
b.stat("Washing machine", latest(PROGRESS), "percent", 0, y, mappings=IDLE, thresholds=steps((None, "blue")), desc="Progress through the current wash")
b.stat("Dishwasher",
       f"SELECT if(r < d, r * 60, -1) FROM (SELECT argMaxIf(Value, TimeUnix, {ENT} = '{REMAINING}') AS r, argMaxIf(Value, TimeUnix, {ENT} = '{DURATION}') AS d "
       f"FROM {TABLE} WHERE {HA} AND {ENT} IN ('{REMAINING}', '{DURATION}') AND MetricName = 'hass_sensor_duration_min' AND {REAL} AND {LATEST})",
       "s", 4, y, mappings=IDLE, thresholds=steps((None, "blue")), desc="Time left on the current run")
b.stat("Washes", count_starts("Washing machine"), "none", 8, y, desc="Washes started in the time range")
b.stat("Dishwasher runs", count_starts("Dishwasher"), "none", 12, y, desc="Dishwasher runs started in the time range")
b.stat("Rinse aid level", latest("sensor.dishwasher_rinse_aid_level"), "none", 16, y, desc="The dishwasher's rinse aid dosing setting, as it reports it")
b.stat("Active alerts",
       f"SELECT countIf(v = 1) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND MetricName = 'hass_binary_sensor_state' "
       f"AND {ENT} IN ({', '.join(repr(a) for a in ALERTS if a != DOOR)}) AND {LATEST} GROUP BY {ENT})", "none", 20, y,
       thresholds=red_above(1), desc="Salt, rinse aid, water, filter and service warnings")
y += 4
timeline_panel(b, "Running", f"SELECT t, g, toUInt8(running) AS value FROM ({RUNNING}) ORDER BY t", 0, y, h=4, interval="1m",
               mappings=[{"type": "value", "options": {"1": {"text": "running", "color": "green"}, "0": {"text": "", "color": "transparent"}}}])
y += 4

b.row("Washing machine", y); y += 1
b.stat("Energy", increase(ENERGY), "kwatth", 0, y, decimals=1, desc="Used in the time range, as the machine reports it in 0.1 kWh steps")
b.stat("Cost", f"SELECT ({increase(ENERGY)}) * ({latest(RATE)})", "currencyGBP", 4, y, decimals=2,
       desc="Energy in the time range at the current electricity unit rate")
b.stat("Water", increase(WATER), "litre", 8, y, decimals=0)
b.stat("Energy per wash", f"SELECT ({increase(ENERGY)}) / nullIf(({count_starts('Washing machine')}), 0)", "kwatth", 12, y, decimals=2)
b.stat("Water per wash", f"SELECT ({increase(WATER)}) / nullIf(({count_starts('Washing machine')}), 0)", "litre", 16, y, decimals=0)
b.stat("Time running", hours_running("Washing machine"), "h", 20, y, decimals=1)
y += 4
b.ts("Energy per day", f"SELECT t, 'energy' AS g, v AS value FROM ({increase(ENERGY, DAY)})", "kwatth", 0, y, w=12, bars=True,
     legend_calcs=("sum", "mean"), interval="1d", decimals=1)
b.ts("Water per day", f"SELECT t, 'water' AS g, v AS value FROM ({increase(WATER, DAY)})", "litre", 12, y, w=12, bars=True,
     legend_calcs=("sum", "mean"), interval="1d", decimals=0)
y += 8

b.row("Dishwasher", y); y += 1
b.stat("Time running", hours_running("Dishwasher"), "h", 0, y, w=6, decimals=1)
b.stat("Average run", f"SELECT ({hours_running('Dishwasher')}) * 3600 / nullIf(({count_starts('Dishwasher')}), 0)", "s", 0, y + 4, w=6)
b.stat("Door openings",
       f"SELECT countIf(Value = 1 AND pv = 0) FROM (SELECT Value, lagInFrame(Value) OVER (ORDER BY TimeUnix ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS pv "
       f"FROM {TABLE} WHERE {HA} AND {ENT} = '{DOOR}' AND MetricName = 'hass_binary_sensor_state' AND $__timeFilter(TimeUnix))", "none", 6, y, w=6, h=8,
       desc="Times the door was opened in the time range")
b.table("Appliance alerts",
        f"SELECT any({NAME}) AS alert, argMax(Value, TimeUnix) AS active FROM {TABLE} WHERE {HA} AND MetricName = 'hass_binary_sensor_state' "
        f"AND {ENT} IN ({', '.join(repr(a) for a in (*ALERTS, 'binary_sensor.refrigerator_fridge_door', 'binary_sensor.refrigerator_freezer_door'))}) "
        f"AND {LATEST} GROUP BY {ENT} ORDER BY active DESC, alert",
        12, y, w=12, h=8, overrides=[{"matcher": {"id": "byName", "options": "active"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "color-background"}},
            {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "yes", "color": "orange"}, "0": {"text": "no", "color": "transparent"}}}]}]}])

write(dashboard("home-appliances-clickhouse", "Home / Appliances",
                "Washing machine and dishwasher runs, energy, water and alerts from Home Assistant, stored in ClickHouse",
                ["home-assistant", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
