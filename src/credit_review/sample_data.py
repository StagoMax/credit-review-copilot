from __future__ import annotations

from copy import deepcopy


SAMPLE_CASE = {
    "case_id": "case_income_mismatch",
    "documents": [
        {
            "document_id": "doc_application",
            "document_type": "loan_application",
            "fields": {
                "applicant_name": "张三",
                "employer_name": "上海星河科技有限公司",
                "declared_monthly_income": 28000,
                "loan_amount": 200000,
                "loan_term_months": 36,
                "loan_purpose": "房屋装修",
                "declared_existing_debt": 50000,
            },
        },
        {
            "document_id": "doc_income",
            "document_type": "income_proof",
            "fields": {
                "person_name": "张三",
                "employer_name": "上海星河科技有限公司",
                "monthly_income": 28000,
                "job_title": "销售经理",
                "issue_date": "2026-01-10",
                "seal_detected": True,
            },
        },
        {
            "document_id": "doc_statement",
            "document_type": "bank_statement",
            "transactions": [
                {"date": "2025-07-25", "summary": "工资", "counterparty": "上海星河科技有限公司", "direction": "in", "amount": 9000, "balance": 12600},
                {"date": "2025-08-25", "summary": "工资", "counterparty": "上海星河科技有限公司", "direction": "in", "amount": 9200, "balance": 13350},
                {"date": "2025-09-25", "summary": "工资", "counterparty": "上海星河科技有限公司", "direction": "in", "amount": 8800, "balance": 10900},
                {"date": "2025-10-25", "summary": "工资", "counterparty": "上海星河科技有限公司", "direction": "in", "amount": 9100, "balance": 11800},
                {"date": "2025-11-25", "summary": "工资", "counterparty": "上海星河科技有限公司", "direction": "in", "amount": 9000, "balance": 12650},
                {"date": "2025-12-15", "summary": "转入", "counterparty": "李某", "direction": "in", "amount": 50000, "balance": 62650},
                {"date": "2025-12-16", "summary": "转出", "counterparty": "李某", "direction": "out", "amount": 49800, "balance": 12850},
                {"date": "2025-12-25", "summary": "工资", "counterparty": "上海星河科技有限公司", "direction": "in", "amount": 9100, "balance": 21950},
            ],
        },
        {
            "document_id": "doc_credit",
            "document_type": "credit_summary",
            "fields": {
                "active_loan_balance": 168000,
                "credit_card_used_amount": 132000,
                "credit_card_total_limit": 180000,
                "current_overdue_count": 0,
                "historical_overdue_count": 2,
                "inquiry_count_3m": 9,
                "new_loan_count_3m": 2,
            },
        },
        {
            "document_id": "doc_external_verification",
            "document_type": "external_verification",
            "checks": [
                {
                    "check_id": "vf_identity_001",
                    "system": "身份二要素核验接口",
                    "check_type": "identity_two_factor",
                    "status": "pass",
                    "conclusion": "一致",
                    "summary": "姓名与证件号核验一致。",
                    "fields": {"name_match": True, "id_no_match": True},
                },
                {
                    "check_id": "vf_statement_001",
                    "system": "银行流水验真接口",
                    "check_type": "bank_statement_authenticity",
                    "status": "pass",
                    "conclusion": "验真通过",
                    "summary": "流水文件来源和基础格式校验通过。",
                    "fields": {"tamper_detected": False, "account_name_match": True},
                },
                {
                    "check_id": "vf_invoice_001",
                    "system": "电子票据二维码查验接口",
                    "check_type": "invoice_qr_verification",
                    "status": "pass",
                    "conclusion": "票据字段一致",
                    "summary": "装修合同相关电子票据二维码查验通过，金额和抬头一致。",
                    "fields": {"invoice_amount": 68000, "buyer_name_match": True, "seller_status": "正常"},
                },
                {
                    "check_id": "vf_business_001",
                    "system": "工商信息查询接口",
                    "check_type": "business_registry",
                    "status": "pass",
                    "conclusion": "企业存续",
                    "summary": "用人单位工商状态为存续，未见吊销注销。",
                    "fields": {"company_status": "存续", "abnormal_operation": False},
                },
                {
                    "check_id": "vf_judicial_001",
                    "system": "司法风险查询接口",
                    "check_type": "judicial_risk",
                    "status": "pass",
                    "conclusion": "无明显异常",
                    "summary": "申请人未命中公开失信或被执行风险。",
                    "fields": {"dishonest_hit": False, "enforcement_hit": False},
                },
                {
                    "check_id": "vf_multi_borrowing_001",
                    "system": "多头借贷查询接口",
                    "check_type": "multi_borrowing",
                    "status": "warning",
                    "conclusion": "近期查询偏高",
                    "summary": "近 3 个月多机构查询活跃，需结合征信摘要复核。",
                    "fields": {"institution_inquiry_count_3m": 9, "risk_level": "medium"},
                },
            ],
        },
    ],
    "ground_truth": {
        "expected_categories": ["income_consistency", "cashflow_anomaly", "credit_pressure"],
    },
}


def get_sample_case() -> dict:
    return deepcopy(SAMPLE_CASE)
