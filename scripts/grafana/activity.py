"""Generates the home activity dashboard: people, room occupancy, lights and automations from Home Assistant."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
ENT = "Attributes['entity']"
NAME = "Attributes['friendly_name']"
# Per-room occupancy sensors. The presence sensors' zone and target sensors are too fine-grained to read here
OCCUPANCY = f"MetricName = 'hass_binary_sensor_state' AND match({ENT}, '^binary_sensor\\\\.[a-z_]+_(occupancy|motion_group)$')"
# Real lights only, not indicator LEDs or the printer's chamber light
LIGHTS = f"MetricName = 'hass_light_brightness_percent' AND {ENT} NOT LIKE '%_led' AND {ENT} NOT LIKE '%bambu%' AND {ENT} NOT LIKE '%_group'"
AUTOMATIONS = "MetricName = 'hass_automation_triggered_count_total'"

def on_off_timeline(title, cond, label, value_expr, y, h, desc="", on_text="on", colour="green"):
    timeline_panel(b, title,
                   f"SELECT $__timeInterval(TimeUnix) AS t, {label} AS g, if({value_expr}, 1, 0) AS value FROM {TABLE} WHERE {HA} AND {cond} "
                   f"AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t",
                   0, y, h=h, interval="2m", desc=desc,
                   mappings=[{"type": "value", "options": {"1": {"text": on_text, "color": colour}, "0": {"text": "", "color": "transparent"}}}])

b = Builder()
y = 0
b.row("Now", y); y += 1
b.table("People",
        f"SELECT any({NAME}) AS person, argMax(Value, TimeUnix) AS home FROM {TABLE} WHERE {HA} AND MetricName = 'hass_person_state' AND {LATEST} "
        f"GROUP BY {ENT} ORDER BY person", 0, y, w=6, h=5,
        overrides=[{"matcher": {"id": "byName", "options": "home"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "color-background"}}, {"id": "displayName", "value": "status"},
            {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "Home", "color": "green"}, "0": {"text": "Away", "color": "blue"}}}]}]}])
b.stat("Rooms occupied",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND {OCCUPANCY} AND {LATEST} GROUP BY {ENT})", "none", 6, y, w=6, h=5)
b.stat("Lights on",
       f"SELECT countIf(v > 0) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND {LIGHTS} AND {LATEST} GROUP BY {ENT})", "none", 12, y, w=6, h=5,
       thresholds={"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": "yellow", "value": 1}]})
b.stat("Automations run", f"SELECT sum(d) FROM ({range_steps(AUTOMATIONS, HA)})", "none", 18, y, w=6, h=5, desc="Automation triggers in the time range")
y += 5

b.row("Timelines", y); y += 1
on_off_timeline("At home", "MetricName = 'hass_person_state'", NAME, "max(Value) > 0", y, 4, on_text="home")
y += 4
on_off_timeline("Room occupancy", OCCUPANCY,
                f"replaceRegexpOne({NAME}, ' (Motion Sensor Occupancy|Occupancy|Motion Group)$', '')", "max(Value) > 0", y, 7,
                desc="From each room's motion and presence sensors", on_text="occupied", colour="orange")
y += 7
on_off_timeline("Lights", LIGHTS, NAME, "max(Value) > 0", y, 8, on_text="on", colour="yellow")
y += 8

b.row("Automations", y); y += 1
b.ts("Automation runs",
     f"SELECT t, g, sum(r) AS value FROM ({deltas(AUTOMATIONS, NAME, HA, False)}) GROUP BY t, g ORDER BY t",
     "none", 0, y, w=16, bars=True, legend_calcs=("sum",), interval="15m")
b.table("Runs by automation",
        f"SELECT aa['friendly_name'] AS automation, sum(d) AS runs FROM ({range_steps(AUTOMATIONS, HA)}) GROUP BY automation HAVING runs > 0 ORDER BY runs DESC",
        16, y, w=8, h=8)

write(dashboard("home-activity-clickhouse", "Home / Activity", "Who's home, room occupancy, lights and automations from Home Assistant, stored in ClickHouse",
                ["home-assistant", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
