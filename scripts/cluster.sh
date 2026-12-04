#!/bin/sh
set -eu

if [ "${1:?Missing action}" = volumes ]; then
    # The images run as different unprivileged UIDs. Keep writes scoped to lab-owned directories.
    mkdir -p data volume/kafka volume/prometheus volume/grafana
    chmod 1777 volume/kafka volume/prometheus volume/grafana
    exit 0
fi

db=$(sed -n 's/^CLICKHOUSE_DATABASE=//p' .env.local)
case "$db" in
    ''|[0-9]*|*[!a-zA-Z0-9_]*) echo 'Invalid CLICKHOUSE_DATABASE' >&2; exit 1 ;;
esac
broker=energosbyt_kafka:9092

kafka() {
    docker compose exec -T energosbyt_kafka "$@"
}

keeper() {
    docker compose exec -T energosbyt_keeper1 clickhouse-keeper-client --host localhost --port 9181 "$@"
}

query() {
    node=$1
    shift
    docker compose exec -T "$node" clickhouse-client "$@"
}

for shard in 1 2 3; do
    server=energosbyt_ch$((2 * shard - 1))
    readings=gauges_shard$shard
    payments=payments_shard$shard
    readings_mv=mv_kafka_to_meter_readings_shard$shard
    payments_mv=mv_kafka_to_payments_shard$shard
    case "$1" in
        kafka-schema)
            for topic in "$readings" "$payments"; do
                kafka kafka-topics --bootstrap-server "$broker" --create --if-not-exists \
                    --partitions 1 --replication-factor 1 --topic "$topic"
            done
            query "$server" --multiquery <<SQL
CREATE TABLE IF NOT EXISTS $db.kafka_gauge_readings_shard$shard AS $db.fact_meter_readings
ENGINE = Kafka SETTINGS kafka_broker_list = '$broker', kafka_topic_list = '$readings',
    kafka_group_name = 'clickhouse_$readings', kafka_format = 'JSONEachRow', kafka_num_consumers = 1,
    kafka_max_block_size = 10000, kafka_flush_interval_ms = 1000;

CREATE MATERIALIZED VIEW IF NOT EXISTS $db.$readings_mv TO $db.fact_meter_readings AS
SELECT realty_id, user_id, tariff_id, gauge_id, reading_date, day_kw, night_kw, created_at
FROM $db.kafka_gauge_readings_shard$shard;

CREATE TABLE IF NOT EXISTS $db.kafka_payments_shard$shard AS $db.fact_payments
ENGINE = Kafka SETTINGS kafka_broker_list = '$broker', kafka_topic_list = '$payments',
    kafka_group_name = 'clickhouse_$payments', kafka_format = 'JSONEachRow', kafka_num_consumers = 1,
    kafka_max_block_size = 10000, kafka_flush_interval_ms = 1000;

CREATE MATERIALIZED VIEW IF NOT EXISTS $db.$payments_mv TO $db.fact_payments AS
SELECT realty_id, user_id, price, invoice_deadline, created_at FROM $db.kafka_payments_shard$shard;
SQL
            ;;
        stop-consumers)
            query "$server" --multiquery <<SQL
DROP VIEW IF EXISTS $db.$readings_mv SYNC;
DROP VIEW IF EXISTS $db.$payments_mv SYNC;
DROP TABLE IF EXISTS $db.kafka_gauge_readings_shard$shard SYNC;
DROP TABLE IF EXISTS $db.kafka_payments_shard$shard SYNC;
SQL
            ;;
        reset)
            for topic in "$readings" "$payments"; do
                kafka kafka-topics --bootstrap-server "$broker" --delete --if-exists --topic "$topic"
            done
            ;;
        *)
            echo "Unknown cluster action: $1" >&2
            exit 1
            ;;
    esac
done

if [ "$1" = reset ]; then
    for attempt in $(seq 1 30); do
        topics=$(kafka kafka-topics --bootstrap-server "$broker" --list)
        if printf '%s\n' "$topics" | grep -Eq '^(gauges|payments)_shard[123]$'; then
            sleep 2
            continue
        fi
        groups=$(kafka kafka-consumer-groups --bootstrap-server "$broker" --list)
        for group in $groups; do
            case "$group" in
                clickhouse_gauges_shard[123]|clickhouse_payments_shard[123])
                    kafka kafka-consumer-groups --bootstrap-server "$broker" --delete --group "$group"
                    ;;
            esac
        done
        groups=$(kafka kafka-consumer-groups --bootstrap-server "$broker" --list)
        zk=0
        if [ "$(query energosbyt_ch1 --query \
            "SELECT count() FROM system.zookeeper WHERE path = '/clickhouse' AND name = 'tables'")" = 1 ]; then
            zk=$(query energosbyt_ch1 --query \
                "SELECT coalesce(sum(numChildren), 0) FROM system.zookeeper WHERE path = '/clickhouse/tables' AND name IN ('1','2','3')")
        fi
        pending=$(query energosbyt_ch1 --query \
            "SELECT count() FROM system.distributed_ddl_queue WHERE cluster = 'energosbyt' AND status != 'Finished'")
        if ! printf '%s\n' "$groups" | grep -Eq '^clickhouse_(gauges|payments)_shard[123]$' &&
            [ "$zk" = 0 ] && [ "$pending" = 0 ]; then
            # The lab has its own Keeper. Retain the live DDL queue root and remove completed entries.
            entries=$(query energosbyt_ch1 --query \
                "SELECT DISTINCT entry FROM system.distributed_ddl_queue WHERE cluster = 'energosbyt' AND status = 'Finished'")
            for entry in $entries; do
                case "$entry" in
                    query-[0-9]*) printf 'rmr /clickhouse/task_queue/ddl/%s 100\ny\n' "$entry" | keeper ;;
                    *) echo "Unexpected DDL entry: $entry" >&2; exit 1 ;;
                esac
            done
            if [ "$(keeper --query 'exists /clickhouse/tables')" = 1 ]; then
                printf 'rmr /clickhouse/tables 100\ny\n' | keeper
            fi
            [ "$(keeper --query 'exists /clickhouse/tables')" = 0 ] || exit 1
            for entry in $entries; do
                [ "$(keeper --query "exists /clickhouse/task_queue/ddl/$entry")" = 0 ] || exit 1
            done
            exit 0
        fi
        sleep 2
    done
    echo 'Lab topics, groups, or Keeper state did not clear' >&2
    exit 1
fi
