"""Generates the Home Assistant health dashboard: entity availability, updates, backups, device batteries and the HA process."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
ENT = "Attributes['entity']"
NAME = "Attributes['friendly_name']"
AVAIL = f"SELECT {ENT} AS e, any({NAME}) AS name, any(Attributes['domain']) AS domain, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND MetricName = 'hass_entity_available' AND {LATEST} GROUP BY e"
DAY = 86400

def ts_entity(entity):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND MetricName = 'hass_sensor_timestamp_seconds' AND {ENT} = '{entity}' AND {LATEST}"

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

AGE = steps((None, "green"), (2 * DAY, "orange"), (7 * DAY, "red"))

b = Builder()
y = 0
b.row("Overview", y); y += 1
b.stat("Last successful backup", f"SELECT toUnixTimestamp($__toTime) - ({ts_entity('sensor.backup_last_successful_automatic_backup')})", "s", 0, y,
       thresholds=AGE, desc="Time since the last automatic backup that completed")
b.stat("Last backup attempt", f"SELECT toUnixTimestamp($__toTime) - ({ts_entity('sensor.backup_last_attempted_automatic_backup')})", "s", 4, y,
       thresholds=AGE, desc="If this is more recent than the last successful backup, the latest attempt failed")
b.stat("Next backup", f"SELECT ({ts_entity('sensor.backup_next_scheduled_automatic_backup')}) - toUnixTimestamp($__toTime)", "s", 8, y)
b.stat("Pending updates",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND MetricName = 'hass_update_state' AND {LATEST} GROUP BY {ENT})",
       "none", 12, y, thresholds=steps((None, "green"), (1, "orange")))
b.stat("Unavailable entities", f"SELECT countIf(v = 0) FROM ({AVAIL})", "none", 16, y, thresholds=steps((None, "green"), (1, "orange")),
       desc="Entities whose device or integration isn't responding. Devices that are switched off count too")
b.stat("Home Assistant memory",
       f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {HA} AND MetricName = 'process_resident_memory_bytes' AND {LATEST}", "bytes", 20, y)
y += 4

b.row("Entities", y); y += 1
b.table("Unavailable by domain",
        f"SELECT domain, countIf(v = 0) AS unavailable, count() AS total, unavailable / total AS share FROM ({AVAIL}) GROUP BY domain HAVING unavailable > 0 ORDER BY unavailable DESC",
        0, y, w=8, h=10, overrides=[{"matcher": {"id": "byName", "options": "share"}, "properties": [
            {"id": "unit", "value": "percentunit"}, {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "min", "value": 0}, {"id": "max", "value": 1}]}])
b.table("Unavailable entities",
        f"SELECT name, e AS entity, domain FROM ({AVAIL}) WHERE v = 0 ORDER BY domain, name LIMIT 500", 8, y, w=16, h=10)
y += 10
b.ts("State changes by domain",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(chr(39).join(['MetricName = ', 'hass_state_change_total', '']), 'Attributes[' + chr(39) + 'domain' + chr(39) + ']', HA, False)}) GROUP BY t, g ORDER BY t",
     "short", 0, y, w=14, stack=True, interval="15m", legend_calcs=("sum",))
b.table("Busiest entities",
        f"SELECT aa['friendly_name'] AS name, aa['entity'] AS entity, sum(d) AS changes FROM ({range_steps(chr(39).join(['MetricName = ', 'hass_state_change_total', '']), HA)}) "
        f"GROUP BY name, entity ORDER BY changes DESC LIMIT 20", 14, y, w=10, h=8, desc="State changes in the time range. Very chatty entities bloat the recorder database")
y += 8

b.row("Updates", y); y += 1
b.table("Pending updates",
        f"SELECT any({NAME}) AS name, {ENT} AS entity FROM {TABLE} WHERE {HA} AND MetricName = 'hass_update_state' AND {LATEST} GROUP BY entity "
        f"HAVING argMax(Value, TimeUnix) = 1 ORDER BY name", 0, y, w=24, h=6)
for p in b.panels:
    if p["title"] == "Pending updates" and p["type"] == "table":
        p["fieldConfig"]["defaults"]["noValue"] = "Everything is up to date"
y += 6

b.row("Device batteries", y); y += 1
# Device sensors end in _battery; phones and laptops (mobile app, _battery_level) recharge daily and are left out
BATTERY = f"{HA} AND MetricName = 'hass_sensor_battery_percent' AND endsWith({ENT}, '_battery')"
BATTERY_NAME = f"replaceRegexpOne({NAME}, ' Battery$', '')"
LATEST_BATTERY = f"SELECT {ENT} AS e, any({BATTERY_NAME}) AS device, argMax(Value, TimeUnix) AS level FROM {TABLE} WHERE {BATTERY} AND {LATEST} GROUP BY e"
b.stat("Devices", f"SELECT count() FROM ({LATEST_BATTERY})", "none", 0, y, w=4)
b.stat("Low (under 30%)", f"SELECT countIf(level < 30 AND level >= 10) FROM ({LATEST_BATTERY})", "none", 0, y + 4, w=4,
       thresholds=steps((None, "green"), (1, "orange")))
b.stat("Critical (under 10%)", f"SELECT countIf(level < 10) FROM ({LATEST_BATTERY})", "none", 0, y + 8, w=4, thresholds=red_above(1))
b.table("Battery levels", f"SELECT device, level FROM ({LATEST_BATTERY}) ORDER BY level", 4, y, w=8, h=12, desc="Lowest first",
        overrides=[{"matcher": {"id": "byName", "options": "level"}, "properties": [
            {"id": "unit", "value": "percent"}, {"id": "min", "value": 0}, {"id": "max", "value": 100},
            {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}},
            {"id": "thresholds", "value": steps((None, "red"), (10, "orange"), (30, "green"))}]}])
b.ts("Battery history",
     f"SELECT $__timeInterval(TimeUnix) AS t, {BATTERY_NAME} AS g, min(Value) AS value FROM {TABLE} WHERE {BATTERY} AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
     "percent", 12, y, w=12, h=12, legend_calcs=("lastNotNull", "min"), interval="15m", decimals=0)
for p in b.panels:
    if p["title"] == "Battery history":
        p["fieldConfig"]["defaults"]["max"] = 100
        p["options"]["legend"]["sortBy"] = "Last *"
        p["options"]["legend"]["sortDesc"] = False

write(dashboard("ha-health-clickhouse", "Home / Home Assistant health", "Backups, updates, entity availability and device batteries from Home Assistant, stored in ClickHouse",
                ["home-assistant", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
