"""Проверки в образе Airflow без подключения к кластеру."""
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

from airflow.exceptions import AirflowException, AirflowFailException
from clickhouse_connect.driver.exceptions import OperationalError

import energosbyt_billing as billing
from airflow_api import Airflow


class BillingTest(unittest.TestCase):
    def test_graph(self):
        dag = billing.energosbyt_billing
        self.assertEqual(dag.get_task("pick_path").downstream_task_ids, {"publish", "quarantine"})
        self.assertEqual(dag.get_task("summary").upstream_task_ids, {"publish", "quarantine"})
        self.assertEqual(dag.get_task("summary").trigger_rule, "none_failed_min_one_success")
        self.assertEqual(dag.get_task("validate_billing").retries, 2)

    def test_calendar(self):
        start = datetime(2023, 12, 11, tzinfo=timezone.utc)
        end = datetime(2024, 1, 11, tzinfo=timezone.utc)
        self.assertEqual(billing.billing_month(start, end), "2023-12-01")
        for a, b in [(None, None), (end, start), (start, end.replace(hour=1)),
                     (start.replace(day=10), end), (start, end.replace(month=2)),
                     (start.replace(tzinfo=None), end), (start, end.replace(tzinfo=None))]:
            with self.subTest(a=a, b=b), self.assertRaises(AirflowFailException):
                billing.billing_month(a, b)

    def test_invalid_totals(self):
        row = [2, 2, 100, 110, 0, 2, 100, 110]
        self.assertEqual(billing.check_totals("2023-11-01", row),
                         {"month": "2023-11-01", "charged": 100, "paid": 110})
        for column in range(len(row)):
            broken = row.copy()
            broken[column] += 1
            with self.subTest(column=column), self.assertRaises(AirflowException):
                billing.check_totals("2023-11-01", broken)

    def test_branch_and_summary(self):
        dag = billing.energosbyt_billing
        for count, name in [(0, "publish"), (1, "quarantine")]:
            report = {"month": "2023-11-01", "orphans": count, "charged": 100, "paid": 110}
            ti = Mock()
            old = "publish" if count else "quarantine"
            outputs = {(name, "return_value"): report, (old, "return_value"): {"orphans": 1 - count}}
            ti.xcom_pull.side_effect = lambda task_ids, key="return_value": outputs.get((task_ids, key))
            with patch.object(billing, "get_current_context", return_value={"ti": ti, "run_id": "test"}):
                with self.assertRaises(AirflowException):
                    dag.get_task("summary").python_callable()
                self.assertEqual(dag.get_task("pick_path").python_callable(report), name)
                ti.xcom_push.assert_called_once_with(key="selected_branch", value=name)
                outputs["pick_path", "selected_branch"] = name
                self.assertEqual(dag.get_task("summary").python_callable(), report)

    def test_quarantine_replaces_only_existing_partition(self):
        for held, insert, commands in [(0, None, []), (1, None, ["ALTER"]),
                                       (0, "INSERT", ["INSERT"]), (1, "INSERT", ["ALTER", "INSERT"])]:
            db = Mock()
            db.query.side_effect = [Mock(first_row=(0, 0, 6)), Mock(first_row=(held,))]
            billing.rebuild(db, "bad_payments", "2023-11-01", insert)
            self.assertEqual([call.args[0].split()[0] for call in db.command.call_args_list], commands)

    def test_pending_work_blocks_drop(self):
        for state in [(1, 0, 6), (0, 1, 6), (0, 0, 5)]:
            db = Mock()
            db.query.return_value.first_row = state
            with self.assertRaises(AirflowException):
                billing.rebuild(db, "mart_billing", "2023-11-01", "INSERT")
            db.command.assert_not_called()

    def test_uncertain_insert_is_not_replayed(self):
        db = Mock()
        db.query.return_value.first_row = (0, 0, 6)
        db.command.side_effect = [None, OperationalError("connection closed")]
        with self.assertRaises(AirflowFailException):
            billing.rebuild(db, "mart_billing", "2023-11-01", "INSERT")
        self.assertEqual(db.command.call_count, 2)
        self.assertIn("DROP PARTITION 202311", db.command.call_args_list[0].args[0])

    def test_teardown_race_resumes_scheduling(self):
        airflow = Mock()
        airflow.busy.side_effect = [False, True]
        airflow.dag.return_value = {"is_paused": False}
        with self.assertRaises(RuntimeError):
            Airflow.pause_idle(airflow)
        self.assertEqual([call.kwargs["body"]["is_paused"] for call in airflow.dag.call_args_list[1:]],
                         [True, False])


if __name__ == "__main__":
    unittest.main()
