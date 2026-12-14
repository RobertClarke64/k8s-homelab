"""Generates the arr stack dashboard: Sonarr, Radarr, Lidarr and Prowlarr health, libraries, missing items and indexers from exportarr."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

EA = "ServiceName = 'exportarr'"
# Labels that identify the series itself, without the scrape's pod and target labels, so an exporter restart doesn't double counts
OWN = "mapFilter((k, v) -> k NOT IN ('pod', 'instance', 'container', 'endpoint', 'service', 'namespace', 'job', 'cluster', 'url'), Attributes)"
APP = "splitByChar('_', MetricName)[1]"
APPS = ("sonarr", "radarr", "lidarr", "prowlarr")

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

def latest_rows(metric_cond):
    """Latest value of each series, with its app and labels."""
    return (f"SELECT {APP} AS app, MetricName AS m, {OWN} AS l, argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {EA} AND {metric_cond} "
            f"AND {LATEST} GROUP BY app, m, l")

def total(metric):
    return f"SELECT coalesce(sum(v), 0) FROM ({latest_rows(chr(39).join(['MetricName = ', metric, '']))})"

def share(part, whole):
    return f"SELECT ({total(part)}) / nullIf(({total(whole)}), 0)"

def over_time(metrics, label):
    """Per series, the highest value in each interval: a scrape that fails reports 0, which would otherwise drag averages down."""
    names = ", ".join(f"'{m}'" for m in metrics)
    return (f"SELECT t, g, sum(v) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, {label} AS g, {OWN} AS l, max(Value) AS v FROM {TABLE} "
            f"WHERE {EA} AND MetricName IN ({names}) AND $__timeFilter(TimeUnix) GROUP BY t, g, l) GROUP BY t, g ORDER BY t")

QUEUE = "match(MetricName, '^(sonarr|radarr|lidarr)_queue_total$')"
HEALTH = "match(MetricName, '_system_health_issues$')"
PERCENT_DONE = steps((None, "orange"), (0.8, "green"))

b = Builder()
y = 0
b.row("Overview", y); y += 1
b.stat("Apps up", f"SELECT countIf(v = 1) FROM ({latest_rows(chr(39).join(['match(MetricName, ', '_system_status$', ')']))})", "none", 0, y,
       thresholds=steps((None, "red"), (4, "green")), desc="Sonarr, Radarr, Lidarr and Prowlarr answering exportarr")
b.stat("Health warnings", f"SELECT countIf(v = 1) FROM ({latest_rows(HEALTH)})", "none", 4, y,
       thresholds=steps((None, "green"), (1, "orange")), desc="Issues the apps report on their System > Status pages")
b.stat("In queue", f"SELECT coalesce(sum(v), 0) FROM ({latest_rows(QUEUE)})", "none", 8, y,
       desc="Downloads queued in Sonarr, Radarr and Lidarr. exportarr reports nothing for an empty queue, so that shows as 0")
b.stat("Free space", f"SELECT min(v) FROM ({latest_rows(chr(39).join(['match(MetricName, ', '_rootfolder_freespace_bytes$', ')']))})", "bytes", 12, y,
       thresholds=steps((None, "red"), (1099511627776, "orange"), (2199023255552, "green")), desc="On the media root folders, which share the NAS array")
b.stat("Episodes missing", total("sonarr_episode_missing_total"), "none", 16, y, desc="Monitored episodes that have aired but aren't downloaded")
b.stat("Movies missing", total("radarr_movie_missing_total"), "none", 20, y, desc="Monitored movies that are available but aren't downloaded")
y += 4
b.table("Health issues",
        f"SELECT app, l['type'] AS type, l['source'] AS check, l['message'] AS message FROM ({latest_rows(HEALTH)}) WHERE v = 1 ORDER BY app, type",
        0, y, w=24, h=6, desc="From each app's System > Status page")
for p in b.panels:
    if p["title"] == "Health issues":
        p["fieldConfig"]["defaults"]["noValue"] = "No issues"
y += 6

b.row("Library", y); y += 1
b.stat("TV series", total("sonarr_series_total"), "none", 0, y)
b.stat("Episodes downloaded", share("sonarr_episode_downloaded_total", "sonarr_episode_total"), "percentunit", 4, y, decimals=0, thresholds=PERCENT_DONE,
       desc="Of all episodes in Sonarr, including unmonitored and unaired ones")
b.stat("Movies downloaded", share("radarr_movie_downloaded_total", "radarr_movie_total"), "percentunit", 8, y, decimals=0, thresholds=PERCENT_DONE)
b.stat("Artists", total("lidarr_artists_total"), "none", 12, y)
b.stat("Songs downloaded", share("lidarr_songs_downloaded_total", "lidarr_songs_total"), "percentunit", 16, y, decimals=0, thresholds=PERCENT_DONE)
b.stat("Albums missing", total("lidarr_albums_missing_total"), "none", 20, y)
y += 4
b.ts("Library size", over_time(("sonarr_series_filesize_bytes", "radarr_movie_filesize_total", "lidarr_artists_filesize_bytes"),
     "multiIf(MetricName LIKE 'sonarr%', 'TV', MetricName LIKE 'radarr%', 'Movies', 'Music')"), "bytes", 0, y, w=12, stack=True,
     legend_calcs=("lastNotNull",), interval="1h")
b.ts("Missing", over_time(("sonarr_episode_missing_total", "radarr_movie_missing_total", "lidarr_albums_missing_total"),
     "multiIf(MetricName LIKE 'sonarr%', 'Episodes', MetricName LIKE 'radarr%', 'Movies', 'Albums')"), "none", 12, y, w=12,
     legend_calcs=("lastNotNull", "min"), interval="1h")
y += 8
b.ts("Queue", over_time(("sonarr_queue_total", "radarr_queue_total", "lidarr_queue_total"),
     "multiIf(MetricName LIKE 'sonarr%', 'Sonarr', MetricName LIKE 'radarr%', 'Radarr', 'Lidarr')"), "none", 0, y, w=8, stack=True,
     legend_calcs=("max",), interval="10m")
b.table("Movies by quality",
        f"SELECT l['quality'] AS quality, v AS movies FROM ({latest_rows(chr(39).join(['MetricName = ', 'radarr_movie_quality_total', '']))}) WHERE v > 0 ORDER BY movies DESC",
        8, y, w=8, h=8, overrides=[{"matcher": {"id": "byName", "options": "movies"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}]}])
b.table("Top music genres",
        f"SELECT l['genre'] AS genre, v AS artists FROM ({latest_rows(chr(39).join(['MetricName = ', 'lidarr_artists_genres_total', '']))}) ORDER BY artists DESC LIMIT 20",
        16, y, w=8, h=8, overrides=[{"matcher": {"id": "byName", "options": "artists"}, "properties": [
            {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}}]}])
y += 8

b.row("Indexers", y); y += 1
PROW = "match(MetricName, '^prowlarr_indexer_(queries|grabs|failed_queries|failed_grabs)_total$')"
b.table("Prowlarr indexers",
        f"SELECT i.indexer AS indexer, if(i.unavailable = 1, 'unavailable', 'ok') AS status, i.response_ms AS response, c.queries AS queries, c.failed AS failed_queries, "
        f"c.grabs AS grabs FROM (SELECT l['indexer'] AS indexer, maxIf(v, m = 'prowlarr_indexer_unavailable') AS unavailable, "
        f"if(countIf(m = 'prowlarr_indexer_average_response_time_ms') = 0, NULL, anyIf(v, m = 'prowlarr_indexer_average_response_time_ms')) AS response_ms FROM ({latest_rows(chr(39).join(['match(MetricName, ', '^prowlarr_indexer_', ')']))}) "
        f"WHERE l['indexer'] != '' GROUP BY indexer) AS i LEFT JOIN "
        f"(SELECT aa['indexer'] AS indexer, sumIf(d, mm = 'prowlarr_indexer_queries_total') AS queries, sumIf(d, mm = 'prowlarr_indexer_failed_queries_total') AS failed, "
        f"sumIf(d, mm = 'prowlarr_indexer_grabs_total') AS grabs FROM ({range_steps(PROW, EA)}) GROUP BY indexer) AS c USING (indexer) ORDER BY indexer",
        0, y, w=14, h=8, desc="Queries and grabs in the time range. Response time is Prowlarr's average for the indexer. Indexers with no activity since exportarr started aren't listed yet",
        overrides=[{"matcher": {"id": "byName", "options": "response"}, "properties": [{"id": "unit", "value": "ms"}]},
                   {"matcher": {"id": "byName", "options": "status"}, "properties": [
                       {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                       {"id": "mappings", "value": [{"type": "value", "options": {"unavailable": {"color": "red"}, "ok": {"color": "green"}}}]}]}])
b.ts("Indexer response time", over_time(("prowlarr_indexer_average_response_time_ms",), "Attributes['indexer']"), "ms", 14, y, w=10,
     legend_calcs=("lastNotNull", "max"), interval="10m")

write(dashboard("arr-stack-clickhouse", "Media / Arr stack",
                "Sonarr, Radarr, Lidarr and Prowlarr health, libraries, missing items and indexers from exportarr, stored in ClickHouse",
                ["media", "arr", "clickhouse"], [var_ds()], b.panels, time_from="now-7d"))
