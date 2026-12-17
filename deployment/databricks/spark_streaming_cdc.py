# Databricks notebook source
# Flow 2: Business PostgreSQL Debezium CDC from Kafka to Bronze and Silver.
# Import this file as a Databricks notebook and run it on writable notebook compute.

# COMMAND ----------

from pyspark.sql import functions as F
from pyspark.sql import types as T
from pyspark.sql.window import Window
import re


def _widget(name, default, label):
    try:
        dbutils.widgets.get(name)
    except Exception:
        dbutils.widgets.text(name, default, label)


_widget("kafka_topic", "businesscdc.public.businesses", "Debezium topic")
_widget("starting_offsets", "earliest", "Starting offsets (earliest/latest)")
_widget("catalog", "workspace", "Target catalog")
_widget("schema", "default", "Target schema")
_widget("checkpoint_volume", "cdc_checkpoints", "Checkpoint volume")
_widget("kafka_security_protocol", "SASL_SSL", "Kafka security protocol")
_widget("kafka_sasl_mechanism", "PLAIN", "Kafka SASL mechanism")
_widget("kafka_secret_scope", "flow2-kafka", "Kafka credential secret scope")
_widget("kafka_username_secret", "username", "Kafka username secret key")
_widget("kafka_password_secret", "password", "Kafka password secret key")
_widget("kafka_tls_secret_scope", "flow2-kafka", "Kafka TLS certificate secret scope")
_widget("kafka_tls_certificate_secret", "tls-cert", "Kafka TLS certificate secret key")


def _identifier(value):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"Invalid SQL identifier: {value!r}")
    return f"`{value}`"


bootstrap_servers = "wlshy-117-20-113-169.run.pinggy-free.link:36815"
if "://" in bootstrap_servers:
    scheme, bootstrap_servers = bootstrap_servers.split("://", 1)
    if scheme.lower() != "tcp":
        raise ValueError(
            "Kafka bootstrap servers must be hostname:port, without a URL scheme."
        )
bootstrap_servers = bootstrap_servers.strip().rstrip("/")
if not re.fullmatch(r"[^:/\s]+:\d{1,5}", bootstrap_servers):
    raise ValueError(
        "Invalid Kafka bootstrap server. Enter only hostname:port, "
        "for example iyhcw-117-20-113-169.run.pinggy-free.link:46385 "
        "(without tcp://)."
    )
bootstrap_host, bootstrap_port = bootstrap_servers.rsplit(":", 1)
if not 1 <= int(bootstrap_port) <= 65535:
    raise ValueError("Kafka bootstrap port must be between 1 and 65535.")
print(f"Kafka bootstrap server: {bootstrap_servers}")
topic = dbutils.widgets.get("kafka_topic").strip()
starting_offsets = dbutils.widgets.get("starting_offsets").strip()
catalog = dbutils.widgets.get("catalog").strip()
schema = dbutils.widgets.get("schema").strip()
checkpoint_volume = dbutils.widgets.get("checkpoint_volume").strip()
security_protocol = dbutils.widgets.get("kafka_security_protocol").strip().upper()

if not bootstrap_servers or bootstrap_servers.startswith("REPLACE_"):
    raise ValueError(
        "Set Kafka bootstrap servers to an address reachable from Databricks. "
        "localhost and Docker service names are not reachable from cloud compute."
    )
if not topic:
    raise ValueError("Kafka topic cannot be empty.")
if starting_offsets not in {"earliest", "latest"}:
    raise ValueError("starting_offsets must be earliest or latest.")
if security_protocol not in {"PLAINTEXT", "SSL", "SASL_SSL", "SASL_PLAINTEXT"}:
    raise ValueError("Unsupported Kafka security protocol.")

catalog_sql = _identifier(catalog)
schema_sql = _identifier(schema)
volume_sql = _identifier(checkpoint_volume)
bronze_table_name = "businesses_bronze"
silver_table_name = "businesses_silver"
bronze_table = f"{catalog_sql}.{schema_sql}.{_identifier(bronze_table_name)}"
silver_table = f"{catalog_sql}.{schema_sql}.{_identifier(silver_table_name)}"

# A Unity Catalog Volume keeps Structured Streaming checkpoints durable.
spark.sql(f"CREATE VOLUME IF NOT EXISTS {catalog_sql}.{schema_sql}.{volume_sql}")
checkpoint_root = (
    f"/Volumes/{catalog}/{schema}/{checkpoint_volume}/businesses_flow2"
)

spark.sql(
    f"""
    CREATE TABLE IF NOT EXISTS {bronze_table} (
      event_id STRING NOT NULL,
      kafka_topic STRING,
      kafka_partition INT,
      kafka_offset BIGINT,
      kafka_timestamp TIMESTAMP,
      operation STRING,
      source_database STRING,
      source_schema STRING,
      source_table STRING,
      key_json STRING,
      before_json STRING,
      after_json STRING,
      raw_event_json STRING,
      ingested_at TIMESTAMP
    ) USING DELTA
    """
)

spark.sql(
    f"""
    CREATE TABLE IF NOT EXISTS {silver_table} (
      business_id STRING NOT NULL,
      product_id STRING,
      business_active BOOLEAN,
      product_name STRING,
      product_price DECIMAL(12,2),
      source_database STRING,
      source_schema STRING,
      source_table STRING,
      kafka_topic STRING,
      kafka_partition INT,
      kafka_offset BIGINT,
      last_operation STRING,
      is_deleted BOOLEAN,
      updated_at TIMESTAMP
    ) USING DELTA
    """
)


# COMMAND ----------

source_schema = T.StructType(
    [
        T.StructField(
            "payload",
            T.StructType(
                [
                    T.StructField(
                        "before",
                        T.StructType(
                            [
                                T.StructField("business_id", T.StringType()),
                                T.StructField("product_id", T.StringType()),
                                T.StructField("business_active", T.BooleanType()),
                                T.StructField("product_name", T.StringType()),
                                T.StructField("product_price", T.StringType()),
                            ]
                        ),
                    ),
                    T.StructField(
                        "after",
                        T.StructType(
                            [
                                T.StructField("business_id", T.StringType()),
                                T.StructField("product_id", T.StringType()),
                                T.StructField("business_active", T.BooleanType()),
                                T.StructField("product_name", T.StringType()),
                                T.StructField("product_price", T.StringType()),
                            ]
                        ),
                    ),
                    T.StructField(
                        "source",
                        T.StructType(
                            [
                                T.StructField("db", T.StringType()),
                                T.StructField("schema", T.StringType()),
                                T.StructField("table", T.StringType()),
                            ]
                        ),
                    ),
                    T.StructField("op", T.StringType()),
                ]
            ),
        )
    ]
)

key_schema = T.StructType(
    [
        T.StructField(
            "payload",
            T.StructType([T.StructField("business_id", T.StringType())]),
        )
    ]
)

kafka_options = {
    "kafka.bootstrap.servers": bootstrap_servers,
    "subscribe": topic,
    "startingOffsets": starting_offsets,
    "failOnDataLoss": "true",
}

if security_protocol != "PLAINTEXT":
    kafka_options["kafka.security.protocol"] = security_protocol
    if security_protocol in {"SSL", "SASL_SSL"}:
        tls_scope = dbutils.widgets.get("kafka_tls_secret_scope").strip()
        tls_certificate_key = dbutils.widgets.get(
            "kafka_tls_certificate_secret"
        ).strip()
        if not tls_scope or not tls_certificate_key:
            raise ValueError(
                "For TLS Kafka, set a Databricks secret scope/key containing "
                "the trusted CA certificate in PEM format."
            )
        tls_certificate = dbutils.secrets.get(
            scope=tls_scope, key=tls_certificate_key
        ).strip()
        if "-----BEGIN CERTIFICATE-----" not in tls_certificate:
            raise ValueError(
                "The Kafka TLS secret must contain a PEM certificate."
            )
        kafka_options["kafka.ssl.truststore.type"] = "PEM"
        kafka_options["kafka.ssl.truststore.certificates"] = tls_certificate
    if security_protocol.startswith("SASL_"):
        mechanism = dbutils.widgets.get("kafka_sasl_mechanism").strip()
        scope = dbutils.widgets.get("kafka_secret_scope").strip()
        username_key = dbutils.widgets.get("kafka_username_secret").strip()
        password_key = dbutils.widgets.get("kafka_password_secret").strip()
        if not all((mechanism, scope, username_key, password_key)):
            raise ValueError(
                "For SASL Kafka, set the mechanism and Databricks secret "
                "scope/key widgets. Never put Kafka credentials in notebook code."
            )
        username = dbutils.secrets.get(scope=scope, key=username_key)
        password = dbutils.secrets.get(scope=scope, key=password_key)
        escaped_username = username.replace("\\", "\\\\").replace('"', '\\"')
        escaped_password = password.replace("\\", "\\\\").replace('"', '\\"')
        if mechanism.upper() == "PLAIN":
            login_module = (
                "kafkashaded.org.apache.kafka.common.security.plain."
                "PlainLoginModule"
            )
        elif mechanism.upper() in {"SCRAM-SHA-256", "SCRAM-SHA-512"}:
            login_module = (
                "kafkashaded.org.apache.kafka.common.security.scram."
                "ScramLoginModule"
            )
        else:
            raise ValueError(
                "Supported SASL mechanisms are PLAIN, SCRAM-SHA-256, "
                "and SCRAM-SHA-512."
            )
        kafka_options["kafka.sasl.mechanism"] = mechanism
        kafka_options["kafka.sasl.jaas.config"] = (
            f"{login_module} required "
            f'username="{escaped_username}" password="{escaped_password}";'
        )

kafka_stream = (
    spark.readStream.format("kafka")
    .options(**kafka_options)
    .load()
)

decoded = (
    kafka_stream.select(
        F.col("topic").alias("kafka_topic"),
        F.col("partition").alias("kafka_partition"),
        F.col("offset").alias("kafka_offset"),
        F.col("timestamp").alias("kafka_timestamp"),
        F.col("key").cast("string").alias("key_string"),
        F.col("value").cast("string").alias("raw_event_json"),
    )
    .withColumn("event", F.from_json("raw_event_json", source_schema))
    .withColumn("key", F.from_json("key_string", key_schema))
    .withColumn("payload", F.col("event.payload"))
    .withColumn("source", F.col("payload.source"))
    .withColumn("before", F.col("payload.before"))
    .withColumn("after", F.col("payload.after"))
    .withColumn("operation", F.col("payload.op"))
    .withColumn(
        "event_id",
        F.concat_ws(
            ":",
            F.col("kafka_topic"),
            F.col("kafka_partition").cast("string"),
            F.col("kafka_offset").cast("string"),
        ),
    )
    .withColumn("source_database", F.col("source.db"))
    .withColumn("source_schema", F.col("source.schema"))
    .withColumn("source_table", F.col("source.table"))
    .withColumn("key_json", F.col("key_string"))
    .withColumn(
        "before_json",
        F.when(F.col("before").isNotNull(), F.to_json("before")),
    )
    .withColumn(
        "after_json",
        F.when(F.col("after").isNotNull(), F.to_json("after")),
    )
    .withColumn("ingested_at", F.current_timestamp())
    .filter(F.col("operation").isin("c", "u", "d", "r"))
)

bronze_columns = [
    "event_id",
    "kafka_topic",
    "kafka_partition",
    "kafka_offset",
    "kafka_timestamp",
    "operation",
    "source_database",
    "source_schema",
    "source_table",
    "key_json",
    "before_json",
    "after_json",
    "raw_event_json",
    "ingested_at",
]


def write_bronze_batch(batch_df, batch_id):
    from delta.tables import DeltaTable

    source = (
        batch_df.select(*bronze_columns)
        .dropDuplicates(["event_id"])
    )
    if source.isEmpty():
        return

    target = DeltaTable.forName(spark, bronze_table)
    (
        target.alias("target")
        .merge(source.alias("source"), "target.event_id = source.event_id")
        .whenNotMatchedInsertAll()
        .execute()
    )


bronze_query = (
    decoded.writeStream.foreachBatch(write_bronze_batch)
    .option("checkpointLocation", f"{checkpoint_root}/bronze")
    .queryName("postgres_cdc_bronze_flow2")
    .trigger(availableNow=True)
    .start()
)
bronze_query.awaitTermination()


# COMMAND ----------

bronze_stream = spark.readStream.format("delta").table(bronze_table)
business_after_schema = T.StructType(
    [
        T.StructField("business_id", T.StringType()),
        T.StructField("product_id", T.StringType()),
        T.StructField("business_active", T.BooleanType()),
        T.StructField("product_name", T.StringType()),
        # Debezium's Connect JSON converter encodes DECIMAL as base64 bytes.
        T.StructField("product_price", T.StringType()),
    ]
)


def _decode_debezium_decimal(encoded):
    import base64
    from decimal import Decimal

    if encoded is None:
        return None
    unscaled = int.from_bytes(
        base64.b64decode(encoded, validate=True), "big", signed=True
    )
    return Decimal(unscaled).scaleb(-2)


decode_price = F.udf(_decode_debezium_decimal, T.DecimalType(12, 2))


def decode_silver_events(bronze_df):
    return (
        bronze_df.withColumn(
            "after", F.from_json("after_json", business_after_schema)
        )
        .withColumn("key", F.from_json("key_json", key_schema))
        .withColumn(
            "business_id",
            F.coalesce(
                F.col("after.business_id"),
                F.col("key.payload.business_id"),
            ),
        )
        .withColumn(
            "decoded_product_price",
            decode_price(F.col("after.product_price")),
        )
        .filter(F.col("business_id").isNotNull())
    )


silver_events = decode_silver_events(bronze_stream)


def apply_silver_batch(batch_df, batch_id):
    from delta.tables import DeltaTable

    event_order = [
        F.col("kafka_partition").asc(),
        F.col("kafka_offset").asc(),
    ]
    history = (
        Window.partitionBy("business_id")
        .orderBy(*event_order)
        .rowsBetween(Window.unboundedPreceding, Window.currentRow)
    )
    latest_event = Window.partitionBy("business_id").orderBy(
        F.col("kafka_partition").desc(),
        F.col("kafka_offset").desc(),
    )
    source = (
        batch_df.withColumn(
            "_last_non_delete_after",
            F.last(
                F.when(F.col("operation") != "d", F.col("after")),
                ignorenulls=True,
            ).over(history),
        )
        .withColumn(
            "_last_non_delete_price",
            decode_price(
                F.col("_last_non_delete_after.product_price")
            ),
        )
        .withColumn("_row_number", F.row_number().over(latest_event))
        .filter(F.col("_row_number") == 1)
        .drop("_row_number")
    )
    if source.isEmpty():
        return

    target = DeltaTable.forName(spark, silver_table)
    newer_event = (
        "source.kafka_topic = target.kafka_topic "
        "AND source.kafka_partition = target.kafka_partition "
        "AND source.kafka_offset > target.kafka_offset"
    )
    repair_missing_state = (
        "target.product_id IS NULL "
        "AND coalesce(source._last_non_delete_after.product_id, "
        "source.after.product_id) IS NOT NULL"
    )
    (
        target.alias("target")
        .merge(
            source.alias("source"),
            "target.business_id = source.business_id",
        )
        .whenMatchedUpdate(
            condition=f"{newer_event} OR ({repair_missing_state})",
            set={
                "product_id": (
                    "CASE WHEN source.operation = 'd' THEN "
                    "coalesce(source._last_non_delete_after.product_id, "
                    "target.product_id) "
                    "ELSE source.after.product_id END"
                ),
                "business_active": (
                    "CASE WHEN source.operation = 'd' THEN "
                    "coalesce(source._last_non_delete_after.business_active, "
                    "target.business_active) "
                    "ELSE source.after.business_active END"
                ),
                "product_name": (
                    "CASE WHEN source.operation = 'd' THEN "
                    "coalesce(source._last_non_delete_after.product_name, "
                    "target.product_name) "
                    "ELSE source.after.product_name END"
                ),
                "product_price": (
                    "CASE WHEN source.operation = 'd' THEN "
                    "coalesce(source._last_non_delete_price, "
                    "target.product_price) "
                    "ELSE source.decoded_product_price END"
                ),
                "source_database": "source.source_database",
                "source_schema": "source.source_schema",
                "source_table": "source.source_table",
                "kafka_topic": "source.kafka_topic",
                "kafka_partition": "source.kafka_partition",
                "kafka_offset": "source.kafka_offset",
                "last_operation": "source.operation",
                "is_deleted": "source.operation = 'd'",
                "updated_at": "source.ingested_at",
            },
        )
        .whenNotMatchedInsert(
            condition="source.operation IN ('c', 'u', 'd', 'r')",
            values={
                "business_id": "source.business_id",
                "product_id": (
                    "coalesce(source._last_non_delete_after.product_id, "
                    "source.after.product_id)"
                ),
                "business_active": (
                    "coalesce(source._last_non_delete_after.business_active, "
                    "source.after.business_active)"
                ),
                "product_name": (
                    "coalesce(source._last_non_delete_after.product_name, "
                    "source.after.product_name)"
                ),
                "product_price": (
                    "coalesce(source._last_non_delete_price, "
                    "source.decoded_product_price)"
                ),
                "source_database": "source.source_database",
                "source_schema": "source.source_schema",
                "source_table": "source.source_table",
                "kafka_topic": "source.kafka_topic",
                "kafka_partition": "source.kafka_partition",
                "kafka_offset": "source.kafka_offset",
                "last_operation": "source.operation",
                "is_deleted": "source.operation = 'd'",
                "updated_at": "source.ingested_at",
            },
        )
        .execute()
    )


silver_backfill = decode_silver_events(spark.read.table(bronze_table))
apply_silver_batch(silver_backfill, batch_id=-1)

silver_query = (
    silver_events.writeStream.foreachBatch(apply_silver_batch)
    .option("checkpointLocation", f"{checkpoint_root}/silver")
    .queryName("postgres_businesses_silver_flow2")
    .trigger(availableNow=True)
    .start()
)
silver_query.awaitTermination()

print(f"Reading Kafka topic: {topic}")
print(f"Bronze table: {bronze_table}")
print(f"Silver table: {silver_table}")
print(f"Checkpoint root: {checkpoint_root}")
print("Available CDC data has been processed into Bronze and Silver.")
