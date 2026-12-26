INSERT INTO mart_billing_dist (billing_month, realty_id, address, charged, paid, debt)
WITH toDate(%(month)s) AS m
SELECT m, i.realty_id, r.address, i.price, ifNull(p.amount, 0),
       toInt64(i.price) - toInt64(ifNull(p.amount, 0))
FROM fact_invoice_dist AS i
GLOBAL LEFT JOIN (
    SELECT realty_id, invoice_deadline, sum(price) AS amount
    FROM fact_payments_dist
    WHERE toStartOfMonth(addMonths(invoice_deadline, -1)) = m
    GROUP BY realty_id, invoice_deadline
) AS p ON i.realty_id = p.realty_id AND i.deadline = p.invoice_deadline
GLOBAL LEFT JOIN (SELECT id, address FROM dim_realty_dist) AS r ON i.realty_id = r.id
WHERE toStartOfMonth(addMonths(i.deadline, -1)) = m
