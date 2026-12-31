INSERT INTO mart_billing_dist (billing_month, realty_id, address, charged, paid, debt)
WITH toDate(%(month)s) AS m
SELECT m, i.realty_id, r.address, sum(i.amount) AS charged, sum(ifNull(p.amount, 0)) AS paid,
       toInt64(charged) - toInt64(paid)
FROM (
    SELECT realty_id, deadline, sum(price) AS amount
    FROM fact_invoice_dist
    WHERE toStartOfMonth(addMonths(deadline, -1)) = m
    GROUP BY realty_id, deadline
) AS i
GLOBAL LEFT JOIN (
    SELECT realty_id, invoice_deadline, sum(price) AS amount
    FROM fact_payments_dist
    WHERE toStartOfMonth(addMonths(invoice_deadline, -1)) = m
    GROUP BY realty_id, invoice_deadline
) AS p ON i.realty_id = p.realty_id AND i.deadline = p.invoice_deadline
GLOBAL LEFT JOIN (SELECT id, address FROM dim_realty_dist) AS r ON i.realty_id = r.id
GROUP BY i.realty_id, r.address
