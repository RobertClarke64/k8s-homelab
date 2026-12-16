"""Checks each alert rule's query has a shape Grafana can alert on, by asking ClickHouse for its result columns.

Grafana makes one alert instance per row from a single numeric column, with text columns as labels, and fails the rule
with "input data must be a wide series" otherwise. ClickHouse runs such a query happily, so only this catches it.
Usage: check_rules.py <rule group JSON files>
"""
import json, subprocess, sys

NUMERIC = ("Int", "UInt", "Float", "Decimal", "Nullable(Int", "Nullable(UInt", "Nullable(Float", "Nullable(Decimal")
TEXT = ("String", "LowCardinality(String)", "Nullable(String)")

def columns(sql):
    sql = sql.replace("$__timeFilter(TimeUnix)", "TimeUnix > now() - INTERVAL 1 HOUR")
    r = subprocess.run(["kubectl", "-n", "clickhouse", "exec", "-i", "clickhouse-clickhouse-0-0-0", "-c", "clickhouse-server", "--",
                        "clickhouse-client", "--format", "TSV"], input=f"DESCRIBE ({sql})", capture_output=True, text=True)
    if r.returncode:
        raise ValueError(r.stderr.strip().splitlines()[0][:200])
    return [line.split("\t")[:2] for line in r.stdout.strip().splitlines()]

failed = 0
for path in sys.argv[1:]:
    for rule in json.load(open(path)):
        sql = rule["data"][0]["model"]["rawSql"]
        try:
            cols = columns(sql)
        except ValueError as e:
            print(f"FAIL {rule['uid']}: query error: {e}"); failed += 1; continue
        numbers = [n for n, t in cols if t.startswith(NUMERIC)]
        others = [f"{n} ({t})" for n, t in cols if not t.startswith(NUMERIC) and t not in TEXT]
        if len(numbers) != 1 or others:
            problem = f"{len(numbers)} numeric columns {numbers}" if len(numbers) != 1 else f"columns that are neither text nor numbers: {others}"
            print(f"FAIL {rule['uid']}: {problem}"); failed += 1
        else:
            print(f"ok   {rule['uid']}: value {numbers[0]}, labels {[n for n, t in cols if t in TEXT]}")
sys.exit(1 if failed else 0)
