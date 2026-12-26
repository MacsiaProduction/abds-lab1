#!/usr/bin/env python3
"""Приёмка на выделенном Linux-стенде после чистого setup."""
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError

from airflow_api import Airflow, api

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


def wait_for(check, seconds, label):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(2)
    raise AssertionError(f"Timed out: {label}")


def send(event, topic="gauges_shard1"):
    run(
        "docker", "compose", "exec", "-T", "energosbyt_kafka",
        "kafka-console-producer", "--bootstrap-server", "energosbyt_kafka:9092",
        "--topic", topic,
        stdin=json.dumps(event) + "\n",
    )


def query_panels(auth, dashboard, month=None):
    queries = [
        dict(panel["targets"][0], refId=f'P{panel["id"]}', intervalMs=15000, maxDataPoints=1000)
        for panel in dashboard["panels"]
    ]
    if month:
        variable = dashboard["templating"]["list"][0]
        assert variable["name"] == "billing_month"
        queries.append(dict(queries[0], refId="months", rawSql=variable["query"]))
        for target in queries:
            if "rawSql" in target:
                target["rawSql"] = target["rawSql"].replace("${billing_month:singlequote}", f"'{month}'")
    now = int(time.time() * 1000)
    frames = api(
        GRAFANA + "/api/ds/query", auth,
        {"from": str(now - 900000), "to": str(now), "queries": queries},
    )["results"]
    assert all(not response.get("error") for response in frames.values()), frames
    return frames


DEMO = {
    "realty_id": 900008, "user_id": 1, "price": 12345,
    "invoice_deadline": "2023-12-10", "created_at": "2024-01-03 12:34:56",
}
DEMO_WHERE = " AND ".join(f"{key}={value!r}" for key, value in DEMO.items())
DEMO_SHARD = (DEMO["realty_id"] - 1) % 3 + 1
DEMO_NODE = 2 * DEMO_SHARD - 1


def demo(action):
    def copies():
        return int(ch(f"SELECT count() FROM clusterAllReplicas('energosbyt', {DB}.fact_payments) "
                      f"WHERE {DEMO_WHERE}"))

    if action == "demo-orphan":
        if copies():
            raise RuntimeError("Demo payment exists. Run make demo-fix first.")
        send(DEMO, f"payments_shard{DEMO_SHARD}")
        wait_for(lambda: copies() == 2, 60, "demo orphan replicated")
    elif action == "demo-fix":
        ch(f"ALTER TABLE fact_payments DELETE WHERE {DEMO_WHERE} SETTINGS mutations_sync=2", node=DEMO_NODE)
        wait_for(lambda: copies() == 0, 60, "demo orphan removed")
    else:
        raise ValueError(action)


def run_month(airflow, month, end, logical_date=None, *, branch="publish"):
    run_id = "acceptance_" + month + ("_manual" if logical_date else "")
    path = "/dagRuns/" + run_id
    interval = {
        "data_interval_start": f"{month}-11T00:00:00+00:00",
        "data_interval_end": f"{end}-11T00:00:00+00:00",
    }
    try:
        airflow.dag(path)
    except HTTPError as error:
        if error.code != 404:
            raise
        # В UI интервал выводится из даты, автогрейдер передаёт обе границы.
        dates = {"logical_date": logical_date} if logical_date else {
            "logical_date": interval["data_interval_start"], **interval,
        }
        airflow.dag("/dagRuns", {"dag_run_id": run_id, **dates})
    else:
        airflow.dag(path + "/clear", {"dry_run": False, "only_failed": False})

    def finished():
        info = airflow.dag(path)
        if info["state"] == "failed":
            raise AssertionError(f"Failed {run_id}: inspect task logs in Airflow")
        return info if info["state"] == "success" else None

    info = wait_for(finished, 180, run_id)
    for key, expected in interval.items():
        assert datetime.fromisoformat(info[key].replace("Z", "+00:00")) == datetime.fromisoformat(expected), info
    tasks = airflow.dag(path + "/taskInstances")["task_instances"]
    states = {task["task_id"]: task["state"] for task in tasks}
    skipped = "quarantine" if branch == "publish" else "publish"
    for name in ("refresh_billing_month", "validate_billing", "pick_path", branch, "summary"):
        assert states[name] == "success", states
    assert states[skipped] == "skipped", states
    print(f"PASS {run_id} → {branch} → summary", flush=True)


def check_payment_lag(frames):
    # В интервале Grafana остаются и старые точки пропавшей серии.
    now = time.time() * 1000
    timestamps, coverage = frames["P5"]["frames"][0]["data"]["values"]
    assert 0 <= now - timestamps[-1] <= 30_000 and coverage[-1] == 3, frames["P5"]
    groups = set()
    for series in frames["P4"]["frames"]:
        groups.add(series["schema"]["fields"][1]["labels"]["consumergroup"])
        timestamps, values = series["data"]["values"]
        assert 0 <= now - timestamps[-1] <= 30_000 and values[-1] is not None and values[-1] >= 0, series
    assert groups == {f"clickhouse_payments_shard{i}" for i in range(1, 4)}, groups


def billing_panels(auth, month, expected, orphans, held):
    dashboard = api(GRAFANA + "/api/dashboards/uid/energosbyt-billing", auth)["dashboard"]
    frames = query_panels(auth, dashboard, month)
    assert month in frames["months"]["frames"][0]["data"]["values"][0]
    check_payment_lag(frames)
    summary = frames["P1"]["frames"][0]["data"]["values"]
    mismatches = int(expected == "Проверить карантин")
    assert [col[0] for col in summary] == [expected, 1000, 1000, mismatches, orphans, held], summary
    for panel, count in (("P2", mismatches), ("P3", held)):
        ids = [row for frame in frames[panel]["frames"] if frame["data"]["values"]
               for row in frame["data"]["values"][0]]
        assert ids == [str(DEMO["realty_id"])] * count, ids


def billing(auth):
    airflow = Airflow(ENV, ENV["AIRFLOW_PORT"])
    airflow.check()
    assert not airflow.busy(), "Finish pending DAG runs before acceptance"
    airflow.dag(body={"is_paused": False}, method="PATCH")
    november = ("2023-11", "2023-12", "2023-12-15T00:00:00+03:00")
    run_month(airflow, *november)
    billing_panels(auth, "2023-11-01", "Суммы сходятся", 0, 0)
    run_month(airflow, "2023-12", "2024-01")
    run_month(airflow, "2024-01", "2024-02")
    billing_panels(auth, "2023-12-01", "Суммы сходятся", 0, 0)
    query = ("SELECT * FROM mart_billing_dist WHERE billing_month BETWEEN '2023-11-01' "
             "AND '2024-01-01' ORDER BY billing_month, realty_id")
    before = ch(query)
    assert len(before.splitlines()) == 3000
    assert ch("SELECT count(), sum(charged), sum(paid), sum(debt) FROM mart_billing_dist "
              "WHERE billing_month='2023-11-01'").split() == ["1000", "97500000", "82000000", "15500000"]
    run_month(airflow, *november)
    assert ch(query) == before
    demo("demo-orphan")
    try:
        billing_panels(auth, "2023-11-01", "Проверить карантин", 1, 0)
        for attempt in range(2):
            run_month(airflow, *november, branch="quarantine")
            assert ch(query) == before
            assert ch("SELECT realty_id,user_id,price,invoice_deadline,created_at FROM bad_payments_dist "
                      "WHERE invoice_deadline='2023-12-10'") == "\t".join(map(str, DEMO.values()))
            billing_panels(auth, "2023-11-01", "Есть сироты", 1, 1)
            if attempt == 0:
                # Число операций прежнее. Следующий Clear должен восстановить сумму.
                ch(f"ALTER TABLE bad_payments UPDATE price = price - 1 WHERE {DEMO_WHERE} "
                   "SETTINGS mutations_sync=2", node=DEMO_NODE)
                billing_panels(auth, "2023-11-01", "Проверить карантин", 1, 1)
    finally:
        demo("demo-fix")
    billing_panels(auth, "2023-11-01", "Проверить карантин", 0, 1)
    run_month(airflow, *november)
    assert ch(query) == before
    billing_panels(auth, "2023-11-01", "Суммы сходятся", 0, 0)
    replica_counts = ch(
        f"SELECT hostName(), count() FROM clusterAllReplicas('energosbyt', {DB}.mart_billing) "
        "WHERE billing_month BETWEEN '2023-11-01' AND '2024-01-01' GROUP BY hostName()"
    )
    assert dict(row.split("\t") for row in replica_counts.splitlines()) == {
        f"energosbyt_ch{i}": "1002" if i <= 2 else "999" for i in range(1, 7)
    }
    print("PASS backfill, Clear, quarantine, repair, replicas and billing dashboard", flush=True)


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
    wait_for(lambda: ch("SELECT count() FROM fact_payments_dist") == "39600",
             60, "all payments arrived")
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
    auth = {"Authorization": "Basic " + base64.b64encode(credentials).decode()}
    sources = api(GRAFANA + "/api/datasources", auth)
    assert {source["type"] for source in sources} == {"prometheus", "grafana-clickhouse-datasource"}
    dashboard = api(GRAFANA + "/api/dashboards/uid/energosbyt-cluster", auth)["dashboard"]
    assert len(dashboard["panels"]) == 6
    frames = query_panels(auth, dashboard)
    assert len(frames) == 6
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

    billing(auth)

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
    if len(sys.argv) == 1:
        main()
    else:
        demo(sys.argv[1])
