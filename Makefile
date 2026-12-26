.PHONY: run rund services stop clean schema kafka-schema gen load setup teardown streamer-start streamer-stop airflow-wait demo-orphan demo-fix billing-test e2e
.DEFAULT_GOAL = run

run:
	sh scripts/cluster.sh volumes
	docker compose up -d --build --wait --wait-timeout 300

rund:
	sh scripts/cluster.sh volumes
	docker compose up --build

services:
	docker compose ps

stop:
	docker compose down

clean:
	docker compose down -v

schema:
	docker compose run --rm --no-deps app schema

kafka-schema:
	sh scripts/cluster.sh kafka-schema

gen:
	docker compose run --rm --no-deps app gen

load:
	docker compose run --rm --no-deps app load

setup:
	$(MAKE) schema
	$(MAKE) kafka-schema
	$(MAKE) gen
	$(MAKE) load

streamer-start:
	docker compose up -d --no-deps streamer

streamer-stop:
	docker compose --profile stream stop -t 10 streamer

airflow-wait:
	docker compose exec -T energosbyt_airflow python /opt/airflow/airflow_api.py wait

demo-orphan demo-fix:
	python3 scripts/e2e.py $@

billing-test:
	docker compose exec -T -e PYTHONPATH=/opt/airflow/dags:/opt/airflow energosbyt_airflow python - < scripts/test_billing.py

e2e: airflow-wait billing-test
	python3 scripts/e2e.py

teardown:
	docker compose exec -T energosbyt_airflow python /opt/airflow/airflow_api.py pause
	$(MAKE) streamer-stop
	sh scripts/cluster.sh stop-consumers
	docker compose run --rm --no-deps app teardown
	sh scripts/cluster.sh reset
