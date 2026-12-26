CREATE DATABASE IF NOT EXISTS __DATABASE__ ON CLUSTER energosbyt;

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_realty ON CLUSTER energosbyt (
    id UInt64,
    address String,
    square UInt32,
    type String,
    number String,
    rooms UInt8,
    floor UInt8,
    porch UInt8,
    created_at DateTime
) ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/dim_realty', '{replica}') ORDER BY id;

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_gauges ON CLUSTER energosbyt (
    id UInt64,
    name String,
    country String,
    created_at DateTime
) ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/dim_gauges', '{replica}') ORDER BY id;

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_users ON CLUSTER energosbyt (
    id UInt64,
    fio String,
    phone String,
    phone_prev String,
    created_at DateTime,
    updated_at DateTime
) ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{shard}/dim_users', '{replica}', updated_at) ORDER BY id;

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_tariffs ON CLUSTER energosbyt (
    id UInt64,
    name String,
    price_day_kwph UInt32,
    price_night_kwph UInt32,
    valid_from DateTime,
    valid_to DateTime,
    created_at DateTime,
    updated_at DateTime
) ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{shard}/dim_tariffs', '{replica}', updated_at) ORDER BY (id, valid_from);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_gauge_bindings ON CLUSTER energosbyt (
    gauge_id UInt64,
    realty_id UInt64,
    created_at DateTime,
    sign Int8,
    version UInt64
) ENGINE = ReplicatedVersionedCollapsingMergeTree('/clickhouse/tables/{shard}/fact_gauge_bindings', '{replica}', sign, version) ORDER BY (realty_id, gauge_id);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_meter_readings ON CLUSTER energosbyt (
    realty_id UInt64,
    user_id UInt64,
    tariff_id UInt64,
    gauge_id UInt64,
    reading_date Date,
    day_kw UInt32,
    night_kw UInt32,
    created_at DateTime
) ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{shard}/fact_meter_readings', '{replica}', created_at)
ORDER BY (realty_id, reading_date)
SETTINGS min_parts_to_merge_at_once = 16, min_age_to_force_merge_seconds = 60;

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_invoice ON CLUSTER energosbyt (
    realty_id UInt64,
    user_id UInt64,
    tariff_id UInt64,
    gauge_id UInt64,
    day_kw UInt32,
    night_kw UInt32,
    price UInt64,
    deadline Date,
    created_at DateTime
) ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/fact_invoice', '{replica}') ORDER BY (realty_id, created_at);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_payments ON CLUSTER energosbyt (
    realty_id UInt64,
    user_id UInt64,
    price UInt64,
    invoice_deadline Date,
    created_at DateTime
) ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/fact_payments', '{replica}') ORDER BY (realty_id, created_at);

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_realty_dist ON CLUSTER energosbyt AS __DATABASE__.dim_realty
ENGINE = Distributed('energosbyt', __DATABASE__, dim_realty, (id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_gauges_dist ON CLUSTER energosbyt AS __DATABASE__.dim_gauges
ENGINE = Distributed('energosbyt', __DATABASE__, dim_gauges, (id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_users_dist ON CLUSTER energosbyt AS __DATABASE__.dim_users
ENGINE = Distributed('energosbyt', __DATABASE__, dim_users, (id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.dim_tariffs_dist ON CLUSTER energosbyt AS __DATABASE__.dim_tariffs
ENGINE = Distributed('energosbyt', __DATABASE__, dim_tariffs, (id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_gauge_bindings_dist ON CLUSTER energosbyt AS __DATABASE__.fact_gauge_bindings
ENGINE = Distributed('energosbyt', __DATABASE__, fact_gauge_bindings, (realty_id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_meter_readings_dist ON CLUSTER energosbyt AS __DATABASE__.fact_meter_readings
ENGINE = Distributed('energosbyt', __DATABASE__, fact_meter_readings, (realty_id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_invoice_dist ON CLUSTER energosbyt AS __DATABASE__.fact_invoice
ENGINE = Distributed('energosbyt', __DATABASE__, fact_invoice, (realty_id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.fact_payments_dist ON CLUSTER energosbyt AS __DATABASE__.fact_payments
ENGINE = Distributed('energosbyt', __DATABASE__, fact_payments, (realty_id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.mart_billing ON CLUSTER energosbyt (
    billing_month Date,
    realty_id UInt64,
    address String,
    charged UInt64,
    paid UInt64,
    debt Int64
) ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/mart_billing', '{replica}')
PARTITION BY toYYYYMM(billing_month)
ORDER BY realty_id;

CREATE TABLE IF NOT EXISTS __DATABASE__.bad_payments ON CLUSTER energosbyt (
    realty_id UInt64,
    user_id UInt64,
    price UInt64,
    invoice_deadline Date,
    created_at DateTime,
    quarantined_at DateTime
) ENGINE = ReplicatedMergeTree('/clickhouse/tables/{shard}/bad_payments', '{replica}')
PARTITION BY toYYYYMM(addMonths(invoice_deadline, -1))
ORDER BY (realty_id, invoice_deadline, created_at);

CREATE TABLE IF NOT EXISTS __DATABASE__.mart_billing_dist ON CLUSTER energosbyt AS __DATABASE__.mart_billing
ENGINE = Distributed('energosbyt', __DATABASE__, mart_billing, (realty_id - 1) % 3);

CREATE TABLE IF NOT EXISTS __DATABASE__.bad_payments_dist ON CLUSTER energosbyt AS __DATABASE__.bad_payments
ENGINE = Distributed('energosbyt', __DATABASE__, bad_payments, (realty_id - 1) % 3);

CREATE OR REPLACE VIEW __DATABASE__.billing_checks ON CLUSTER energosbyt AS
WITH operations AS (
    SELECT realty_id, deadline AS due, user_id, price, created_at, 1 AS bills, 0 AS payments, 0 AS held
    FROM __DATABASE__.fact_invoice_dist
    UNION ALL
    SELECT realty_id, invoice_deadline, user_id, price, created_at, 0, 1, 0
    FROM __DATABASE__.fact_payments_dist
    UNION ALL
    SELECT realty_id, invoice_deadline, user_id, price, created_at, 0, 0, 1
    FROM __DATABASE__.bad_payments_dist
), by_operation AS (
    -- Сравниваем и состав платежей, и число одинаковых операций.
    SELECT realty_id, due, price, sum(bills) AS n, sum(payments) AS ops, sum(held) AS stored_ops
    FROM operations GROUP BY realty_id, due, user_id, price, created_at
), by_due AS (
    SELECT realty_id, due, sum(n) AS invoice_count, sum(ops) AS transfers, sum(stored_ops) AS captured,
           sum(toInt64(price) * toInt64(n)) AS billed, sum(toInt64(price) * toInt64(ops)) AS money,
           max(ops <> stored_ops) AS different
    FROM by_operation GROUP BY realty_id, due
), differences AS (
    SELECT toStartOfMonth(addMonths(due, -1)) AS billing_month, realty_id, invoice_count AS bills, 0 AS stored,
           -billed AS charge, CASE WHEN invoice_count > 0 THEN -money ELSE 0 END AS payment,
           0 AS balance, 0 AS blank, CASE WHEN invoice_count = 0 THEN transfers ELSE 0 END AS lost,
           captured, CASE WHEN invoice_count = 0 THEN different ELSE captured > 0 END AS wrong_quarantine
    FROM by_due
    UNION ALL
    SELECT billing_month, realty_id, 0, 1, toInt64(charged), toInt64(paid),
           debt - toInt64(charged) + toInt64(paid), CASE WHEN address = '' THEN 1 ELSE 0 END, 0, 0, 0
    FROM __DATABASE__.mart_billing_dist
), totals AS (
    -- Ошибки разных объектов не должны погасить друг друга.
    SELECT billing_month, realty_id, sum(bills) AS invoices, sum(stored) AS copies,
           sum(charge) AS d_charge, sum(payment) AS d_paid, sum(balance) AS d_debt,
           sum(blank) AS missing_addr, sum(lost) AS orphans, sum(captured) AS in_q,
           max(wrong_quarantine) AS quarantine_error
    FROM differences GROUP BY billing_month, realty_id
), checks AS (
    SELECT *, (invoices <> copies OR invoices > 1 OR d_charge <> 0 OR d_paid <> 0
               OR d_debt <> 0 OR missing_addr > 0) AS mart_error
    FROM totals
)
SELECT *, (mart_error OR quarantine_error) AS mismatch FROM checks;
