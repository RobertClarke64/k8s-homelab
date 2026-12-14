"""Generates the home rooms-by-time-of-day dashboard: when rooms are occupied and lights are on, by hour and weekday, from Home Assistant."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

HA = "ServiceName = 'homeassistant'"
ENT = "Attributes['entity']"
NAME = "Attributes['friendly_name']"
TZ = "Europe/London"
# Same sensors and lights as the activity dashboard
OCCUPANCY = f"MetricName = 'hass_binary_sensor_state' AND match({ENT}, '^binary_sensor\\\\.[a-z_]+_(occupancy|motion_group)$')"
LIGHTS = f"MetricName = 'hass_light_brightness_percent' AND {ENT} NOT LIKE '%_led' AND {ENT} NOT LIKE '%bambu%' AND {ENT} NOT LIKE '%_group'"
ROOM = f"replaceRegexpOne({NAME}, ' (Motion Sensor Occupancy|Occupancy|Motion Group)$', '')"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

def by_period(cond, label, on, cols, bucket):
    """Share of samples that were on, per entity and hour or weekday. Home Assistant is sampled evenly, so this is the share of time."""
    picks = ", ".join(f"if(countIf({bucket} = {i}) = 0, NULL, avgIf({on}, {bucket} = {i})) AS `{c}`" for i, c in cols)
    return (f"SELECT {label} AS name, {picks} FROM {TABLE} WHERE {HA} AND {cond} AND $__timeFilter(TimeUnix) "
            f"GROUP BY name HAVING max({on}) > 0 ORDER BY name")

HEAT = [{"id": "unit", "value": "percentunit"}, {"id": "decimals", "value": 0}, {"id": "min", "value": 0}, {"id": "max", "value": 1},
        {"id": "color", "value": {"mode": "continuous-BlYlRd"}},
        {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "gradient"}}, {"id": "custom.width", "value": 52}]

def heat_table(title, sql, x, y, w, h, cols, desc):
    b.table(title, sql, x, y, w=w, h=h, desc=desc,
            overrides=[{"matcher": {"id": "byName", "options": c}, "properties": HEAT} for _, c in cols])

def per_day(title, cond, label, on, x, y, desc):
    # Share of samples on, times the part of the day that has samples, so days with gaps or partial history aren't scaled up to 24 hours
    b.ts(title, f"SELECT toStartOfDay(TimeUnix, '{TZ}') AS t, {label} AS g, avg({on}) * dateDiff('second', min(TimeUnix), max(TimeUnix)) / 3600 AS value "
                f"FROM {TABLE} WHERE {HA} AND {cond} "
                f"AND $__timeFilter(TimeUnix) GROUP BY t, g HAVING value > 0 ORDER BY t",
         "h", x, y, w=12, h=9, bars=True, stack=True, legend_calcs=("mean", "max"), interval="1d", desc=desc, decimals=1)

HOURS = [(h, f"{h:02d}") for h in range(24)]
WEEK = [(i + 1, d) for i, d in enumerate(DAYS)]
HOUR = f"toHour(TimeUnix, '{TZ}')"
WEEKDAY = f"toDayOfWeek(TimeUnix, 0, '{TZ}')"
OCC_ON, LIGHT_ON = "Value", "Value > 0"

b = Builder()
y = 0
b.row("Typical day", y); y += 1
heat_table("Occupancy by hour", by_period(OCCUPANCY, ROOM, OCC_ON, HOURS, HOUR), 0, y, 24, 7, HOURS,
           "Share of the time each sensor saw someone, by hour of the day in UK time, averaged over the time range")
y += 7
heat_table("Lights by hour", by_period(LIGHTS, NAME, LIGHT_ON, HOURS, HOUR), 0, y, 24, 8, HOURS,
           "Share of the time each light was on, by hour of the day in UK time, averaged over the time range")
y += 8

b.row("Typical week", y); y += 1
heat_table("Occupancy by weekday", by_period(OCCUPANCY, ROOM, OCC_ON, WEEK, WEEKDAY), 0, y, 12, 8, WEEK,
           "Share of each day the sensor saw someone. Needs a few weeks of history to show a pattern")
heat_table("Lights by weekday", by_period(LIGHTS, NAME, LIGHT_ON, WEEK, WEEKDAY), 12, y, 12, 8, WEEK,
           "Share of each day the light was on. Needs a few weeks of history to show a pattern")
y += 8

b.row("Day by day", y); y += 1
per_day("Hours occupied per day", OCCUPANCY, ROOM, OCC_ON, 0, y, "Hours each sensor saw someone, per day in UK time")
per_day("Hours lit per day", LIGHTS, NAME, LIGHT_ON, 12, y, "Hours each light was on, per day in UK time")

write(dashboard("home-rooms-clickhouse", "Home / Rooms by time of day",
                "When rooms are occupied and lights are on, by hour and weekday, from Home Assistant, stored in ClickHouse",
                ["home-assistant", "clickhouse"], [var_ds()], b.panels, time_from="now-30d"))
