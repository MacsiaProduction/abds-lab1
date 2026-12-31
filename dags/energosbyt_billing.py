"""Ежемесячная сверка счетов и платежей ЭнергоСбыта."""
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from airflow.exceptions import AirflowException, AirflowFailException
from airflow.sdk import Connection, dag, get_current_context, task

MOSCOW = ZoneInfo("Europe/Moscow")
LOG = logging.getLogger(__name__)


def billing_month(start, end):
    if not start or not end or start.tzinfo is None or end.tzinfo is None:
        raise AirflowFailException("A timezone-aware billing interval is required")
    start = start.astimezone(MOSCOW)
    month = date(start.year, start.month, 1)
    following = (month + timedelta(days=31)).replace(day=1)
    if (start != datetime(month.year, month.month, 11, 3, tzinfo=MOSCOW)
            or end != datetime(following.year, following.month, 11, 3, tzinfo=MOSCOW)):
        raise AirflowFailException(f"Invalid billing interval: {start} .. {end}")
    return month.isoformat()


def client():
    import clickhouse_connect

    conn = Connection.get("energosbyt_ch")
    return clickhouse_connect.get_client(
        host=conn.host, port=conn.port, username=conn.login, password=conn.password or "",
        database=conn.schema, send_receive_timeout=60,
    )


def sql(name):
    return (Path(__file__).parent / "sql" / f"{name}.sql").read_text(encoding="utf-8").strip()


def quarantined(db, month):
    return db.query(
        "SELECT count() FROM bad_payments_dist "
        "WHERE toStartOfMonth(addMonths(invoice_deadline, -1)) = toDate(%(month)s)",
        parameters={"month": month},
    ).first_row[0]


def rebuild(db, table, month, insert):
    from clickhouse_connect.driver.exceptions import OperationalError

    if table not in ("mart_billing", "bad_payments"):
        raise ValueError(table)
    partition = date.fromisoformat(month).strftime("%Y%m")
    # После обрыва предыдущей попытки DDL или вставка могут ещё выполняться.
    busy = db.query("""
        SELECT
          (SELECT count() FROM clusterAllReplicas('energosbyt', system.processes)
           WHERE startsWith(initial_query_id, 'billing-')),
          (SELECT count() FROM system.distributed_ddl_queue
           WHERE cluster = 'energosbyt' AND status != 'Finished' AND position(query, %(table)s) > 0),
          (SELECT count() FROM clusterAllReplicas('energosbyt', system.replicas)
           WHERE database = %(database)s AND table = %(table)s
             AND queue_size = 0 AND is_readonly = 0 AND active_replicas = 2)
        """, parameters={"table": table, "database": db.database}).first_row
    if tuple(busy) != (0, 0, 6):
        raise AirflowException(f"{table} not ready (writes, DDL, healthy replicas): {busy}")

    def write(statement, **settings):
        query_id = f"billing-{table}-{partition}-{uuid4().hex}"
        LOG.info("ClickHouse query_id=%s", query_id)
        try:
            db.command(statement, parameters={"month": month},
                       settings={"query_id": query_id, **settings})
        except (OperationalError, TimeoutError, ConnectionError) as exc:
            raise AirflowFailException(f"Check {query_id} before Clear") from exc

    # После исправления фактов убираем старый карантин только за этот месяц.
    if table == "mart_billing" or quarantined(db, month):
        write(f"ALTER TABLE {table} ON CLUSTER energosbyt DROP PARTITION {partition}",
              alter_sync=2, distributed_ddl_task_timeout=40)
    if insert:
        write(insert, distributed_foreground_insert=1, insert_quorum=2, insert_quorum_timeout=20000)


def check_totals(month, row):
    count, objects, charged, paid, invalid, expected_objects, expected_charge, expected_paid = row
    if count != objects or objects != expected_objects or invalid or charged != expected_charge:
        raise AirflowException(
            f"{month}: rows={count}, objects={objects}, expected_objects={expected_objects}, invalid={invalid}, "
            f"charged={charged}, expected={expected_charge}"
        )
    if paid != expected_paid:
        raise AirflowException(
            f"{month}: paid={paid}, matched={expected_paid}. Check late payments and Clear the full run."
        )
    return {"month": month, "charged": charged, "paid": paid}


@dag(
    dag_id="energosbyt_billing",
    schedule="0 3 11 * *",
    start_date=datetime(2023, 11, 1, tzinfo=MOSCOW),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(seconds=15)},
)
def billing():
    @task
    def refresh_billing_month():
        ctx = get_current_context()
        month = billing_month(ctx.get("data_interval_start"), ctx.get("data_interval_end"))
        with client() as db:
            rebuild(db, "mart_billing", month, sql("refresh"))
        return month

    @task
    def validate_billing(month):
        params = {"month": month}
        with client() as db:
            report = check_totals(month, db.query(sql("validate"), parameters=params).first_row)
            report["orphans"] = db.query(f"SELECT count() FROM ({sql('orphans')})", parameters=params).first_row[0]
        return report

    @task.branch
    def pick_path(report):
        branch = "quarantine" if report["orphans"] else "publish"
        # В Airflow 3.1 при пропуске второй ветки return_value может не записаться.
        get_current_context()["ti"].xcom_push(key="selected_branch", value=branch)
        return branch

    @task
    def quarantine(report):
        month = report["month"]
        with client() as db:
            rebuild(db, "bad_payments", month,
                    f"INSERT INTO bad_payments_dist SELECT *, now() FROM ({sql('orphans')})")
            stored = quarantined(db, month)
            if stored != report["orphans"]:
                raise AirflowException(f"{month}: quarantined={stored}, expected={report['orphans']}")
        return report

    @task
    def publish(report):
        with client() as db:
            rebuild(db, "bad_payments", report["month"], insert=None)
        LOG.info("Витрина месяца %s опубликована", report["month"])
        return report

    @task(trigger_rule="none_failed_min_one_success")
    def summary():
        ctx = get_current_context()
        pull = ctx["ti"].xcom_pull
        branch = pull(task_ids="pick_path", key="selected_branch")
        if not branch:
            raise AirflowException("Missing branch selection")
        report = pull(task_ids=branch)
        if not report:
            raise AirflowException(f"Missing report from {branch}")
        LOG.info("run=%s branch=%s billing=%s", ctx["run_id"], branch, report)
        return report

    report = validate_billing(refresh_billing_month())
    branches = [publish(report), quarantine(report)]
    pick_path(report) >> branches
    branches >> summary()


energosbyt_billing = billing()
