from __future__ import annotations

import json
from pathlib import Path


OUT = Path("data/synthetic_cases")


def salary_transactions(employer: str, base: int, months: int = 6) -> list[dict]:
    txns = []
    for i in range(months):
        month = 7 + i
        amount = base + ((i % 3) - 1) * 200
        txns.append({
            "date": f"2025-{month:02d}-25",
            "summary": "工资",
            "counterparty": employer,
            "direction": "in",
            "amount": amount,
            "balance": 12000 + i * 1800 + amount // 3,
        })
    return txns


def make_case(idx: int, scenario: str) -> dict:
    name = f"申请人{idx:02d}"
    employer = f"{['上海','杭州','深圳','成都'][idx % 4]}示例科技有限公司"
    purpose = "房屋装修"
    declared_income = 18000
    proof_income = 18000
    salary_base = 17800
    credit_used = 30000
    credit_limit = 150000
    inquiry_3m = 3
    new_loan_3m = 0
    transactions = salary_transactions(employer, salary_base)
    expected: list[str] = []

    if scenario == "income_mismatch":
        declared_income = 30000
        proof_income = 30000
        salary_base = 9200
        transactions = salary_transactions(employer, salary_base)
        expected.append("income_consistency")
    elif scenario == "cashflow_anomaly":
        transactions = salary_transactions(employer, salary_base)
        transactions.extend([
            {"date": "2025-12-15", "summary": "转入", "counterparty": "周某", "direction": "in", "amount": 60000, "balance": 82000},
            {"date": "2025-12-16", "summary": "转出", "counterparty": "周某", "direction": "out", "amount": 59000, "balance": 23000},
        ])
        expected.append("cashflow_anomaly")
    elif scenario == "credit_pressure":
        credit_used = 135000
        credit_limit = 180000
        inquiry_3m = 10
        new_loan_3m = 2
        expected.append("credit_pressure")
    elif scenario == "purpose_mismatch":
        purpose = "经营进货"
        transactions = salary_transactions(employer, salary_base)
        transactions.extend([
            {"date": "2025-11-20", "summary": "证券投资", "counterparty": "某证券公司", "direction": "out", "amount": 80000, "balance": 12000},
            {"date": "2025-12-02", "summary": "借贷平台还款", "counterparty": "某消费金融", "direction": "out", "amount": 15000, "balance": 9000},
        ])
        expected.append("purpose_mismatch")
    elif scenario == "combo":
        declared_income = 32000
        proof_income = 32000
        salary_base = 8800
        credit_used = 150000
        credit_limit = 190000
        inquiry_3m = 12
        new_loan_3m = 3
        transactions = salary_transactions(employer, salary_base)
        transactions.extend([
            {"date": "2025-12-14", "summary": "转入", "counterparty": "赵某", "direction": "in", "amount": 70000, "balance": 90000},
            {"date": "2025-12-15", "summary": "转出", "counterparty": "赵某", "direction": "out", "amount": 69500, "balance": 20500},
        ])
        expected.extend(["income_consistency", "cashflow_anomaly", "credit_pressure"])

    return {
        "case_id": f"case_{idx:02d}_{scenario}",
        "documents": [
            {
                "document_id": "doc_application",
                "document_type": "loan_application",
                "fields": {
                    "applicant_name": name,
                    "employer_name": employer,
                    "declared_monthly_income": declared_income,
                    "loan_amount": 120000 + idx * 1000,
                    "loan_term_months": 24,
                    "loan_purpose": purpose,
                    "declared_existing_debt": 50000,
                },
            },
            {
                "document_id": "doc_income",
                "document_type": "income_proof",
                "fields": {
                    "person_name": name,
                    "employer_name": employer,
                    "monthly_income": proof_income,
                    "job_title": "客户经理",
                    "issue_date": "2026-01-10",
                    "seal_detected": True,
                },
            },
            {
                "document_id": "doc_statement",
                "document_type": "bank_statement",
                "transactions": transactions,
            },
            {
                "document_id": "doc_credit",
                "document_type": "credit_summary",
                "fields": {
                    "active_loan_balance": 80000,
                    "credit_card_used_amount": credit_used,
                    "credit_card_total_limit": credit_limit,
                    "current_overdue_count": 0,
                    "historical_overdue_count": 1 if scenario in {"credit_pressure", "combo"} else 0,
                    "inquiry_count_3m": inquiry_3m,
                    "new_loan_count_3m": new_loan_3m,
                },
            },
        ],
        "ground_truth": {"expected_categories": expected},
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    scenarios = ["normal", "income_mismatch", "cashflow_anomaly", "credit_pressure", "purpose_mismatch", "combo"]
    for idx in range(1, 31):
        scenario = scenarios[(idx - 1) % len(scenarios)]
        path = OUT / f"generated_{idx:02d}_{scenario}.json"
        path.write_text(json.dumps(make_case(idx, scenario), ensure_ascii=False, indent=2), encoding="utf-8")
    print("generated 30 cases")


if __name__ == "__main__":
    main()
