"""BigQuery storage for Skip Loading Interface."""

from contextlib import contextmanager, nullcontext
import logging
import re
from threading import Lock


TABLES = ("requests", "request_submissions", "request_events", "dag_entries", "task_entries", "mc_entries", "config_changes")
NUMBERED_TABLES = {"requests", "dag_entries", "task_entries", "mc_entries", "config_changes"}
TABLE_REFERENCE = re.compile(
    r"\b(FROM|JOIN|INTO|UPDATE)\s+(" + "|".join(TABLES) + r")\b", re.IGNORECASE
)
INSERT = re.compile(
    r"\s*INSERT INTO (\w+)\s*\(([^)]+)\)\s*VALUES\s*\(([^)]+)\)\s*$",
    re.IGNORECASE,
)
INTEGER_COLUMNS = {"id", "request_id", "previous_request_id", "previous_entry_id", "base_entry_id", "applied_entry_id"}


class OmnibaseBusyError(Exception):
    """A conflicting BigQuery write rolled back the transaction."""


class Omnibase:
    def __init__(self, dataset, prefix, location=None):
        if not re.fullmatch(r"[a-z][a-z0-9-]*\.[A-Za-z0-9_]+", dataset):
            raise ValueError("SKIP_LOADING_OMNIBASE_DATASET must be project.dataset")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,80}", prefix):
            raise ValueError("Invalid SKIP_LOADING_OMNIBASE_PREFIX")

        from google.cloud import bigquery

        self.bigquery = bigquery
        self.client = bigquery.Client()
        self.dataset = dataset
        self.prefix = prefix
        self.location = location or self.client.get_dataset(dataset).location
        self.write_lock = Lock()

    def table(self, name):
        return f"`{self.dataset}.{self.prefix}_{name}`"

    def initialize(self, sqlite_schema, effective_requests_sql):
        conn = OmnibaseConnection(self)
        for name in TABLES:
            fields = []
            for column in sqlite_schema.execute(f"PRAGMA table_info({name})"):
                field_type = "INT64" if column["type"] == "INTEGER" else "STRING"
                required = " NOT NULL" if column["notnull"] or column["pk"] else ""
                fields.append(f"`{column['name']}` {field_type}{required}")
            conn.query(f"CREATE TABLE IF NOT EXISTS {self.table(name)} ({', '.join(fields)})")
        # Updating this single row first makes all App writes contend on the
        # same table, including inserts that BigQuery would otherwise allow
        # to run in parallel using the same previous version or next ID.
        conn.query(
            f"CREATE TABLE IF NOT EXISTS {self.table('write_guard')} AS "
            "SELECT 0 AS revision"
        )
        conn.query(
            f"CREATE VIEW IF NOT EXISTS {self.table('effective_requests')} AS "
            + self.qualify_tables(effective_requests_sql)
        )

    def qualify_tables(self, sql):
        return TABLE_REFERENCE.sub(
            lambda match: f"{match[1]} {self.table(match[2].lower())}", sql
        )

    @contextmanager
    def connect(self, *, write=False, snapshot=False):
        with self.write_lock if write else nullcontext():
            conn = OmnibaseConnection(self)
            try:
                if write or snapshot:
                    conn.query("BEGIN TRANSACTION", create_session=True)
                if write:
                    updated = conn.query(
                        f"UPDATE {self.table('write_guard')} SET revision = revision + 1 WHERE TRUE"
                    )
                    if updated.rowcount != 1:
                        raise RuntimeError("Omnibase write guard must contain exactly one row")
                yield conn
                if conn.session_id:
                    conn.query("COMMIT TRANSACTION")
            finally:
                if conn.session_id:
                    # Ending the session also rolls back any uncommitted writes.
                    try:
                        conn.query("CALL BQ.ABORT_SESSION()")
                    except Exception:
                        logging.getLogger(__name__).warning("Could not close BigQuery session", exc_info=True)


class QueryResult:
    def __init__(self, rows, rowcount, lastrowid=None):
        self.rows = iter(rows)
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)


class OmnibaseConnection:
    def __init__(self, storage):
        self.storage = storage
        self.session_id = None
        self.next_ids = {}

    def query(self, sql, parameters=(), *, create_session=False, lastrowid=None):
        bq = self.storage.bigquery
        config = bq.QueryJobConfig(use_legacy_sql=False, query_parameters=list(parameters))
        if create_session:
            config.create_session = True
        elif self.session_id:
            config.connection_properties = [bq.ConnectionProperty("session_id", self.session_id)]
        try:
            job = self.storage.client.query(
                sql, job_config=config, location=self.storage.location, job_retry=None
            )
            rows = job.result(job_retry=None)
        except Exception as exc:
            message = str(exc).lower()
            if "concurrent update" in message or "could not serialize access" in message:
                raise OmnibaseBusyError from exc
            raise
        if create_session:
            self.session_id = job.session_info.session_id
        return QueryResult(rows, job.num_dml_affected_rows, lastrowid)

    def parameter(self, value, column=None):
        kind = "INT64" if isinstance(value, int) or column in INTEGER_COLUMNS else "STRING"
        return self.storage.bigquery.ScalarQueryParameter(None, kind, value)

    def reserve_ids(self, table, count):
        if not self.session_id:
            raise RuntimeError("Omnibase inserts require a transaction")
        if table not in self.next_ids:
            row = self.query(
                f"SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM {self.storage.table(table)}"
            ).fetchone()
            self.next_ids[table] = row["next_id"]
        first = self.next_ids[table]
        self.next_ids[table] += count
        return first

    def execute(self, sql, values=()):
        insert = INSERT.fullmatch(sql)
        if insert:
            return self.insert_rows(insert, [values])
        sql = self.storage.qualify_tables(sql)
        return self.query(sql, [self.parameter(value) for value in values])

    def insert_rows(self, insert, rows):
        table, column_sql, value_sql = insert.groups()
        columns = [column.strip() for column in column_sql.split(",")]
        expressions = [value.strip() for value in value_sql.split(",")]
        first = None
        if table in NUMBERED_TABLES:
            first = self.reserve_ids(table, len(rows))
            columns.insert(0, "id")
            expressions.insert(0, "?")
        parameter_columns = [
            column for column, expression in zip(columns, expressions, strict=True)
            if expression == "?"
        ]
        parameters = []
        for offset, values in enumerate(rows):
            if first is not None:
                values = (first + offset, *values)
            parameters.extend(
                self.parameter(value, column)
                for column, value in zip(parameter_columns, values, strict=True)
            )
        placeholders = "(" + ", ".join(expressions) + ")"
        sql = (
            f"INSERT INTO {self.storage.table(table)} ({', '.join(columns)}) VALUES "
            + ", ".join([placeholders] * len(rows))
        )
        return self.query(sql, parameters, lastrowid=first)

    def executemany(self, sql, rows):
        insert = INSERT.fullmatch(sql)
        if not insert:
            raise ValueError("Omnibase batch writes require INSERT ... VALUES")
        for start in range(0, len(rows), 200):
            self.insert_rows(insert, rows[start:start + 200])
