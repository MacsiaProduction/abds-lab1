#!/bin/bash
set -euo pipefail
cd /opt/airflow
umask 077
export AIRFLOW__API_AUTH__JWT_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export AIRFLOW__API__SECRET_KEY="$AIRFLOW__API_AUTH__JWT_SECRET"

python - <<'PY'
import json
from os import environ as env
from pathlib import Path

Path("passwords.json").write_text(json.dumps({env["AIRFLOW_USER"]: env["AIRFLOW_PASSWORD"]}))
Path("connections.json").write_text(json.dumps({"energosbyt_ch": {
    "conn_type": "generic",
    "host": env["CLICKHOUSE_HOST"],
    "port": int(env["CLICKHOUSE_HTTP_PORT"]),
    "login": env["CLICKHOUSE_USER"],
    "password": env["CLICKHOUSE_PASSWORD"],
    "schema": env["CLICKHOUSE_DATABASE"],
}}))
PY

airflow db migrate
airflow connections import --overwrite connections.json
airflow dag-processor &
airflow scheduler &
airflow api-server --host 0.0.0.0 --port 8080 &
wait -n
exit 1
