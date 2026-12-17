import json
import logging
import os
import re
import signal
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

LOGGER = logging.getLogger("cdc_to_databricks")
SUPPORTED_OPERATIONS = {"c", "u", "d", "r", "t"}
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class ConsumerConfig:
    kafka_bootstrap_servers: list[str]
    kafka_topics: list[str]
    kafka_group_id: str
    kafka_auto_offset_reset: str
    batch_size: int
    databricks_host: str
    databricks_http_path: str
    databricks_token: str
    databricks_catalog: str
    databricks_schema: str
    databricks_table: str

    @property
    def qualified_table(self) -> str:
        return ".".join(
            quote_identifier(part)
            for part in (
                self.databricks_catalog,
                self.databricks_schema,
                self.databricks_table,
            )
        )


def quote_identifier(identifier: str) -> str:
    if not IDENTIFIER_PATTERN.fullmatch(identifier):
        raise ValueError(f"Invalid SQL identifier: {identifier!r}")
    return f"`{identifier}`"


def read_config() -> ConsumerConfig:
    try:
        from dotenv import load_dotenv
    except ImportError as error:
        raise RuntimeError(
            "Install the dependencies with "
            "'python -m pip install -r deployment/databricks/requirements.txt'"
        ) from error

    load_dotenv(Path(__file__).with_name(".env"))

    def required(name: str) -> str:
        value = os.getenv(name, "").strip()
        if not value:
            raise ValueError(f"Set {name} in deployment/databricks/.env")
        return value

    bootstrap_servers = [
        server.strip()
        for server in required("KAFKA_BOOTSTRAP_SERVERS").split(",")
        if server.strip()
    ]
    topics = [
        topic.strip()
        for topic in required("KAFKA_TOPICS").split(",")
        if topic.strip()
    ]
    offset_reset = os.getenv("KAFKA_AUTO_OFFSET_RESET", "earliest").strip()
    if offset_reset not in {"earliest", "latest"}:
        raise ValueError("KAFKA_AUTO_OFFSET_RESET must be 'earliest' or 'latest'")

    try:
        batch_size = int(os.getenv("KAFKA_BATCH_SIZE", "100"))
    except ValueError as error:
        raise ValueError("KAFKA_BATCH_SIZE must be a positive integer") from error
    if batch_size < 1:
        raise ValueError("KAFKA_BATCH_SIZE must be a positive integer")

    catalog = os.getenv("DATABRICKS_CATALOG", "hive_metastore").strip()
    schema = os.getenv("DATABRICKS_SCHEMA", "bronze").strip()
    table = os.getenv("DATABRICKS_TABLE", "postgres_cdc_raw").strip()
    for identifier in (catalog, schema, table):
        quote_identifier(identifier)

    return ConsumerConfig(
        kafka_bootstrap_servers=bootstrap_servers,
        kafka_topics=topics,
        kafka_group_id=os.getenv(
            "KAFKA_GROUP_ID", "databricks-bronze-consumer"
        ).strip(),
        kafka_auto_offset_reset=offset_reset,
        batch_size=batch_size,
        databricks_host=required("DATABRICKS_HOST"),
        databricks_http_path=required("DATABRICKS_HTTP_PATH"),
        databricks_token=required("DATABRICKS_TOKEN"),
        databricks_catalog=catalog,
        databricks_schema=schema,
        databricks_table=table,
    )


def _decode_key(value: bytes | None):
    if value is None:
        return None
    text = value.decode("utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def make_bronze_record(kafka_record) -> dict | None:
    if kafka_record.value is None:
        return None

    try:
        raw_event = json.loads(kafka_record.value.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(
            "Invalid JSON CDC message at "
            f"{kafka_record.topic}[{kafka_record.partition}]"
            f"@{kafka_record.offset}"
        ) from error

    if not isinstance(raw_event, dict):
        raise ValueError(
            "CDC message must be a JSON object at "
            f"{kafka_record.topic}[{kafka_record.partition}]"
            f"@{kafka_record.offset}"
        )

    event = raw_event.get("payload", raw_event)
    if not isinstance(event, dict):
        return None

    operation = event.get("op")
    if operation not in SUPPORTED_OPERATIONS:
        return None

    source = event.get("source") or {}
    if not isinstance(source, dict):
        source = {}

    timestamp = kafka_record.timestamp
    kafka_timestamp = (
        datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc)
        if timestamp is not None
        else None
    )

    return {
        "event_id": (
            f"{kafka_record.topic}:{kafka_record.partition}:{kafka_record.offset}"
        ),
        "kafka_topic": kafka_record.topic,
        "kafka_partition": kafka_record.partition,
        "kafka_offset": kafka_record.offset,
        "operation": operation,
        "source_database": source.get("db"),
        "source_schema": source.get("schema"),
        "source_table": source.get("table"),
        "key_json": _json_or_none(_decode_key(kafka_record.key)),
        "before_json": _json_or_none(event.get("before")),
        "after_json": _json_or_none(event.get("after")),
        "raw_event_json": json.dumps(
            raw_event, ensure_ascii=False, separators=(",", ":")
        ),
        "kafka_timestamp": kafka_timestamp,
    }


def _json_or_none(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _sql_string(value: str | None) -> str:
    if value is None:
        return "CAST(NULL AS STRING)"
    escaped = value.replace("'", "''")
    return f"CAST('{escaped}' AS STRING)"


def _sql_timestamp(value: datetime | None) -> str:
    if value is None:
        return "CAST(NULL AS TIMESTAMP)"
    timestamp = value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    return f"TIMESTAMP '{timestamp}'"


def _source_query(records: list[dict]) -> str:
    selects = []
    for record in records:
        selects.append(
            "SELECT "
            f"{_sql_string(record['event_id'])} AS event_id, "
            f"{_sql_string(record['kafka_topic'])} AS kafka_topic, "
            f"CAST({record['kafka_partition']} AS INT) AS kafka_partition, "
            f"CAST({record['kafka_offset']} AS BIGINT) AS kafka_offset, "
            f"{_sql_string(record['operation'])} AS operation, "
            f"{_sql_string(record['source_database'])} AS source_database, "
            f"{_sql_string(record['source_schema'])} AS source_schema, "
            f"{_sql_string(record['source_table'])} AS source_table, "
            f"{_sql_string(record['key_json'])} AS key_json, "
            f"{_sql_string(record['before_json'])} AS before_json, "
            f"{_sql_string(record['after_json'])} AS after_json, "
            f"{_sql_string(record['raw_event_json'])} AS raw_event_json, "
            f"{_sql_timestamp(record['kafka_timestamp'])} AS kafka_timestamp, "
            "CURRENT_TIMESTAMP() AS ingested_at"
        )
    return " UNION ALL ".join(selects)


class DatabricksBronzeSink:
    def __init__(self, config: ConsumerConfig):
        from databricks import sql

        self.connection = sql.connect(
            server_hostname=config.databricks_host,
            http_path=config.databricks_http_path,
            access_token=config.databricks_token,
            catalog=config.databricks_catalog,
            schema=config.databricks_schema,
        )
        self.catalog_schema = ".".join(
            quote_identifier(part)
            for part in (config.databricks_catalog, config.databricks_schema)
        )
        self.table = config.qualified_table
        self._initialize_table()

    def _initialize_table(self) -> None:
        try:
            with self.connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

                if (
                    self.catalog_schema
                    != "`workspace`.`default`"
                    or not self.table.startswith("`workspace`.`default`.")
                ):
                    cursor.execute(
                        f"CREATE SCHEMA IF NOT EXISTS {self.catalog_schema}"
                    )
                cursor.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {self.table} (
                        event_id STRING NOT NULL,
                        kafka_topic STRING,
                        kafka_partition INT,
                        kafka_offset BIGINT,
                        operation STRING,
                        source_database STRING,
                        source_schema STRING,
                        source_table STRING,
                        key_json STRING,
                        before_json STRING,
                        after_json STRING,
                        raw_event_json STRING,
                        kafka_timestamp TIMESTAMP,
                        ingested_at TIMESTAMP
                    )
                    USING DELTA
                    """
                )
        except Exception as error:
            message = str(error)
            if "OP_NOT_SUPPORTED_READ_ONLY" in message:
                raise RuntimeError(
                    "Databricks rejected table writes because this SQL warehouse "
                    "is read-only. Bronze ingestion requires a writable "
                    "workspace/compute with CREATE SCHEMA and CREATE TABLE "
                    "permissions."
                ) from error
            raise

    def write(self, records: list[dict]) -> None:
        if not records:
            return

        columns = (
            "event_id, kafka_topic, kafka_partition, kafka_offset, operation, "
            "source_database, source_schema, source_table, key_json, before_json, "
            "after_json, raw_event_json, kafka_timestamp, ingested_at"
        )
        insert_columns = ", ".join(columns.split(", "))
        insert_values = ", ".join(
            f"source.{column}" for column in columns.split(", ")
        )
        query = f"""
            MERGE INTO {self.table} AS target
            USING ({_source_query(records)}) AS source
            ON target.event_id = source.event_id
            WHEN NOT MATCHED THEN
              INSERT ({insert_columns}) VALUES ({insert_values})
        """
        with self.connection.cursor() as cursor:
            cursor.execute(query)

    def close(self) -> None:
        self.connection.close()


def run() -> None:
    from kafka import KafkaConsumer

    config = read_config()
    consumer = KafkaConsumer(
        bootstrap_servers=config.kafka_bootstrap_servers,
        group_id=config.kafka_group_id,
        enable_auto_commit=False,
        auto_offset_reset=config.kafka_auto_offset_reset,
        max_poll_records=config.batch_size,
        value_deserializer=None,
        key_deserializer=None,
    )
    consumer.subscribe(config.kafka_topics)
    sink = None
    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        sink = DatabricksBronzeSink(config)
        LOGGER.info(
            "Consuming topics %s into %s",
            ", ".join(config.kafka_topics),
            config.qualified_table,
        )
        while not stopping:
            records_by_partition = consumer.poll(
                timeout_ms=1000, max_records=config.batch_size
            )
            kafka_records = [
                record
                for partition_records in records_by_partition.values()
                for record in partition_records
            ]
            if not kafka_records:
                continue

            bronze_records = []
            seen_event_ids = set()
            for kafka_record in kafka_records:
                bronze_record = make_bronze_record(kafka_record)
                if bronze_record is None:
                    continue
                event_id = bronze_record["event_id"]
                if event_id not in seen_event_ids:
                    seen_event_ids.add(event_id)
                    bronze_records.append(bronze_record)

            # Only advance Kafka offsets after the idempotent Bronze MERGE succeeds.
            sink.write(bronze_records)
            consumer.commit()
            LOGGER.info(
                "Committed %d Kafka records; wrote %d CDC events",
                len(kafka_records),
                len(bronze_records),
            )
    finally:
        consumer.close()
        if sink is not None:
            sink.close()


def main() -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        run()
    except Exception:
        LOGGER.exception("CDC consumer stopped before completing the current batch")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
