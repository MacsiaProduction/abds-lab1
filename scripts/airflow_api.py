"""Общий клиент Airflow для Compose, сброса стенда и приёмки."""
import json
import os
import sys
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

DAG = "/api/v2/dags/energosbyt_billing"


def api(url, headers=None, body=None, method=None, timeout=45):
    data = None if body is None else json.dumps(body).encode()
    request = Request(url, data=data, headers=headers or {}, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urlopen(request, timeout=timeout) as response:
        payload = response.read()
        return json.loads(payload) if payload else None


class Airflow:
    def __init__(self, env, port):
        self.base = f"http://127.0.0.1:{port}"
        token = api(self.base + "/auth/token", body={
            "username": env["AIRFLOW_USER"], "password": env["AIRFLOW_PASSWORD"],
        }, timeout=5)["access_token"]
        self.headers = {"Authorization": f"Bearer {token}"}

    def dag(self, path="", body=None, method=None):
        return api(self.base + DAG + path, self.headers, body, method, timeout=10)

    def check(self):
        health = api(self.base + "/api/v2/monitor/health", timeout=5)
        for service in ("metadatabase", "scheduler", "dag_processor"):
            if health[service]["status"] != "healthy":
                raise RuntimeError(f"Unhealthy Airflow component: {service}")
        if self.dag()["has_import_errors"]:
            raise RuntimeError("DAG import failed")

    def busy(self):
        return self.dag("/dagRuns?state=running&state=queued&limit=1")["total_entries"] > 0

    def pause_idle(self):
        if self.busy():
            raise RuntimeError("Airflow has active runs. Wait for completion before teardown.")
        paused = self.dag()["is_paused"]
        if not paused:
            self.dag(body={"is_paused": True}, method="PATCH")
        if self.busy():
            if not paused:
                self.dag(body={"is_paused": False}, method="PATCH")
            raise RuntimeError("A run started during teardown. Retry after it completes.")


def main(action):
    if action == "pause":
        Airflow(os.environ, 8080).pause_idle()
        return
    deadline = time.monotonic() + (300 if action == "wait" else 0)
    while True:
        try:
            Airflow(os.environ, 8080).check()
            return
        except (URLError, TimeoutError, RuntimeError) as error:
            if time.monotonic() >= deadline:
                raise
            print(f"Waiting for Airflow: {error}", flush=True)
            time.sleep(3)


if __name__ == "__main__":
    main(sys.argv[1])
