from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from review_harness.models import EvidenceSpan, ReviewState, utc_now_iso

FACT_DB_FILENAME = "credit_review_facts_v2.sqlite3"


def state_fact_db_path(state: ReviewState) -> Path:
    return Path(state.workspace_path) / FACT_DB_FILENAME


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _json_loads(value: str | None) -> Any:
    if value is None:
        return None
    return json.loads(value)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


class FactStore:
    """SQLite fact layer for one review run.

    The MVP uses SQLite because it has zero deployment cost in tests and demos.
    Table names and column shapes are intentionally close to a PostgreSQL schema,
    so the same controlled fact tools can later move to Postgres without changing
    the review graph.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def persist_state(self, state: ReviewState) -> None:
        self.init_schema()
        with self.connect() as conn:
            self._upsert_case(conn, state)
            self._upsert_documents(conn, state)
            self._upsert_evidence(conn, state.case_id, state.evidence_spans)
            self._upsert_extracted_fields(conn, state)
            self._upsert_transactions(conn, state)
            self._upsert_credit_summary(conn, state)
            self._upsert_risks(conn, state)
            self._upsert_external_verifications(conn, state)
            self._upsert_review_tasks(conn, state)

    def table_counts(self) -> dict[str, int]:
        self.init_schema()
        tables = [
            "cases",
            "documents",
            "evidence_spans",
            "extracted_fields",
            "bank_transactions",
            "credit_summaries",
            "risk_candidates",
            "external_verifications",
            "review_tasks",
        ]
        with self.connect() as conn:
            return {
                table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in tables
            }

    def get_application_fields(self, case_id: str) -> dict[str, Any]:
        return self._get_fields(case_id, "loan_application")

    def get_income_fields(self, case_id: str) -> dict[str, Any]:
        return self._get_fields(case_id, "income_proof")

    def get_credit_summary(self, case_id: str) -> dict[str, Any]:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                  document_id,
                  active_loan_balance,
                  credit_card_used_amount,
                  credit_card_total_limit,
                  current_overdue_count,
                  historical_overdue_count,
                  inquiry_count_3m,
                  new_loan_count_3m
                FROM credit_summaries
                WHERE case_id = ?
                """,
                (case_id,),
            ).fetchone()
        return _row_to_dict(row) if row else {}

    def get_salary_stats(self, case_id: str) -> dict[str, Any]:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                  COUNT(*) AS salary_count,
                  ROUND(AVG(amount), 2) AS salary_avg,
                  MIN(amount) AS salary_min,
                  MAX(amount) AS salary_max
                FROM bank_transactions
                WHERE case_id = ?
                  AND direction = 'in'
                  AND (summary LIKE '%工资%' OR summary LIKE '%薪%')
                """,
                (case_id,),
            ).fetchone()
            counterparties = conn.execute(
                """
                SELECT counterparty, COUNT(*) AS txn_count, ROUND(AVG(amount), 2) AS avg_amount
                FROM bank_transactions
                WHERE case_id = ?
                  AND direction = 'in'
                  AND (summary LIKE '%工资%' OR summary LIKE '%薪%')
                GROUP BY counterparty
                ORDER BY txn_count DESC, avg_amount DESC
                """,
                (case_id,),
            ).fetchall()
        stats = _row_to_dict(row) if row else {}
        stats["salary_avg"] = stats.get("salary_avg") or 0
        stats["salary_count"] = stats.get("salary_count") or 0
        stats["counterparties"] = [_row_to_dict(item) for item in counterparties]
        return stats

    def find_fast_in_fast_out(
        self,
        case_id: str,
        *,
        tolerance_ratio: float = 0.05,
        minimum_tolerance: float = 1000.0,
    ) -> list[dict[str, Any]]:
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT
                  row_number,
                  txn_date,
                  summary,
                  counterparty,
                  direction,
                  amount,
                  balance,
                  evidence_id
                FROM bank_transactions
                WHERE case_id = ?
                ORDER BY txn_date, row_number
                """,
                (case_id,),
            ).fetchall()
        txns = [_row_to_dict(row) for row in rows]
        matches: list[dict[str, Any]] = []
        for current, nxt in zip(txns, txns[1:]):
            amount_in = float(current.get("amount") or 0)
            amount_out = float(nxt.get("amount") or 0)
            tolerance = max(minimum_tolerance, amount_in * tolerance_ratio)
            if (
                current.get("direction") == "in"
                and nxt.get("direction") == "out"
                and current.get("counterparty") == nxt.get("counterparty")
                and abs(amount_in - amount_out) <= tolerance
            ):
                matches.append(
                    {
                        "row_in": current["row_number"],
                        "row_out": nxt["row_number"],
                        "counterparty": current["counterparty"],
                        "amount_in": amount_in,
                        "amount_out": amount_out,
                        "date_in": current["txn_date"],
                        "date_out": nxt["txn_date"],
                        "evidence_ids": [current["evidence_id"], nxt["evidence_id"]],
                    }
                )
        return matches

    def get_evidence(self, evidence_id: str) -> dict[str, Any]:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM evidence_spans
                WHERE evidence_id = ?
                """,
                (evidence_id,),
            ).fetchone()
        if not row:
            return {}
        data = _row_to_dict(row)
        data["parsed_value"] = _json_loads(data.pop("parsed_value_json"))
        return data

    def get_case_facts(self, case_id: str) -> dict[str, Any]:
        return {
            "application": self.get_application_fields(case_id),
            "income_proof": self.get_income_fields(case_id),
            "credit_summary": self.get_credit_summary(case_id),
            "salary_stats": self.get_salary_stats(case_id),
            "fast_in_fast_out": self.find_fast_in_fast_out(case_id),
            "external_verifications": self.get_external_verifications(case_id),
            "review_tasks": self.get_review_tasks(case_id),
        }

    def get_external_verifications(self, case_id: str) -> list[dict[str, Any]]:
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM external_verifications
                WHERE case_id = ?
                ORDER BY row_number, check_id
                """,
                (case_id,),
            ).fetchall()
        results = []
        for row in rows:
            item = _row_to_dict(row)
            item["fields"] = _json_loads(item.pop("fields_json"))
            item["differences"] = _json_loads(item.pop("differences_json"))
            item["sanitized"] = _json_loads(item.pop("sanitized_json"))
            results.append(item)
        return results

    def get_review_tasks(self, case_id: str) -> list[dict[str, Any]]:
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM review_tasks
                WHERE case_id = ?
                ORDER BY created_at, task_id
                """,
                (case_id,),
            ).fetchall()
        results = []
        for row in rows:
            item = _row_to_dict(row)
            item["target_ids"] = _json_loads(item.pop("target_ids_json"))
            item["evidence_ids"] = _json_loads(item.pop("evidence_ids_json"))
            item["sanitized"] = _json_loads(item.pop("sanitized_json"))
            results.append(item)
        return results

    def schema_summary(self) -> dict[str, Any]:
        self.init_schema()
        with self.connect() as conn:
            table_rows = conn.execute(
                """
                SELECT name
                FROM sqlite_schema
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                ORDER BY name
                """
            ).fetchall()
            index_rows = conn.execute(
                """
                SELECT name, tbl_name, sql
                FROM sqlite_schema
                WHERE type = 'index' AND name NOT LIKE 'sqlite_%'
                ORDER BY tbl_name, name
                """
            ).fetchall()

            indexes_by_table: dict[str, list[dict[str, Any]]] = {}
            for row in index_rows:
                indexes_by_table.setdefault(row["tbl_name"], []).append(
                    {
                        "name": row["name"],
                        "sql": row["sql"],
                    }
                )

            tables = []
            for row in table_rows:
                table_name = row["name"]
                columns = conn.execute(
                    f"PRAGMA table_info({_quote_identifier(table_name)})"
                ).fetchall()
                tables.append(
                    {
                        "name": table_name,
                        "columns": [
                            {
                                "name": column["name"],
                                "type": column["type"],
                                "not_null": bool(column["notnull"]),
                                "default": column["dflt_value"],
                                "primary_key": bool(column["pk"]),
                            }
                            for column in columns
                        ],
                        "indexes": indexes_by_table.get(table_name, []),
                    }
                )
        return {
            "backend": "sqlite",
            "db_path": str(self.db_path),
            "tables": tables,
        }

    def execute_readonly(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        stripped = sql.strip()
        if not stripped:
            raise ValueError("SQL is empty")
        normalized = stripped[:-1].strip() if stripped.endswith(";") else stripped
        if ";" in normalized:
            raise ValueError("Only one read-only statement is allowed")
        lowered = normalized.lower()
        if not (lowered.startswith("select") or lowered.startswith("with")):
            raise ValueError("Only SELECT/WITH read-only SQL is allowed")
        forbidden = r"\b(insert|update|delete|drop|alter|create|replace|pragma|attach|detach|vacuum|begin|commit|rollback)\b"
        if re.search(forbidden, lowered):
            raise ValueError("Mutation or administrative SQL is not allowed")

        self.init_schema()
        uri = f"file:{self.db_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(normalized, params).fetchall()
            return [_row_to_dict(row) for row in rows]
        finally:
            conn.close()

    def _get_fields(self, case_id: str, document_type: str) -> dict[str, Any]:
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT field_name, field_value_json, evidence_id
                FROM extracted_fields
                WHERE case_id = ? AND document_type = ?
                ORDER BY field_name
                """,
                (case_id, document_type),
            ).fetchall()
        if not rows:
            return {}
        fields = {row["field_name"]: _json_loads(row["field_value_json"]) for row in rows}
        fields["_evidence"] = {row["field_name"]: row["evidence_id"] for row in rows}
        return fields

    def _upsert_case(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        conn.execute(
            """
            INSERT INTO cases (
              case_id, run_id, created_at, domain, graph_version, domain_pack_version
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(case_id) DO UPDATE SET
              run_id = excluded.run_id,
              domain = excluded.domain,
              graph_version = excluded.graph_version,
              domain_pack_version = excluded.domain_pack_version
            """,
            (
                state.case_id,
                state.run_id,
                utc_now_iso(),
                state.domain,
                state.graph_version,
                state.domain_pack_version,
            ),
        )

    def _upsert_documents(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        for document in state.documents:
            conn.execute(
                """
                INSERT INTO documents (document_id, case_id, document_type, sanitized_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(document_id) DO UPDATE SET
                  case_id = excluded.case_id,
                  document_type = excluded.document_type,
                  sanitized_json = excluded.sanitized_json
                """,
                (
                    document["document_id"],
                    state.case_id,
                    document.get("document_type"),
                    _json_dumps(document),
                ),
            )

    def _upsert_evidence(
        self,
        conn: sqlite3.Connection,
        case_id: str,
        evidence_spans: list[EvidenceSpan],
    ) -> None:
        for evidence in evidence_spans:
            conn.execute(
                """
                INSERT INTO evidence_spans (
                  evidence_id, case_id, document_id, document_type, text_excerpt,
                  page, table_row, parsed_value_json, confidence, produced_by, source_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evidence_id) DO UPDATE SET
                  text_excerpt = excluded.text_excerpt,
                  page = excluded.page,
                  table_row = excluded.table_row,
                  parsed_value_json = excluded.parsed_value_json,
                  confidence = excluded.confidence,
                  produced_by = excluded.produced_by,
                  source_hash = excluded.source_hash
                """,
                (
                    evidence.evidence_id,
                    case_id,
                    evidence.document_id,
                    evidence.document_type,
                    evidence.text_excerpt,
                    evidence.page,
                    evidence.table_row,
                    _json_dumps(evidence.parsed_value),
                    evidence.confidence,
                    evidence.produced_by,
                    evidence.source_hash,
                ),
            )

    def _upsert_extracted_fields(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        evidence_index = {
            (ev.document_id, ev.text_excerpt.split(":", 1)[0]): ev.evidence_id
            for ev in state.evidence_spans
            if ev.table_row is None and ":" in ev.text_excerpt
        }
        for document in state.documents:
            fields = document.get("fields") or {}
            for field_name, value in fields.items():
                evidence_id = evidence_index.get((document["document_id"], field_name))
                conn.execute(
                    """
                    INSERT INTO extracted_fields (
                      case_id, document_id, document_type, field_name, field_value_json, evidence_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id, document_id, field_name) DO UPDATE SET
                      document_type = excluded.document_type,
                      field_value_json = excluded.field_value_json,
                      evidence_id = excluded.evidence_id
                    """,
                    (
                        state.case_id,
                        document["document_id"],
                        document.get("document_type"),
                        field_name,
                        _json_dumps(value),
                        evidence_id,
                    ),
                )

    def _upsert_transactions(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        evidence_by_row = {
            (ev.document_id, ev.table_row): ev.evidence_id
            for ev in state.evidence_spans
            if ev.document_type == "bank_statement" and ev.table_row is not None
        }
        for document in state.documents:
            if document.get("document_type") != "bank_statement":
                continue
            for row_number, txn in enumerate(document.get("transactions", []), start=1):
                conn.execute(
                    """
                    INSERT INTO bank_transactions (
                      case_id, document_id, row_number, txn_date, summary,
                      counterparty, direction, amount, balance, evidence_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id, document_id, row_number) DO UPDATE SET
                      txn_date = excluded.txn_date,
                      summary = excluded.summary,
                      counterparty = excluded.counterparty,
                      direction = excluded.direction,
                      amount = excluded.amount,
                      balance = excluded.balance,
                      evidence_id = excluded.evidence_id
                    """,
                    (
                        state.case_id,
                        document["document_id"],
                        row_number,
                        txn.get("date"),
                        txn.get("summary"),
                        txn.get("counterparty"),
                        txn.get("direction"),
                        _to_float(txn.get("amount")),
                        _to_float(txn.get("balance")),
                        evidence_by_row.get((document["document_id"], row_number)),
                    ),
                )

    def _upsert_credit_summary(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        for document in state.documents:
            if document.get("document_type") != "credit_summary":
                continue
            fields = document.get("fields") or {}
            conn.execute(
                """
                INSERT INTO credit_summaries (
                  case_id, document_id, active_loan_balance, credit_card_used_amount,
                  credit_card_total_limit, current_overdue_count, historical_overdue_count,
                  inquiry_count_3m, new_loan_count_3m
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id) DO UPDATE SET
                  document_id = excluded.document_id,
                  active_loan_balance = excluded.active_loan_balance,
                  credit_card_used_amount = excluded.credit_card_used_amount,
                  credit_card_total_limit = excluded.credit_card_total_limit,
                  current_overdue_count = excluded.current_overdue_count,
                  historical_overdue_count = excluded.historical_overdue_count,
                  inquiry_count_3m = excluded.inquiry_count_3m,
                  new_loan_count_3m = excluded.new_loan_count_3m
                """,
                (
                    state.case_id,
                    document["document_id"],
                    _to_float(fields.get("active_loan_balance")),
                    _to_float(fields.get("credit_card_used_amount")),
                    _to_float(fields.get("credit_card_total_limit")),
                    _to_int(fields.get("current_overdue_count")),
                    _to_int(fields.get("historical_overdue_count")),
                    _to_int(fields.get("inquiry_count_3m")),
                    _to_int(fields.get("new_loan_count_3m")),
                ),
            )

    def _upsert_risks(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        for risk in state.risk_candidates:
            conn.execute(
                """
                INSERT INTO risk_candidates (
                  risk_id, case_id, category, severity, title, description,
                  evidence_ids_json, source, suggested_action, policy_refs_json, human_review_status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(risk_id) DO UPDATE SET
                  category = excluded.category,
                  severity = excluded.severity,
                  title = excluded.title,
                  description = excluded.description,
                  evidence_ids_json = excluded.evidence_ids_json,
                  source = excluded.source,
                  suggested_action = excluded.suggested_action,
                  policy_refs_json = excluded.policy_refs_json,
                  human_review_status = excluded.human_review_status
                """,
                (
                    risk.risk_id,
                    state.case_id,
                    risk.category,
                    risk.severity,
                    risk.title,
                    risk.description,
                    _json_dumps(risk.evidence_ids),
                    risk.source,
                    risk.suggested_action,
                    _json_dumps(risk.policy_refs),
                    risk.human_review_status,
                ),
            )

    def _upsert_external_verifications(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        for check in state.extracted_facts.get("external_verifications", []):
            conn.execute(
                """
                INSERT INTO external_verifications (
                  check_id, case_id, document_id, row_number, system, check_type,
                  status, normalized_status, conclusion, summary, fields_json,
                  differences_json, evidence_id, sanitized_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, check_id) DO UPDATE SET
                  document_id = excluded.document_id,
                  row_number = excluded.row_number,
                  system = excluded.system,
                  check_type = excluded.check_type,
                  status = excluded.status,
                  normalized_status = excluded.normalized_status,
                  conclusion = excluded.conclusion,
                  summary = excluded.summary,
                  fields_json = excluded.fields_json,
                  differences_json = excluded.differences_json,
                  evidence_id = excluded.evidence_id,
                  sanitized_json = excluded.sanitized_json
                """,
                (
                    str(check.get("check_id")),
                    state.case_id,
                    check.get("document_id"),
                    _to_int(check.get("row_number")),
                    check.get("system"),
                    check.get("check_type"),
                    check.get("status"),
                    check.get("normalized_status"),
                    check.get("conclusion") or check.get("result"),
                    check.get("summary") or check.get("message"),
                    _json_dumps(check.get("fields", {})),
                    _json_dumps(check.get("differences", {})),
                    check.get("evidence_id"),
                    _json_dumps(check),
                ),
            )

    def _upsert_review_tasks(self, conn: sqlite3.Connection, state: ReviewState) -> None:
        for task in state.extracted_facts.get("review_tasks", []):
            conn.execute(
                """
                INSERT INTO review_tasks (
                  task_id, case_id, task_type, title, description, status, priority,
                  owner_role, target_ids_json, evidence_ids_json, risk_category,
                  risk_code, generated_by, created_at, sanitized_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, task_id) DO UPDATE SET
                  task_type = excluded.task_type,
                  title = excluded.title,
                  description = excluded.description,
                  status = excluded.status,
                  priority = excluded.priority,
                  owner_role = excluded.owner_role,
                  target_ids_json = excluded.target_ids_json,
                  evidence_ids_json = excluded.evidence_ids_json,
                  risk_category = excluded.risk_category,
                  risk_code = excluded.risk_code,
                  generated_by = excluded.generated_by,
                  created_at = excluded.created_at,
                  sanitized_json = excluded.sanitized_json
                """,
                (
                    task.get("task_id"),
                    state.case_id,
                    task.get("task_type"),
                    task.get("title"),
                    task.get("description"),
                    task.get("status"),
                    task.get("priority"),
                    task.get("owner_role"),
                    _json_dumps(task.get("target_ids", [])),
                    _json_dumps(task.get("evidence_ids", [])),
                    task.get("risk_category"),
                    task.get("risk_code"),
                    task.get("generated_by"),
                    task.get("created_at"),
                    _json_dumps(task),
                ),
            )


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cases (
  case_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  domain TEXT NOT NULL,
  graph_version TEXT NOT NULL,
  domain_pack_version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
  document_id TEXT PRIMARY KEY,
  case_id TEXT NOT NULL,
  document_type TEXT NOT NULL,
  sanitized_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_spans (
  evidence_id TEXT PRIMARY KEY,
  case_id TEXT NOT NULL,
  document_id TEXT NOT NULL,
  document_type TEXT NOT NULL,
  text_excerpt TEXT NOT NULL,
  page INTEGER,
  table_row INTEGER,
  parsed_value_json TEXT,
  confidence REAL NOT NULL,
  produced_by TEXT NOT NULL,
  source_hash TEXT
);

CREATE INDEX IF NOT EXISTS idx_evidence_case_document
  ON evidence_spans(case_id, document_id, table_row);

CREATE TABLE IF NOT EXISTS extracted_fields (
  case_id TEXT NOT NULL,
  document_id TEXT NOT NULL,
  document_type TEXT NOT NULL,
  field_name TEXT NOT NULL,
  field_value_json TEXT NOT NULL,
  evidence_id TEXT,
  PRIMARY KEY (case_id, document_id, field_name)
);

CREATE INDEX IF NOT EXISTS idx_extracted_fields_case_type
  ON extracted_fields(case_id, document_type);

CREATE TABLE IF NOT EXISTS bank_transactions (
  case_id TEXT NOT NULL,
  document_id TEXT NOT NULL,
  row_number INTEGER NOT NULL,
  txn_date TEXT,
  summary TEXT,
  counterparty TEXT,
  direction TEXT,
  amount REAL,
  balance REAL,
  evidence_id TEXT,
  PRIMARY KEY (case_id, document_id, row_number)
);

CREATE INDEX IF NOT EXISTS idx_bank_transactions_case_date
  ON bank_transactions(case_id, txn_date, row_number);

CREATE INDEX IF NOT EXISTS idx_bank_transactions_case_direction
  ON bank_transactions(case_id, direction, summary);

CREATE TABLE IF NOT EXISTS credit_summaries (
  case_id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL,
  active_loan_balance REAL,
  credit_card_used_amount REAL,
  credit_card_total_limit REAL,
  current_overdue_count INTEGER,
  historical_overdue_count INTEGER,
  inquiry_count_3m INTEGER,
  new_loan_count_3m INTEGER
);

CREATE TABLE IF NOT EXISTS risk_candidates (
  risk_id TEXT PRIMARY KEY,
  case_id TEXT NOT NULL,
  category TEXT NOT NULL,
  severity TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  evidence_ids_json TEXT NOT NULL,
  source TEXT NOT NULL,
  suggested_action TEXT NOT NULL,
  policy_refs_json TEXT NOT NULL,
  human_review_status TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_risk_candidates_case_category
  ON risk_candidates(case_id, category);

CREATE TABLE IF NOT EXISTS external_verifications (
  check_id TEXT NOT NULL,
  case_id TEXT NOT NULL,
  document_id TEXT,
  row_number INTEGER,
  system TEXT,
  check_type TEXT,
  status TEXT,
  normalized_status TEXT,
  conclusion TEXT,
  summary TEXT,
  fields_json TEXT NOT NULL,
  differences_json TEXT NOT NULL,
  evidence_id TEXT,
  sanitized_json TEXT NOT NULL,
  PRIMARY KEY (case_id, check_id)
);

CREATE INDEX IF NOT EXISTS idx_external_verifications_case_status
  ON external_verifications(case_id, normalized_status, check_type);

CREATE TABLE IF NOT EXISTS review_tasks (
  task_id TEXT NOT NULL,
  case_id TEXT NOT NULL,
  task_type TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL,
  status TEXT NOT NULL,
  priority TEXT NOT NULL,
  owner_role TEXT NOT NULL,
  target_ids_json TEXT NOT NULL,
  evidence_ids_json TEXT NOT NULL,
  risk_category TEXT,
  risk_code TEXT,
  generated_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  sanitized_json TEXT NOT NULL,
  PRIMARY KEY (case_id, task_id)
);

CREATE INDEX IF NOT EXISTS idx_review_tasks_case_status
  ON review_tasks(case_id, status, task_type);
"""
