WITH toDate(%(month)s) AS m,
    invoices AS (
        SELECT realty_id, deadline, price FROM fact_invoice_dist
        WHERE toStartOfMonth(addMonths(deadline, -1)) = m
    )
SELECT count() AS rows_in_mart, uniqExact(realty_id) AS objects,
       sum(charged) AS total_charged, sum(paid) AS total_paid,
       countIf(empty(address) OR debt != toInt64(charged) - toInt64(paid)) AS invalid,
       (SELECT uniqExact(realty_id) FROM invoices) AS expected_objects,
       (SELECT sum(price) FROM invoices) AS expected_charge,
       (SELECT sum(price) FROM fact_payments_dist
        WHERE toStartOfMonth(addMonths(invoice_deadline, -1)) = m
          AND (realty_id, invoice_deadline) GLOBAL IN (SELECT realty_id, deadline FROM invoices)
       ) AS expected_paid
FROM mart_billing_dist
WHERE billing_month = m
