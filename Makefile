.PHONY: run rund services stop clean schema kafka-schema gen load setup teardown streamer-start streamer-stop
.DEFAULT_GOAL = run

run:
	sh scripts/cluster.sh volumes
	docker compose up -d --build --wait --wait-timeout 180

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

teardown: streamer-stop
	sh scripts/cluster.sh stop-consumers
	docker compose run --rm --no-deps app teardown
	sh scripts/cluster.sh reset
