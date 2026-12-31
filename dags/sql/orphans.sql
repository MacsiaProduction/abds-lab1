SELECT realty_id, user_id, price, invoice_deadline, created_at
FROM fact_payments_dist
WHERE toStartOfMonth(addMonths(invoice_deadline, -1)) = toDate(%(month)s)
  AND (realty_id, invoice_deadline) GLOBAL NOT IN (
      SELECT realty_id, deadline FROM fact_invoice_dist
      WHERE toStartOfMonth(addMonths(deadline, -1)) = toDate(%(month)s)
  )
