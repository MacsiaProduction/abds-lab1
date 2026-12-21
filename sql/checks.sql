SELECT throwIf((SELECT count() FROM dim_realty_dist) != 1000, 'dim_realty count');
SELECT throwIf((SELECT count() FROM dim_users_dist FINAL) != 1000, 'dim_users count');
SELECT throwIf((SELECT count() FROM dim_gauges_dist) != 1100, 'dim_gauges count');
SELECT throwIf((SELECT count() FROM fact_invoice_dist) != 36000, 'invoice count');
SELECT throwIf((SELECT count() FROM dim_tariffs_dist FINAL WHERE id = 1) != 2, 'SCD2 intervals');
SELECT throwIf((SELECT count() FROM fact_gauge_bindings_dist FINAL) != 1000, 'active binding count');
SELECT throwIf((SELECT count() FROM fact_gauge_bindings_dist FINAL WHERE version >= 2) != 100, 'replacement count');
SELECT throwIf(count() != 0, 'multiple active gauges') FROM (
    SELECT realty_id FROM fact_gauge_bindings_dist FINAL GROUP BY realty_id HAVING count() != 1
);
SELECT throwIf(count() != 0, 'historical invoice price') FROM fact_invoice_dist
WHERE price != toUInt64(day_kw) * if(created_at < '2025-11-01 00:00:00', 500, 620)
             + toUInt64(night_kw) * if(created_at < '2025-11-01 00:00:00', 250, 310);
