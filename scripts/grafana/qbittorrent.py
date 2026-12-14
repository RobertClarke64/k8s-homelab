"""Generates the qBittorrent dashboard from prometheus-qbittorrent-exporter metrics."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashlib import *

Q = "ServiceName = 'qbittorrent_exporter'"
CAT = "Attributes['category'] IN (${category:singlequote})"

def latest(metric):
    return f"SELECT argMax(Value, TimeUnix) FROM {TABLE} WHERE {Q} AND MetricName = '{metric}' AND {LATEST}"

def torrents(group, cond):
    return (f"SELECT t, g, sum(v) AS value FROM (SELECT $__timeInterval(TimeUnix) AS t, {group} AS g, cityHash64(Attributes) AS s, avg(Value) AS v "
            f"FROM {TABLE} WHERE {Q} AND MetricName = 'qbittorrent_torrents_count' AND {CAT} AND {cond} AND $__timeFilter(TimeUnix) GROUP BY t, g, s) "
            f"GROUP BY t, g HAVING value > 0 ORDER BY t")

b = Builder()
y = 0
b.row("Status", y); y += 1
b.stat("qBittorrent", latest("qbittorrent_up"), "none", 0, y,
       mappings=[{"type": "value", "options": {"1": {"text": "Up", "color": "green"}, "0": {"text": "Down", "color": "red"}}}])
b.stat("Network",
       f"SELECT argMaxIf(Value, TimeUnix, MetricName = 'qbittorrent_connected') * 2 - argMaxIf(Value, TimeUnix, MetricName = 'qbittorrent_firewalled') "
       f"FROM {TABLE} WHERE {Q} AND MetricName IN ('qbittorrent_connected', 'qbittorrent_firewalled') AND {LATEST}",
       "none", 4, y, desc="Firewalled means peers can't connect in, which slows downloads and seeding",
       mappings=[{"type": "value", "options": {"2": {"text": "Connected", "color": "green"}, "1": {"text": "Firewalled", "color": "orange"},
                                               "0": {"text": "Disconnected", "color": "red"}}}])
b.stat("Peers", latest("qbittorrent_total_peer_connections"), "none", 8, y)
b.stat("DHT nodes", latest("qbittorrent_dht_nodes"), "none", 12, y)
b.stat("All-time ratio",
       f"SELECT argMaxIf(Value, TimeUnix, MetricName = 'qbittorrent_alltime_ul_total') / nullIf(argMaxIf(Value, TimeUnix, MetricName = 'qbittorrent_alltime_dl_total'), 0) "
       f"FROM {TABLE} WHERE {Q} AND MetricName IN ('qbittorrent_alltime_ul_total', 'qbittorrent_alltime_dl_total') AND {LATEST}",
       "none", 16, y, decimals=2, desc="Uploaded divided by downloaded, over qBittorrent's lifetime",
       thresholds={"mode": "absolute", "steps": [{"color": "orange", "value": None}, {"color": "green", "value": 1}]})
b.stat("Torrents",
       f"SELECT sum(v) FROM (SELECT argMax(Value, TimeUnix) AS v FROM {TABLE} WHERE {Q} AND MetricName = 'qbittorrent_torrents_count' "
       f"AND {CAT} AND {LATEST} GROUP BY cityHash64(Attributes))", "none", 20, y, desc="All torrents in the selected categories")
y += 4
b.stat("Downloaded all-time", latest("qbittorrent_alltime_dl_total"), "bytes", 0, y, w=6)
b.stat("Uploaded all-time", latest("qbittorrent_alltime_ul_total"), "bytes", 6, y, w=6)
b.stat("Downloaded this session", latest("qbittorrent_dl_info_data_total"), "bytes", 12, y, w=6, desc="Since qBittorrent last started")
b.stat("Uploaded this session", latest("qbittorrent_up_info_data_total"), "bytes", 18, y, w=6, desc="Since qBittorrent last started")
y += 4

b.row("Transfers", y); y += 1
b.ts("Transfer speed", union(rate_sql("qbittorrent_dl_info_data_total", "'download'", Q), rate_sql("qbittorrent_up_info_data_total", "'upload'", Q)),
     "Bps", 0, y, w=16, interval="30s")
b.ts("Peers and DHT nodes",
     union(gauge_sql("qbittorrent_total_peer_connections", "'peers'", Q), gauge_sql("qbittorrent_dht_nodes", "'DHT nodes'", Q)),
     "none", 16, y, w=8, interval="1m")
y += 8

b.row("Torrents", y); y += 1
b.ts("Torrents by status", torrents("Attributes['status']", "1"), "none", 0, y, stack=True, interval="1m")
b.ts("Torrents by category", torrents("if(Attributes['category'] = '', 'uncategorised', Attributes['category'])", "1"),
     "none", 12, y, stack=True, interval="1m")

cat_sql = (f"SELECT DISTINCT Attributes['category'] FROM {TABLE} WHERE {Q} AND MetricName = 'qbittorrent_torrents_count' "
           f"AND $__timeFilter(TimeUnix) ORDER BY 1")
write(dashboard("qbittorrent-clickhouse", "Home / qBittorrent", "qBittorrent on the Zimaboard, from its Prometheus exporter, stored in ClickHouse",
                ["qbittorrent", "zimaboard", "clickhouse"], [var_ds(), var_query("category", cat_sql, "Category")], b.panels, time_from="now-6h"))
