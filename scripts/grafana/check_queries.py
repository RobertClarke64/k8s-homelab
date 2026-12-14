"""Runs a dashboard's ClickHouse panel queries through clickhouse-client, replacing Grafana macros with a fixed range.

Usage: check_queries.py <dashboard.json> [hours, default 24] [panel titles, comma-separated] [variable=value ...]
Prints up to 12 rows from each panel's query, and how long it took. Needs kubectl access to the ClickHouse pod.
"""
import json, re, subprocess, sys, time
dash = json.load(open(sys.argv[1]))
hours = int(sys.argv[2]) if len(sys.argv) > 2 else 24
only = sys.argv[3].split(",") if len(sys.argv) > 3 else None
subs = sys.argv[4:]  # name=value pairs for dashboard variables

def expand(sql):
    sql = re.sub(r"\$__timeFilter\((\w+)\)", rf"\1 >= now() - INTERVAL {hours} HOUR AND \1 <= now()", sql)
    sql = re.sub(r"\$__timeInterval\((\w+)\)", r"toStartOfInterval(\1, INTERVAL 15 MINUTE)", sql)
    sql = sql.replace("$__toTime", "now()").replace("$__fromTime", f"(now() - INTERVAL {hours} HOUR)").replace("$__interval_s", "900")
    for s in subs:
        k, v = s.split("=", 1)
        sql = sql.replace("${" + k + ":singlequote}", v).replace("${" + k + "}", v).replace("$" + k, v)
    return sql

for p in dash["panels"]:
    if p["type"] == "row" or (only and p["title"] not in only):
        continue
    for t in p.get("targets", []):
        if "rawSql" not in t:
            continue
        sql = expand(t["rawSql"])
        start = time.time()
        r = subprocess.run(["kubectl", "-n", "clickhouse", "exec", "-i", "clickhouse-clickhouse-0-0-0", "-c", "clickhouse-server", "--",
                            "clickhouse-client", "--format", "TSVWithNames", "--max_result_rows", "12", "--result_overflow_mode", "break"],
                           input=sql, capture_output=True, text=True)
        took = time.time() - start
        print(f"=== {p['title']} ({took:.1f}s)")
        print((r.stdout or r.stderr).strip()[:1800])
