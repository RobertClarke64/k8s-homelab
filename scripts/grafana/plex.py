"""Generates the Plex dashboard from Tautulli's API, read through the Infinity datasource: activity, plays, top titles, users and libraries."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

DS_T = {"type": "yesoreyeram-infinity-datasource", "uid": "tautulli"}
API = "http://tautulli.zimaboard.svc:8181/api/v2?cmd="

def q(cmd, selector, ref="A"):
    """Infinity query against a Tautulli API command, reshaped with a JSONata root selector."""
    return {"refId": ref, "datasource": DS_T, "type": "json", "source": "url", "format": "table", "parser": "backend",
            "url": API + cmd, "url_options": {"method": "GET"}, "root_selector": selector}

def chart(cmd, keep="true"):
    """Tautulli's chart responses (a list of categories and a data series per media type) as one row per category, one column per series."""
    return q(cmd, f"$map(response.data.categories, function($c, $i) {{ $merge([{{'category': $c}}, $map(response.data.series[{keep}], "
                  f"function($s) {{ {{$s.name: $s.data[$i]}} }})]) }})".replace("'", '"'))

# Infinity only evaluates a root selector as JSONata when it starts with a function, so single values are wrapped with $append
def one(cmd, expr):
    return q(cmd, f'$append([], {{"value": {expr}}})')

def total(cmd, series):
    return one(cmd, f'$sum(response.data.series[name = "{series}"].data)')

def panel(kind, title, targets, x, y, w, h, desc="", defaults=None, options=None, overrides=None, transformations=None):
    b.panels.append({"id": b.nid(), "type": kind, "title": title, "description": desc, "datasource": DS_T, "targets": targets,
                     "gridPos": {"x": x, "y": y, "w": w, "h": h},
                     "fieldConfig": {"defaults": defaults or {}, "overrides": overrides or []}, "options": options or {},
                     "transformations": transformations or []})

def stat(title, target, unit, x, y, w=4, desc="", thresholds=None, decimals=None):
    defaults = {"unit": unit, "thresholds": thresholds or {"mode": "absolute", "steps": [{"color": "blue", "value": None}]}}
    if decimals is not None:
        defaults["decimals"] = decimals
    panel("stat", title, [target], x, y, w, 4, desc, defaults,
          {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "colorMode": "value", "graphMode": "none", "textMode": "value"})

def table(title, target, x, y, w, h, desc="", overrides=None, no_value="Nothing yet"):
    panel("table", title, [target], x, y, w, h, desc, {"noValue": no_value}, {"showHeader": True, "cellHeight": "sm"}, overrides)

def by_name(name, *props):
    return {"matcher": {"id": "byName", "options": name}, "properties": list(props)}

UNIT = lambda u: {"id": "unit", "value": u}
AGO = by_name("when", UNIT("dateTimeFromNow"))
DATE_AS_TIME = [{"id": "convertFieldType", "options": {"conversions": [{"targetField": "category", "destinationType": "time", "dateFormat": "YYYY-MM-DD"}]}}]

def bars_over_time(title, cmd, unit, x, y, w, desc=""):
    panel("timeseries", title, [chart(cmd, 'name != "Total"')], x, y, w, 8, desc,
          {"unit": unit, "custom": {"drawStyle": "bars", "fillOpacity": 80, "lineWidth": 0, "stacking": {"mode": "normal"}}},
          {"legend": {"displayMode": "list", "placement": "bottom", "calcs": ["sum"]}, "tooltip": {"mode": "multi"}},
          transformations=DATE_AS_TIME)

def bars_by_category(title, cmd, x, y, w, desc=""):
    panel("barchart", title, [chart(cmd, 'name != "Total"')], x, y, w, 8, desc,
          {"custom": {"fillOpacity": 80, "lineWidth": 0}},
          {"xField": "category", "stacking": "normal", "showValue": "never", "legend": {"displayMode": "list", "placement": "bottom"},
           "xTickLabelRotation": 0, "tooltip": {"mode": "multi"}})

def home_stat(stat_id, fields):
    """Rows of one of Tautulli's home statistics, e.g. top_tv."""
    obj = ", ".join(f'"{k}": {v}' for k, v in fields)
    return q(f"get_home_stats&time_range=${{days}}&stats_count=10", f'$map(response.data[stat_id = "{stat_id}"].rows, function($r) {{ {{{obj}}} }})')

D = "${days}"
b = Builder()
y = 0
b.row("Now", y); y += 1
ACT = "get_activity"
stat("Streams", one(ACT, "$number(response.data.stream_count)"), "none", 0, y)
stat("Transcoding", one(ACT, "response.data.stream_count_transcode"), "none", 4, y,
     thresholds={"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "orange", "value": 1}]},
     desc="Streams the server is converting, which costs CPU or GPU time")
stat("Bandwidth", one(ACT, "response.data.total_bandwidth"), "Kbits", 8, y)
stat("Remote bandwidth", one(ACT, "response.data.wan_bandwidth"), "Kbits", 12, y, desc="Streams leaving the home network")
stat("Plays", total(f"get_plays_by_date&time_range={D}&y_axis=plays", "Total"), "none", 16, y, desc="In the selected number of days")
stat("Watch time", total(f"get_plays_by_date&time_range={D}&y_axis=duration", "Total"), "s", 20, y, desc="In the selected number of days")
y += 4
# A plain path with columns, so an empty session list gives an empty table rather than a null row
NOW = q(ACT, "response.data.sessions")
NOW["columns"] = [{"selector": k, "text": t, "type": ty} for k, t, ty in (
    ("friendly_name", "user", "string"), ("full_title", "title", "string"), ("player", "player", "string"),
    ("transcode_decision", "decision", "string"), ("quality_profile", "quality", "string"),
    ("progress_percent", "progress", "number"), ("bandwidth", "bandwidth", "number"))]
table("Now playing", NOW,
      0, y, 24, 5, no_value="Nothing playing",
      overrides=[by_name("progress", UNIT("percent"), {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}, {"id": "max", "value": 100}),
                 by_name("bandwidth", UNIT("Kbits"))])
y += 5

b.row("History", y); y += 1
bars_over_time("Plays per day", f"get_plays_by_date&time_range={D}&y_axis=plays", "none", 0, y, 12)
bars_over_time("Watch time per day", f"get_plays_by_date&time_range={D}&y_axis=duration", "s", 12, y, 12)
y += 8
bars_by_category("Plays by hour of day", f"get_plays_by_hourofday&time_range={D}&y_axis=plays", 0, y, 9, desc="In Tautulli's time zone")
bars_by_category("Plays by day of week", f"get_plays_by_dayofweek&time_range={D}&y_axis=plays", 9, y, 7)
bars_over_time("How streams were delivered", f"get_plays_by_stream_type&time_range={D}&y_axis=plays", "none", 16, y, 8,
               desc="Direct play sends the file as it is; direct stream repackages it; transcode converts it")
y += 8

b.row("Top", y); y += 1
PLAYS = [by_name("watch time", UNIT("s"))]
table("Most watched TV", home_stat("top_tv", [("show", "$r.title"), ("plays", "$r.total_plays"), ("watch time", "$r.total_duration")]),
      0, y, 8, 8, overrides=PLAYS)
table("Most watched movies", home_stat("top_movies", [("movie", "$r.title"), ("year", "$r.year"), ("plays", "$r.total_plays"), ("watch time", "$r.total_duration")]),
      8, y, 8, 8, overrides=PLAYS)
table("Users", home_stat("top_users", [("user", "$r.friendly_name"), ("plays", "$r.total_plays"), ("watch time", "$r.total_duration")]),
      16, y, 8, 4, overrides=PLAYS)
table("Platforms", home_stat("top_platforms", [("platform", "$r.platform"), ("plays", "$r.total_plays"), ("watch time", "$r.total_duration")]),
      16, y + 4, 8, 4, overrides=PLAYS)
y += 8
table("Last watched", home_stat("last_watched", [("title", '$r.grandparent_title ? $r.grandparent_title & " – " & $r.title : $r.title'),
                                                 ("user", "$r.friendly_name"), ("player", "$r.player"), ("when", "$r.last_watch * 1000")]),
      0, y, 12, 8, overrides=[AGO])
table("Libraries",
      q("get_libraries_table", '$map(response.data.data, function($l) { {"library": $l.section_name, "items": $l.count, '
                               '"seasons or albums": $l.parent_count, "episodes or tracks": $l.child_count, "plays": $l.plays, '
                               '"watch time": $l.duration, "when": $l.last_accessed * 1000} })'),
      12, y, 12, 8, desc="All-time plays per library. when is the last time anything in it was played",
      overrides=[by_name("watch time", UNIT("s")), AGO])

days = {"name": "days", "label": "Days", "type": "custom", "query": "7,30,90,365", "multi": False, "includeAll": False,
        "current": {"text": "30", "value": "30"}, "options": [{"text": v, "value": v, "selected": v == "30"} for v in ("7", "30", "90", "365")],
        "description": "Tautulli works in whole days, so this replaces the time picker"}
d = dashboard("plex-tautulli", "Media / Plex", "Plex activity, plays, top titles, users and libraries from Tautulli",
              ["media", "plex", "tautulli"], [days], b.panels, time_from="now-30d")
d["timepicker"] = {"hidden": True}
write(d)
