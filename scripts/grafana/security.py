"""Generates the public traffic dashboard from the gateway's access logs: who reaches the public hostnames, what they ask for and what gets refused."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

LOGS = "default.otel_logs"
# Only entries with the client field, which the gateway logs since it started keeping clients' addresses
GW = "LogAttributes['job'] = 'kgateway-system/kgateway-proxy' AND isValidJSON(Body) AND JSONHas(Body, 'client') AND $__timeFilter(Timestamp)"
IP = "JSONExtractString(Body, 'client')"
HOST = "replaceRegexpOne(JSONExtractString(Body, 'authority'), ':[0-9]+$', '')"
CODE = "JSONExtractUInt(Body, 'response_code')"
PATH = "splitByChar('?', JSONExtractString(Body, 'path'))[1]"
UA = "JSONExtractString(Body, 'user_agent')"
PRIVATE = (f"(NOT isIPv4String({IP}) OR isIPAddressInRange({IP}, '10.0.0.0/8') OR isIPAddressInRange({IP}, '172.16.0.0/12') "
           f"OR isIPAddressInRange({IP}, '192.168.0.0/16') OR isIPAddressInRange({IP}, '127.0.0.0/8'))")
EXT = f"{GW} AND NOT {PRIVATE}"
# Paths that only scanners ask for: config files, version control, admin panels of software that isn't running here
SCAN = ("match(lower(p), '(^|/)(\\\\.env|\\\\.git|\\\\.svn|\\\\.ds_store|wp-(login|admin|content|includes)|xmlrpc\\\\.php|phpmyadmin|"
        "cgi-bin|vendor/phpunit|boaform|actuator|\\\\.aws|config\\\\.(json|php|yml)|server-status|owa/|autodiscover|hnap1|setup\\\\.cgi)|"
        "credentials|\\\\.(ini|log|bak|sql)$')")
CLASSES = ["2xx", "3xx", "4xx", "5xx"]

b = Builder()
y = 0
hero(b, "From the internet", f"SELECT count() FROM {LOGS} WHERE {EXT}", "short", 0, y, colour=SERIES[0], desc="Requests from public addresses in the time range")
hero(b, "Visitors", f"SELECT uniqExact({IP}) FROM {LOGS} WHERE {EXT}", "short", 4, y, colour=SERIES[2], desc="Distinct public addresses")
hero(b, "Refused", f"SELECT countIf({CODE} IN (401, 403)) FROM {LOGS} WHERE {EXT}", "short", 8, y, colour=SERIES[3],
     desc="401 and 403 answers to the internet: logins required or access denied")
hero(b, "Scanner requests", f"SELECT countIf({SCAN.replace('p)', PATH + ')')}) FROM {LOGS} WHERE {EXT}", "short", 12, y, background=True,
     thresholds=steps((None, GOOD), (1, WARNING), (100, SERIOUS)), desc="Requests for paths like /.env, /.git or /wp-login.php that only scanners ask for")
hero(b, "Server errors", f"SELECT countIf({CODE} >= 500) FROM {LOGS} WHERE {EXT}", "short", 16, y, background=True,
     thresholds=steps((None, GOOD), (1, WARNING), (50, CRITICAL)), desc="5xx answers to the internet")
hero(b, "Share from outside", f"SELECT countIf(NOT {PRIVATE}) / count() FROM {LOGS} WHERE {GW}", "percentunit", 20, y, colour=SERIES[6], decimals=0,
     desc="Requests from the internet as a share of all requests through the gateway, the rest coming from the LAN and the cluster")
y += 4

bars(b, "Internet requests by answer", f"SELECT $__timeInterval(Timestamp) AS t, multiIf({CODE} < 300, '2xx', {CODE} < 400, '3xx', {CODE} < 500, '4xx', '5xx') AS g, "
     f"toFloat64(count()) AS value FROM {LOGS} WHERE {EXT} AND {CODE} >= 200 GROUP BY t, g ORDER BY t", "short", 0, y, w=16, h=9, interval="15m",
     overrides=[by_name("2xx", {"id": "color", "value": fixed(SERIES[0])}), by_name("3xx", {"id": "color", "value": fixed(SERIES[2])}),
                by_name("4xx", {"id": "color", "value": fixed(WARNING)}), by_name("5xx", {"id": "color", "value": fixed(CRITICAL)})])
b.panels.append({
    "id": b.nid(), "type": "bargauge", "title": "Busiest public hostnames", "datasource": DS, "gridPos": {"x": 16, "y": y, "w": 8, "h": 9},
    "targets": [target(f"SELECT {HOST} AS host, count() AS requests FROM {LOGS} WHERE {EXT} GROUP BY host ORDER BY requests DESC LIMIT 10", 1)],
    "fieldConfig": {"defaults": {"color": fixed(SERIES[0]), "min": 0, "unit": "short", "displayName": "${__data.fields.host}"}, "overrides": []},
    "options": {"orientation": "horizontal", "displayMode": "lcd", "valueMode": "color", "showUnfilled": True, "namePlacement": "left",
                "reduceOptions": {"values": True, "calcs": [], "fields": ""}, "sizing": "auto"},
    "description": "Requests from the internet"})
y += 9

strip(b, "Refusals by hostname", f"SELECT $__timeInterval(Timestamp) AS t, {HOST} AS g, toFloat64(countIf({CODE} >= 400 AND {CODE} < 500)) AS value FROM {LOGS} "
      f"WHERE {EXT} AND {HOST} != '' AND {HOST} IN (SELECT {HOST} FROM {LOGS} WHERE {EXT} AND {CODE} >= 400 AND {CODE} < 500 GROUP BY {HOST} ORDER BY count() DESC LIMIT 12) "
      f"GROUP BY t, g ORDER BY t", 0, y, w=24, h=9, thresholds=blue_steps(50), interval="15m", unit="short", legend=True,
      desc="4xx answers to the internet per interval, for the 12 hostnames with the most. Brighter means more")
b.panels[-1]["options"]["mergeValues"] = False
y += 9

b.table("Top visitors",
        f"SELECT {IP} AS address, count() AS requests, uniqExact({HOST}) AS hostnames, countIf({CODE} >= 400 AND {CODE} < 500) / count() AS refused_share, "
        f"countIf({SCAN.replace('p)', PATH + ')')}) AS scanner, min(Timestamp) AS first_seen, max(Timestamp) AS last_seen, topK(1)({UA})[1] AS user_agent "
        f"FROM {LOGS} WHERE {EXT} GROUP BY address ORDER BY requests DESC LIMIT 50",
        0, y, w=24, h=12, desc="Public addresses by number of requests. refused_share is the share answered with a 4xx",
        overrides=[by_name("refused_share", *gauge_cell("percentunit", 0, 1, steps((None, SERIES[0]), (0.5, WARNING), (0.9, SERIOUS)))),
                   by_name("requests", *heat_cells(top=500)),
                   by_name("scanner", {"id": "custom.cellOptions", "value": {"type": "color-text"}}, {"id": "color", "value": {"mode": "thresholds"}},
                           {"id": "thresholds", "value": steps((None, MUTED), (1, SERIOUS))}),
                   by_name("first_seen", {"id": "unit", "value": "dateTimeFromNow"}), by_name("last_seen", {"id": "unit", "value": "dateTimeFromNow"}),
                   by_name("address", {"id": "links", "value": [{"title": "Look up this address", "url": "https://ipinfo.io/${__value.raw}", "targetBlank": True}]})])
y += 12

b.table("Paths that weren't found",
        f"SELECT p AS path, {SCAN} AS scanner_path, count() AS requests, uniqExact(ip) AS addresses, groupUniqArray(3)(host) AS hostnames FROM "
        f"(SELECT {PATH} AS p, {IP} AS ip, {HOST} AS host FROM {LOGS} WHERE {EXT} AND {CODE} = 404) GROUP BY p ORDER BY requests DESC LIMIT 40",
        0, y, w=24, h=12, desc="404 answers to the internet. scanner_path marks paths that only vulnerability scanners ask for",
        overrides=[by_name("scanner_path", *status_cell({"1": ("scanner", SERIOUS), "0": ("", "transparent")})), by_name("requests", *heat_cells(top=100))])

write(dashboard("security-traffic", "Security / Public traffic", "Who reaches the public hostnames, what they ask for and what gets refused, from the gateway's access logs",
                ["security", "gateway", "clickhouse"], [var_ds()], b.panels, time_from="now-24h"))
