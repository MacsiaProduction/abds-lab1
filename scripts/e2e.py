#!/usr/bin/env python3
"""Exercise the dedicated Linux Compose project after fresh setup."""
import base64
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
ENV = dict(
    line.split("=", 1) for line in (ROOT / ".env.local").read_text().splitlines()
    if line and not line.startswith("#")
)
DB = ENV["CLICKHOUSE_DATABASE"]
APP = "http://127.0.0.1:" + ENV["APP_PORT"]
GRAFANA = "http://127.0.0.1:" + ENV["GRAFANA_PORT"]
PROMETHEUS = "http://127.0.0.1:" + ENV["PROMETHEUS_PORT"]


def run(*args, stdin=None, timeout=60):
    return subprocess.run(
        args, cwd=ROOT, input=stdin, text=True, timeout=timeout, check=True,
        stdout=subprocess.PIPE,
    ).stdout.strip()


def ch(sql, node=1, output="TabSeparated"):
    return run(
        "docker", "compose", "exec", "-T", f"energosbyt_ch{node}",
        "clickhouse-client", "--database", DB, "--format", output,
        "--query", sql,
    )


def api(url, headers=None, body=None):
    data = None if body is None else json.dumps(body).encode()
    with urlopen(Request(url, data=data, headers=headers or {}), timeout=45) as result:
        body = result.read()
        return json.loads(body) if body else None


def wait_for(check, seconds, label):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(2)
    raise AssertionError(f"Timed out: {label}")


def send(event):
    run(
        "docker", "compose", "exec", "-T", "energosbyt_kafka",
        "kafka-console-producer", "--bootstrap-server", "energosbyt_kafka:9092",
        "--topic", "gauges_shard1",
        stdin=json.dumps(event) + "\n",
    )


def main():
    os.chdir(ROOT)
    assert ch("SELECT shard_num,count() FROM system.clusters WHERE cluster='energosbyt' "
              "GROUP BY shard_num ORDER BY shard_num") == "1\t2\n2\t2\n3\t2"
    assert ch("SELECT count() FROM clusterAllReplicas('energosbyt', system.one)") == "6"
    for sql in (ROOT / "sql/checks.sql").read_text().split(";"):
        if sql.strip():
            ch(sql)
    assert api(APP + "/ping") is None
    assert api(APP + "/users/1")["id"] == api(APP + "/realty/1")["id"] == 1
    assert api(APP + "/tariffs?date=2025-11-01")["price_day_kwph"] == 620
    assert api(APP + "/realty/1/invoices?limit=0") == {"invoices": [], "count": 36}
    assert ch("SELECT (SELECT count() FROM fact_meter_readings_dist) "
              "+ (SELECT count() FROM fact_payments_dist)") == "0"
    print("PASS cluster, Lab 1 data and read-only routes", flush=True)

    begin = time.monotonic()
    run("make", "streamer-start")
    run("docker", "compose", "--profile", "stream", "wait", "streamer", timeout=600)
    wait_for(lambda: ch("SELECT count() FROM fact_meter_readings_dist FINAL") == "1096000",
             max(1, 600 - (time.monotonic() - begin)), "complete data")
    print(f"PASS full data stream in {time.monotonic() - begin:.1f} seconds", flush=True)

    expected = {
        f"energosbyt_ch{node}": str((334 if node <= 2 else 333) * 1096)
        for node in range(1, 7)
    }
    read_query = (
        f"SELECT hostName(), count() FROM clusterAllReplicas('energosbyt', {DB}.fact_meter_readings) "
        "FINAL GROUP BY hostName()"
    )

    def replicas_match():
        counts = dict(line.split("\t") for line in ch(read_query).splitlines())
        return counts == expected

    wait_for(replicas_match, 90, "readings routed to an equal replica pair on each shard")
    assert ch(f"SELECT count() FROM cluster('energosbyt', {DB}.fact_meter_readings) "
              "WHERE (realty_id - 1) % 3 != _shard_num - 1") == "0"
    assert ch("SELECT count() FROM (SELECT realty_id FROM fact_meter_readings_dist FINAL "
              "GROUP BY realty_id HAVING count() != 1096)") == "0"
    assert ch("SELECT (SELECT sum(price) FROM fact_payments_dist) BETWEEN 1 AND "
              "((SELECT sum(price) FROM fact_invoice_dist) - 1)") == "1"
    assert ch("SELECT count() > 0 FROM (SELECT realty_id,invoice_deadline FROM fact_payments_dist "
              "GROUP BY realty_id,invoice_deadline HAVING count() >= 2)") == "1"
    page = api(APP + "/realty/1/payments?limit=2&offset=0")
    assert page["count"] == 36 and len(page["payments"]) == 2
    assert page["payments"][0]["created_at"] > page["payments"][1]["created_at"]

    def healthy_targets():
        url = PROMETHEUS + "/api/v1/query?query=up%7Bjob%3D~%22clickhouse%7Ckeeper%22%7D"
        series = api(url)["data"]["result"]
        return len(series) == 9 and all(item["value"][1] == "1" for item in series)

    wait_for(healthy_targets, 60, "Prometheus scraped all nine ClickHouse and Keeper targets")
    lag_url = PROMETHEUS + (
        "/api/v1/query?query=sum%20by%20(consumergroup)%20"
        "(kafka_consumergroup_lag%7Bconsumergroup%3D~%22clickhouse_(gauges%7Cpayments)_shard%5B123%5D%22%7D)"
    )

    def drained():
        series = api(lag_url)["data"]["result"]
        return len(series) == 6 and all(float(item["value"][1]) == 0 for item in series)

    wait_for(drained, 90, "six groups exported at zero lag")
    credentials = f'{ENV["GRAFANA_USER"]}:{ENV["GRAFANA_PASSWORD"]}'.encode()
    auth = {
        "Authorization": "Basic " + base64.b64encode(credentials).decode(),
        "Content-Type": "application/json",
    }
    sources = api(GRAFANA + "/api/datasources", auth)
    assert {source["type"] for source in sources} == {"prometheus", "grafana-clickhouse-datasource"}
    dashboard = api(GRAFANA + "/api/dashboards/uid/energosbyt-cluster", auth)["dashboard"]
    assert len(dashboard["panels"]) == 6
    queries = [
        dict(panel["targets"][0], refId=f'P{panel["id"]}', intervalMs=15000, maxDataPoints=1000)
        for panel in dashboard["panels"]
    ]
    now = int(time.time() * 1000)
    frames = api(
        GRAFANA + "/api/ds/query", auth,
        {"from": str(now - 900000), "to": str(now), "queries": queries},
    )["results"]
    assert len(frames) == 6 and all(not response.get("error") for response in frames.values())
    assert len(frames["P1"]["frames"]) == 9
    for panel, expected_rows in {"P3": 36, "P4": 3, "P5": 36, "P6": 10}.items():
        rows = frames[panel]["frames"][0]["data"]["values"][0]
        assert len(rows) == expected_rows, (panel, len(rows), expected_rows)

    month = "2025-11"  # В этом месяце часть объектов получила новые счётчики.
    kwh, charged, paid = map(int, ch(
        "SELECT sum(day_kw + night_kw), sum(price), "
        "sum(multiIf(realty_id % 10 = 0, 0, realty_id % 10 IN (8, 9), intDiv(price, 3) * 2, price)) "
        "FROM fact_invoice_dist WHERE deadline = '2025-12-10'"
    ).split())
    months, totals = frames["P3"]["frames"][0]["data"]["values"]
    assert dict(zip(months, totals))[month] == kwh
    months, charges, payments = frames["P5"]["frames"][0]["data"]["values"]
    index = months.index(month)
    assert (round(charges[index] * 100), round(payments[index] * 100)) == (charged, paid)
    print("PASS three shards, replica convergence, API, zero lag and six dashboard panels", flush=True)

    event = {
        "realty_id": 1, "user_id": 1, "tariff_id": 1, "gauge_id": 1001,
        "reading_date": "2026-10-31", "day_kw": 1850, "night_kw": 740,
        "created_at": "2026-10-31 13:00:00",
    }
    query = "SELECT day_kw FROM fact_meter_readings FINAL WHERE realty_id=1 AND reading_date='2026-10-31'"
    run("docker", "compose", "stop", "energosbyt_ch2")
    try:
        send(event)
        wait_for(lambda: ch(query) == "1850", 60, "writing continued after stopping ch2")
        send({**event, "day_kw": 1851, "created_at": "2026-10-31 13:00:01"})
        wait_for(lambda: ch(query) == "1851", 60, "replacement visible on ch1")
        readings = api(APP + "/realty/1/readings?date_from=2026-10-31&date_to=2026-10-31")
        assert readings["count"] == 1 and readings["readings"][0]["day_kw"] == 1851
    finally:
        run("docker", "compose", "start", "energosbyt_ch2")

    def caught_up():
        try:
            return ch(query, node=2) == "1851"
        except subprocess.CalledProcessError:
            return False

    wait_for(caught_up, 90, "ch2 caught up")
    print("PASS stopping ch2, correction through Kafka and API, and replica catch-up", flush=True)
    run("make", "teardown", timeout=300)
    begin = time.monotonic()
    run("make", "setup", timeout=600)
    assert ch("SELECT count() FROM fact_invoice_dist") == "36000"
    assert ch("SELECT (SELECT count() FROM fact_meter_readings_dist) "
              "+ (SELECT count() FROM fact_payments_dist)") == "0"
    print(f"PASS teardown and fresh setup in {time.monotonic() - begin:.1f} seconds", flush=True)


if __name__ == "__main__":
    main()
