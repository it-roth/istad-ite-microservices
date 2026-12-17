FROM alpine:3.21 AS iceberg-connector

ARG ICEBERG_CONNECT_VERSION=0.6.19

RUN apk add --no-cache ca-certificates curl unzip \
    && mkdir -p /opt/iceberg \
    && curl --fail --location --silent --show-error \
      "https://github.com/databricks/iceberg-kafka-connect/releases/download/v${ICEBERG_CONNECT_VERSION}/iceberg-kafka-connect-runtime-${ICEBERG_CONNECT_VERSION}.zip" \
      --output /tmp/iceberg-kafka-connect.zip \
    && unzip -j /tmp/iceberg-kafka-connect.zip '*.jar' -d /opt/iceberg \
    && test -n "$(find /opt/iceberg -name '*iceberg*kafka*connect*.jar' -print -quit)"

FROM quay.io/debezium/connect:2.7.3.Final

COPY --from=iceberg-connector /opt/iceberg/ /kafka/connect/iceberg/
