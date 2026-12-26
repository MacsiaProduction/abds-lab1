ARG AIRFLOW_IMAGE
FROM ${AIRFLOW_IMAGE}
USER airflow
RUN pip install --no-cache-dir "apache-airflow==${AIRFLOW_VERSION}" "clickhouse-connect==1.14.0" && pip check
COPY --chmod=755 entrypoint.sh /start-billing
ENTRYPOINT ["/usr/bin/dumb-init", "--", "/start-billing"]
