"""Generates the weather and heating dashboard: Open-Meteo's weather for Hartley Wintney against indoor temperatures and heating from Home Assistant.

Only the town's coordinates are sent to Open-Meteo, never anything from the house.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

OM = {"type": "yesoreyeram-infinity-datasource", "uid": "open-meteo"}
MIXED = {"type": "datasource", "uid": "-- Mixed --"}
CH = {"type": "grafana-clickhouse-datasource", "uid": "${datasource}"}
# Hartley Wintney, from Open-Meteo's geocoding
API = "https://api.open-meteo.com/v1/forecast?latitude=51.3038&longitude=-0.9002&timeformat=unixtime"
RANGE = "&start_date=${__from:date:YYYY-MM-DD}&end_date=${__to:date:YYYY-MM-DD}"
HA = "ServiceName = 'homeassistant'"
ENT, NAME = "Attributes['entity']", "Attributes['friendly_name']"
THERMOS = f"MetricName = 'hass_sensor_temperature_celsius' AND match({ENT}, '^sensor\\\\.(.+)_thermometer_temperature$')"
ROOM = f"replaceRegexpOne({NAME}, ' Thermometer Temperature$', '')"
HEATING = "MetricName = 'hass_climate_action' AND Attributes['entity'] = 'climate.wiser_lounge' AND Attributes['action'] = 'heating'"
ROOMS = ["Lounge", "Rob Office"]

def om(url, selector, columns=None, ref="A"):
    t = {"refId": ref, "datasource": OM, "type": "json", "source": "url", "format": "table", "parser": "backend",
         "url": API + url, "url_options": {"method": "GET"}, "root_selector": selector}
    if columns:
        t["columns"] = [{"selector": s, "text": n, "type": ty} for s, n, ty in columns]
    return t

def ch(sql, fmt=0, ref="A"):
    t = target(sql, fmt)
    t["refId"] = ref
    return t

def hourly(fields, extra=""):
    """Open-Meteo hourly values as one row per hour."""
    obj = ", ".join(f'"{n}": $$.hourly.{f}[$i]' for n, f in fields)
    cols = [("time", "time", "timestamp_epoch")] + [(n, n, "number") for n, _ in fields]
    return om(f"&timezone=UTC&hourly={','.join(f for _, f in fields)}{extra}",
              f'$map(hourly.time, function($t, $i) {{ {{"time": $t * 1000, {obj}}} }})', cols)

def om_stat(title, field, unit, x, y, colour, desc="", decimals=1):
    hero(b, title, "SELECT 1", unit, x, y, colour=colour, desc=desc, decimals=decimals)
    p = b.panels[-1]
    p["datasource"], p["targets"] = OM, [om("&timezone=UTC&current=temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m",
                                          f'$append([], {{"value": current.{field}}})')]

b = Builder()
y = 0
om_stat("Outside", "temperature_2m", "celsius", 0, y, SERIES[0], "Hartley Wintney, from Open-Meteo")
om_stat("Feels like", "apparent_temperature", "celsius", 4, y, SERIES[6], "Taking wind and humidity into account")
hero(b, "Inside", f"SELECT avg(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {HA} AND {THERMOS} AND Value != 0 AND {LATEST} GROUP BY {ENT})",
     "celsius", 8, y, colour=SERIES[1], decimals=1, desc="Average of the room thermometers")
om_stat("Humidity outside", "relative_humidity_2m", "percent", 12, y, SERIES[2], decimals=0)
om_stat("Wind", "wind_speed_10m", "velocitykmh", 16, y, SERIES[4], decimals=0)
hero(b, "Heating on", f"SELECT avg(Value) FROM {TABLE} WHERE {HA} AND {HEATING} AND $__timeFilter(TimeUnix)", "percentunit", 20, y,
     colour=SERIES[3], decimals=0, desc="Share of the time range the thermostat called for heat")
y += 4

# Inside and outside on one temperature axis
b.panels.append({
    "id": b.nid(), "type": "timeseries", "title": "Inside and outside", "datasource": MIXED, "interval": "15m",
    "gridPos": {"x": 0, "y": y, "w": 24, "h": 10},
    "targets": [ch(f"SELECT $__timeInterval(TimeUnix) AS t, {ROOM} AS g, avg(Value) AS value FROM {TABLE} WHERE {HA} AND {THERMOS} AND Value != 0 "
                   f"AND $__timeFilter(TimeUnix) GROUP BY t, g ORDER BY t", ref="A"),
                {**hourly([("outside", "temperature_2m")], RANGE), "refId": "B"}],
    "fieldConfig": {"defaults": {"unit": "celsius", "decimals": 1,
                                 "custom": {"drawStyle": "line", "lineWidth": 2, "lineInterpolation": "smooth", "fillOpacity": 10,
                                            "gradientMode": "opacity", "showPoints": "never", "spanNulls": 3600000, "axisBorderShow": False}},
                    "overrides": [by_name("outside", {"id": "color", "value": fixed(SERIES[0])}, {"id": "custom.fillOpacity", "value": 22})] +
                                 [by_name(r, {"id": "color", "value": fixed(SERIES[i + 1])}, {"id": "displayName", "value": r}) for i, r in enumerate(ROOMS)] +
                                 [{"matcher": {"id": "byFrameRefID", "options": "A"}, "properties": [{"id": "displayName", "value": "${__field.labels.g}"}]}]},
    "options": {"legend": {"displayMode": "list", "placement": "bottom", "calcs": ["min", "mean", "max"]}, "tooltip": {"mode": "multi", "sort": "desc"}},
    "description": "Room thermometers from Home Assistant, and the outside temperature from Open-Meteo"})
y += 10

strip(b, "Heating", f"SELECT $__timeInterval(TimeUnix) AS t, 'heating' AS g, max(Value) AS value FROM {TABLE} WHERE {HA} AND {HEATING} AND $__timeFilter(TimeUnix) "
      f"GROUP BY t ORDER BY t", 0, y, w=24, h=3, thresholds=steps((None, "transparent"), (1, SERIES[3])),
      mappings=[{"type": "value", "options": {"1": {"text": "heating", "color": SERIES[3]}, "0": {"text": "off", "color": "transparent"}}}],
      desc="When the lounge thermostat called for heat")
y += 3

# Heating hours and the weather, a row per day
HEAT_DAYS = (f"SELECT toString(toDate(TimeUnix, 'Europe/London')) AS day, avg(Value) * dateDiff('second', min(TimeUnix), max(TimeUnix)) / 3600 AS heating "
             f"FROM {TABLE} WHERE {HA} AND {HEATING} AND $__timeFilter(TimeUnix) GROUP BY day ORDER BY day")
DAILY = om(f"&timezone=Europe%2FLondon&daily=temperature_2m_mean,temperature_2m_min,temperature_2m_max,precipitation_sum{RANGE}",
           '$map(daily.time, function($t, $i) { {"day": $t, "outside": $$.daily.temperature_2m_mean[$i], "low": $$.daily.temperature_2m_min[$i], '
           '"high": $$.daily.temperature_2m_max[$i], "rain": $$.daily.precipitation_sum[$i]} })')
DAILY["url"] = API.replace("&timeformat=unixtime", "") + DAILY["url"][len(API):]
b.panels.append({
    "id": b.nid(), "type": "table", "title": "Heating and weather by day", "datasource": MIXED, "gridPos": {"x": 0, "y": y, "w": 12, "h": 11},
    "targets": [ch(HEAT_DAYS, 1, "A"), {**DAILY, "refId": "B"}],
    "transformations": [{"id": "joinByField", "options": {"byField": "day", "mode": "outer"}},
                        {"id": "organize", "options": {"indexByName": {"day": 0, "heating": 1, "outside": 2, "low": 3, "high": 4, "rain": 5}}},
                        {"id": "sortBy", "options": {"sort": [{"field": "day", "desc": True}]}}],
    "fieldConfig": {"defaults": {"decimals": 1}, "overrides": [
        by_name("heating", *heat_cells("h", top=12)),
        *[by_name(n, {"id": "unit", "value": "celsius"}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                  {"id": "color", "value": {"mode": "thresholds"}}, {"id": "thresholds", "value": steps((None, SERIES[0]), (10, MUTED), (18, SERIES[1]))})
          for n in ("outside", "low", "high")],
        by_name("rain", {"id": "unit", "value": "lengthmm"})]},
    "options": {"showHeader": True, "cellHeight": "sm"},
    "description": "Hours the heating ran each day, next to that day's outside temperature. Colder days should mean more heating"})
b.panels.append({
    "id": b.nid(), "type": "barchart", "title": "Heating hours per day", "datasource": CH, "gridPos": {"x": 12, "y": y, "w": 12, "h": 11},
    "targets": [ch(HEAT_DAYS, 1)],
    "fieldConfig": {"defaults": {"unit": "h", "decimals": 1, "color": fixed(SERIES[3]), "custom": {"fillOpacity": 90, "lineWidth": 0, "axisBorderShow": False}},
                    "overrides": []},
    "options": {"xField": "day", "barWidth": 0.7, "showValue": "auto", "legend": {"showLegend": False}, "xTickLabelRotation": 0,
                "tooltip": {"mode": "single"}}})
y += 11

# Forecast panels don't use the time picker: a time series only draws inside the dashboard's range, which ends now
WMO = {"0": "clear", "1": "mainly clear", "2": "partly cloudy", "3": "overcast", "45": "fog", "48": "freezing fog",
       "51": "light drizzle", "53": "drizzle", "55": "heavy drizzle", "56": "freezing drizzle", "57": "freezing drizzle",
       "61": "light rain", "63": "rain", "65": "heavy rain", "66": "freezing rain", "67": "freezing rain",
       "71": "light snow", "73": "snow", "75": "heavy snow", "77": "snow grains", "80": "light showers", "81": "showers",
       "82": "heavy showers", "85": "snow showers", "86": "snow showers", "95": "thunderstorms", "96": "thunderstorms with hail",
       "99": "thunderstorms with hail"}
TEMP_CELL = [{"id": "unit", "value": "celsius"}, {"id": "decimals", "value": 0}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
             {"id": "color", "value": {"mode": "thresholds"}}, {"id": "thresholds", "value": steps((None, SERIES[0]), (10, MUTED), (18, SERIES[1]))}]
FORECAST_DAYS = om("&timezone=Europe%2FLondon&forecast_days=3&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max",
                   '$map(daily.time, function($t, $i) { {"day": $t, "weather": $string($$.daily.weather_code[$i]), "high": $$.daily.temperature_2m_max[$i], '
                   '"low": $$.daily.temperature_2m_min[$i], "rain": $$.daily.precipitation_sum[$i], "chance": $$.daily.precipitation_probability_max[$i]} })')
FORECAST_DAYS["url"] = API.replace("&timeformat=unixtime", "") + FORECAST_DAYS["url"][len(API):]
b.panels.append({
    "id": b.nid(), "type": "table", "title": "Next three days", "datasource": OM, "gridPos": {"x": 0, "y": y, "w": 10, "h": 9},
    "targets": [FORECAST_DAYS],
    "transformations": [{"id": "organize", "options": {"indexByName": {"day": 0, "weather": 1, "high": 2, "low": 3, "rain": 4, "chance": 5},
                                                       "renameByName": {"chance": "chance of rain"}}}],
    "fieldConfig": {"defaults": {}, "overrides": [
        by_name("weather", {"id": "mappings", "value": [{"type": "value", "options": {k: {"text": v} for k, v in WMO.items()}}]}),
        by_name("high", *TEMP_CELL), by_name("low", *TEMP_CELL),
        by_name("rain", {"id": "unit", "value": "lengthmm"}, {"id": "decimals", "value": 1}),
        by_name("chance of rain", *gauge_cell("percent", 0, 100, steps((None, MUTED), (40, SERIES[0]), (70, SERIES[6]))))]},
    "options": {"showHeader": True, "cellHeight": "md"},
    "description": "Open-Meteo's daily forecast for Hartley Wintney"})
b.panels.append({
    "id": b.nid(), "type": "barchart", "title": "Rain in the next three days", "datasource": OM, "gridPos": {"x": 10, "y": y, "w": 14, "h": 9},
    "targets": [hourly([("rain", "precipitation")], "&forecast_days=3")],
    "fieldConfig": {"defaults": {"unit": "lengthmm", "decimals": 1, "color": fixed(SERIES[0]), "min": 0,
                                 "custom": {"fillOpacity": 90, "lineWidth": 0, "axisBorderShow": False}}, "overrides": []},
    "options": {"xField": "time", "barWidth": 0.8, "showValue": "never", "legend": {"showLegend": False}, "xTickLabelRotation": 0,
                "xTickLabelSpacing": 120, "tooltip": {"mode": "single"}},
    "description": "Hourly, from midnight today"})

write(dashboard("home-weather", "Home / Weather and heating", "Open-Meteo's weather for Hartley Wintney against indoor temperatures and heating from Home Assistant",
                ["home-assistant", "weather", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
