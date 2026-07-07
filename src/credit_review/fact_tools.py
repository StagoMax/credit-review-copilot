from __future__ import annotations

from pathlib import Path
from typing import Any

from .fact_store import FactStore


class CreditFactTools:
    """Controlled fact tools for the credit review workflow.

    These methods are the boundary a future LLM/agent should call. Most business
    questions are expressed as typed tools; raw SQL remains read-only and is kept
    for analyst/debug workflows.
    """

    def __init__(self, db_path: str | Path, case_id: str) -> None:
        self.store = FactStore(db_path)
        self.case_id = case_id

    def case_facts(self) -> dict[str, Any]:
        return self.store.get_case_facts(self.case_id)

    def application_facts(self) -> dict[str, Any]:
        return self.store.get_application_fields(self.case_id)

    def income_facts(self) -> dict[str, Any]:
        return self.store.get_income_fields(self.case_id)

    def credit_summary(self) -> dict[str, Any]:
        return self.store.get_credit_summary(self.case_id)

    def salary_stats(self) -> dict[str, Any]:
        return self.store.get_salary_stats(self.case_id)

    def fast_in_fast_out(self) -> list[dict[str, Any]]:
        return self.store.find_fast_in_fast_out(self.case_id)

    def external_verifications(self) -> list[dict[str, Any]]:
        return self.store.get_external_verifications(self.case_id)

    def review_tasks(self) -> list[dict[str, Any]]:
        return self.store.get_review_tasks(self.case_id)

    def evidence(self, evidence_id: str) -> dict[str, Any]:
        return self.store.get_evidence(evidence_id)

    def readonly_sql(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return self.store.execute_readonly(sql, params)

    def schema_summary(self) -> dict[str, Any]:
        return self.store.schema_summary()

    def tool_manifest(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "application_facts",
                "description": "Return normalized application form fields with evidence ids.",
                "input_schema": {"case_id": "implicit"},
            },
            {
                "name": "income_facts",
                "description": "Return normalized income proof fields with evidence ids.",
                "input_schema": {"case_id": "implicit"},
            },
            {
                "name": "salary_stats",
                "description": "Calculate salary-like inflow count, average, min/max and counterparties from bank statement rows.",
                "input_schema": {"case_id": "implicit"},
            },
            {
                "name": "fast_in_fast_out",
                "description": "Find adjacent same-counterparty large inflow/outflow pairs and return linked evidence ids.",
                "input_schema": {"case_id": "implicit"},
            },
            {
                "name": "external_verifications",
                "description": "Return external system verification checks such as identity, invoice QR, statement authenticity, business registry and fraud signals.",
                "input_schema": {"case_id": "implicit"},
            },
            {
                "name": "review_tasks",
                "description": "Return generated human review, supplement and phone verification tasks for this case.",
                "input_schema": {"case_id": "implicit"},
            },
            {
                "name": "evidence",
                "description": "Fetch one evidence span by evidence_id for source-grounded explanation.",
                "input_schema": {"evidence_id": "string"},
            },
            {
                "name": "readonly_sql",
                "description": "Run a single SELECT/WITH statement for analyst debugging; mutation SQL is rejected.",
                "input_schema": {"sql": "string", "params": "tuple"},
            },
            {
                "name": "schema_summary",
                "description": "Describe the read-only fact database tables, columns and indexes for scoped analysis.",
                "input_schema": {"case_id": "implicit"},
            },
        ]
