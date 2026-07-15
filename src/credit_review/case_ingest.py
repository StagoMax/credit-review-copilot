from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .privacy import deidentify_case

IMPORTED_CASE_DIR = Path("data/imported_cases")
CASE_SCHEMA_VERSION = "credit_review_case_v2"
REQUIRED_DOCUMENT_TYPES = {"loan_application", "income_proof", "bank_statement", "credit_summary"}


def import_case_payload(
    payload: dict[str, Any],
    *,
    source_system: str = "upstream_los",
    operator: str = "demo_reviewer",
    case_dir: str | Path = IMPORTED_CASE_DIR,
) -> dict[str, Any]:
    case = normalize_case_payload(payload, source_system=source_system, operator=operator)
    return save_imported_case(case, case_dir=case_dir)


def import_case_files(
    files: list[tuple[str, bytes]],
    *,
    source_system: str = "upstream_los",
    operator: str = "demo_reviewer",
    case_dir: str | Path = IMPORTED_CASE_DIR,
) -> dict[str, Any]:
    expanded = _expand_zip_files(files)
    base_payload: dict[str, Any] | None = None
    documents: list[dict[str, Any]] = []
    warnings: list[str] = []
    for file_index, (filename, content) in enumerate(expanded, start=1):
        suffix = Path(filename).suffix.lower()
        try:
            if suffix == ".json":
                payload = json.loads(content.decode("utf-8-sig"))
                if isinstance(payload, dict) and base_payload is None:
                    base_payload = payload
                elif isinstance(payload, dict):
                    documents.extend(_documents_from_payload(payload))
                else:
                    warnings.append(f"file_{file_index}: JSON 顶层不是对象，已跳过。")
            elif suffix == ".csv":
                documents.append(_bank_statement_from_csv(filename, content))
            elif suffix in {".txt", ".md"}:
                documents.append(_text_document(filename, content.decode("utf-8-sig", errors="replace")))
            elif suffix == ".xlsx":
                documents.append(_bank_statement_from_xlsx(filename, content))
            elif suffix == ".pdf":
                documents.append(_pdf_text_document(filename, content))
            else:
                warnings.append(f"file_{file_index}: 暂不支持的材料格式，已记录但未解析。")
        except Exception as exc:  # pragma: no cover - defensive for user files
            warnings.append(f"file_{file_index}: 解析失败，{type(exc).__name__}")
    if base_payload:
        base = normalize_case_payload(base_payload, source_system=source_system, operator=operator)
        base["documents"].extend(documents)
    else:
        base = normalize_case_payload(
            {
                "case_id": f"import_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{uuid4().hex[:6]}",
                "documents": documents,
            },
            source_system=source_system,
            operator=operator,
        )
    base.setdefault("metadata", {})
    base["metadata"]["import_warnings"] = [*base["metadata"].get("import_warnings", []), *warnings]
    return save_imported_case(base, case_dir=case_dir)


def build_supplemented_case(
    base_case: dict[str, Any],
    supplement_payload: dict[str, Any],
    *,
    source_system: str = "supplement_channel",
    operator: str = "demo_reviewer",
) -> dict[str, Any]:
    base_case = json.loads(json.dumps(base_case, ensure_ascii=False))
    documents = _documents_from_payload(supplement_payload)
    if not documents:
        note = str(supplement_payload.get("note") or supplement_payload.get("text") or "").strip()
        documents = [_text_document("supplement.txt", note or "补件材料已回收，待人工核验。")]
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    source_case_id = base_case.get("case_id", f"case_{uuid4().hex[:8]}")
    base_case["case_id"] = f"{source_case_id}_sup_{timestamp}_{uuid4().hex[:4]}"
    for index, document in enumerate(documents, start=1):
        document["document_id"] = document.get("document_id") or f"doc_supplement_{timestamp}_{index}"
        document["source_stage"] = "supplement"
    base_case.setdefault("documents", []).extend(documents)
    base_case.setdefault("metadata", {})
    base_case["metadata"].update(
        {
            "schema_version": CASE_SCHEMA_VERSION,
            "source_system": source_system,
            "operator": operator,
            "source_case_id": source_case_id,
            "supplemented_at": _now_iso(),
            "supplement_count": len(documents),
        }
    )
    base_case["metadata"]["missing_required_documents"] = missing_required_documents(base_case)
    return deidentify_case(base_case)


def save_imported_case(case: dict[str, Any], *, case_dir: str | Path = IMPORTED_CASE_DIR) -> dict[str, Any]:
    case_dir_path = Path(case_dir)
    case_dir_path.mkdir(parents=True, exist_ok=True)
    if not (isinstance(case.get("metadata"), dict) and case["metadata"].get("schema_version") == CASE_SCHEMA_VERSION):
        case = normalize_case_payload(case)
    else:
        case["documents"] = [_normalize_document(doc, index) for index, doc in enumerate(case.get("documents", []), start=1)]
        case["metadata"]["missing_required_documents"] = missing_required_documents(case)
    case = deidentify_case(case)
    path = case_dir_path / f"{case['case_id']}.json"
    path.write_text(json.dumps(case, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "case": case,
        "case_id": case["case_id"],
        "path": str(path),
        "schema_version": CASE_SCHEMA_VERSION,
        "document_count": len(case.get("documents", [])),
        "missing_required_documents": missing_required_documents(case),
        "warnings": case.get("metadata", {}).get("import_warnings", []),
    }


def normalize_case_payload(
    payload: dict[str, Any],
    *,
    source_system: str = "upstream_los",
    operator: str = "demo_reviewer",
) -> dict[str, Any]:
    if "case" in payload and isinstance(payload["case"], dict):
        payload = payload["case"]
    case_id = _safe_case_id(str(payload.get("case_id") or payload.get("application_id") or f"import_{uuid4().hex[:10]}"))
    documents = _documents_from_payload(payload)
    case = {
        "case_id": case_id,
        "documents": [_normalize_document(doc, index) for index, doc in enumerate(documents, start=1)],
        "ground_truth": payload.get("ground_truth", {}),
        "metadata": {
            **(payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}),
            "schema_version": CASE_SCHEMA_VERSION,
            "source_system": source_system,
            "operator": operator,
            "imported_at": payload.get("imported_at") or _now_iso(),
        },
    }
    case["metadata"]["missing_required_documents"] = missing_required_documents(case)
    return deidentify_case(case)


def missing_required_documents(case: dict[str, Any]) -> list[str]:
    present = {doc.get("document_type") for doc in case.get("documents", [])}
    return sorted(REQUIRED_DOCUMENT_TYPES - present)


def _documents_from_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(payload.get("documents"), list):
        return [doc for doc in payload["documents"] if isinstance(doc, dict)]
    docs: list[dict[str, Any]] = []
    if isinstance(payload.get("loan_application"), dict) or isinstance(payload.get("application"), dict):
        docs.append({"document_type": "loan_application", "fields": payload.get("loan_application") or payload.get("application")})
    if isinstance(payload.get("income_proof"), dict) or isinstance(payload.get("income"), dict):
        docs.append({"document_type": "income_proof", "fields": payload.get("income_proof") or payload.get("income")})
    if isinstance(payload.get("bank_statement"), dict):
        statement = dict(payload["bank_statement"])
        statement.setdefault("document_type", "bank_statement")
        docs.append(statement)
    elif isinstance(payload.get("transactions"), list):
        docs.append({"document_type": "bank_statement", "transactions": payload["transactions"]})
    if isinstance(payload.get("credit_summary"), dict) or isinstance(payload.get("credit"), dict):
        docs.append({"document_type": "credit_summary", "fields": payload.get("credit_summary") or payload.get("credit")})
    if isinstance(payload.get("external_verification"), dict):
        verification = dict(payload["external_verification"])
        verification.setdefault("document_type", "external_verification")
        docs.append(verification)
    elif isinstance(payload.get("external_checks"), list):
        docs.append({"document_type": "external_verification", "checks": payload["external_checks"]})
    return docs


def _normalize_document(document: dict[str, Any], index: int) -> dict[str, Any]:
    normalized = dict(document)
    normalized["document_type"] = _normalize_document_type(normalized.get("document_type") or normalized.get("type") or "")
    normalized["document_id"] = f"doc_{_document_type_id(normalized['document_type'])}_{index:03d}"
    normalized["source_document_ref"] = _source_document_ref(
        normalized.get("source_document_ref"),
        document_id=normalized["document_id"],
    )
    normalized.pop("raw_text", None)
    normalized.pop("source_file", None)
    normalized.pop("file_name", None)
    normalized.pop("filename", None)
    if normalized["document_type"] == "bank_statement":
        normalized["transactions"] = [_normalize_transaction(row) for row in normalized.get("transactions", [])]
    if normalized["document_type"] == "external_verification":
        normalized["checks"] = [_normalize_check(row, idx) for idx, row in enumerate(normalized.get("checks", []), start=1)]
    if "fields" in normalized and isinstance(normalized["fields"], dict):
        normalized["fields"] = _normalize_numeric_fields(normalized["fields"])
    return normalized


def _bank_statement_from_csv(filename: str, content: bytes) -> dict[str, Any]:
    text = content.decode("utf-8-sig", errors="replace")
    sample = text[:2048]
    dialect = csv.Sniffer().sniff(sample) if "," in sample or "\t" in sample else csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    transactions = [_normalize_transaction(row) for row in reader]
    return {
        "document_type": "bank_statement",
        "transactions": transactions,
    }


def _bank_statement_from_xlsx(filename: str, content: bytes) -> dict[str, Any]:
    try:
        import openpyxl  # type: ignore
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ValueError("缺少 openpyxl，当前环境无法解析 Excel；请先转为 CSV 或安装 openpyxl。") from exc
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        transactions = []
    else:
        headers = [str(value or "").strip() for value in rows[0]]
        transactions = [_normalize_transaction(dict(zip(headers, row))) for row in rows[1:] if any(value is not None for value in row)]
    return {
        "document_type": "bank_statement",
        "transactions": transactions,
    }


def _text_document(filename: str, text: str) -> dict[str, Any]:
    document_type = _infer_document_type(filename, text)
    fields = _parse_key_values(text)
    doc: dict[str, Any] = {
        "document_type": document_type,
    }
    if document_type in {"loan_application", "income_proof", "credit_summary"}:
        doc["fields"] = _normalize_numeric_fields(fields)
    else:
        doc["fields"] = fields
    return doc


def _pdf_text_document(filename: str, content: bytes) -> dict[str, Any]:
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(content))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        if not text.strip():
            text = "PDF 无可解析文本层，生产环境应调用 OCR 平台。"
    except Exception:
        text = "PDF 未解析。Demo 仅接入文本层 PDF，扫描件由上游 OCR 平台返回结构化结果。"
    return _text_document(filename, text)


def _normalize_transaction(row: dict[str, Any]) -> dict[str, Any]:
    get = _case_insensitive_get
    amount = _to_number(get(row, "amount", "金额", "交易金额", "发生额", "收入", "支出"))
    direction = str(get(row, "direction", "收支", "借贷方向", "交易方向") or "").lower()
    if direction in {"收入", "入账", "贷", "credit", "in", "收入/in"}:
        direction = "in"
    elif direction in {"支出", "出账", "借", "debit", "out", "支出/out"}:
        direction = "out"
    elif amount is not None and amount < 0:
        direction = "out"
        amount = abs(amount)
    else:
        direction = "in"
    return {
        "date": str(get(row, "date", "交易日期", "日期", "入账日期") or "").strip(),
        "summary": str(get(row, "summary", "摘要", "交易摘要", "用途", "备注") or "").strip(),
        "counterparty": str(get(row, "counterparty", "对手方", "对方户名", "交易对手", "对方账户名称") or "").strip(),
        "direction": direction,
        "amount": amount or 0,
        "balance": _to_number(get(row, "balance", "余额", "账户余额")) or 0,
    }


def _normalize_check(row: dict[str, Any], index: int) -> dict[str, Any]:
    check = dict(row)
    check.setdefault("check_id", f"vf_{index:03d}")
    check.setdefault("system", "上游核验接口")
    check.setdefault("status", "unknown")
    check.setdefault("summary", check.get("conclusion", "外部核验结果已接入。"))
    return check


def _parse_key_values(text: str) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    alias = {
        "申请人": "applicant_name",
        "姓名": "person_name",
        "单位": "employer_name",
        "工作单位": "employer_name",
        "月收入": "monthly_income",
        "申报收入": "declared_monthly_income",
        "申请金额": "loan_amount",
        "贷款金额": "loan_amount",
        "贷款用途": "loan_purpose",
        "用途": "loan_purpose",
        "贷款期限": "loan_term_months",
        "现有负债": "declared_existing_debt",
        "贷款余额": "active_loan_balance",
        "信用卡已用额度": "credit_card_used_amount",
        "信用卡总额度": "credit_card_total_limit",
        "当前逾期": "current_overdue_count",
        "历史逾期": "historical_overdue_count",
        "近3个月查询": "inquiry_count_3m",
    }
    for line in text.splitlines():
        match = re.match(r"\s*([^:：=]+)\s*[:：=]\s*(.+?)\s*$", line)
        if not match:
            continue
        key = alias.get(match.group(1).strip(), _snake(match.group(1).strip()))
        fields[key] = match.group(2).strip()
    return fields


def _normalize_numeric_fields(fields: dict[str, Any]) -> dict[str, Any]:
    numeric_keys = {
        "declared_monthly_income",
        "monthly_income",
        "loan_amount",
        "loan_term_months",
        "declared_existing_debt",
        "active_loan_balance",
        "credit_card_used_amount",
        "credit_card_total_limit",
        "current_overdue_count",
        "historical_overdue_count",
        "inquiry_count_3m",
        "new_loan_count_3m",
    }
    return {key: (_to_number(value) if key in numeric_keys else value) for key, value in fields.items()}


def _normalize_document_type(value: str) -> str:
    text = str(value).strip().lower()
    mapping = {
        "application": "loan_application",
        "loan_application": "loan_application",
        "申请表": "loan_application",
        "income": "income_proof",
        "income_proof": "income_proof",
        "收入证明": "income_proof",
        "statement": "bank_statement",
        "bank_statement": "bank_statement",
        "银行流水": "bank_statement",
        "credit": "credit_summary",
        "credit_summary": "credit_summary",
        "征信摘要": "credit_summary",
        "external": "external_verification",
        "external_verification": "external_verification",
        "verification_results": "external_verification",
        "外部核验": "external_verification",
    }
    return mapping.get(text, text or "supporting_material")


def _infer_document_type(filename: str, text: str) -> str:
    probe = f"{filename}\n{text[:300]}".lower()
    if any(term in probe for term in ["application", "申请表", "贷款用途", "申请金额"]):
        return "loan_application"
    if any(term in probe for term in ["income", "收入证明", "月收入", "工作单位"]):
        return "income_proof"
    if any(term in probe for term in ["credit", "征信", "逾期", "查询"]):
        return "credit_summary"
    if any(term in probe for term in ["verification", "核验", "二维码", "验真"]):
        return "external_verification"
    return "supporting_material"


def _expand_zip_files(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    expanded: list[tuple[str, bytes]] = []
    for filename, content in files:
        if Path(filename).suffix.lower() != ".zip":
            expanded.append((filename, content))
            continue
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                expanded.append((info.filename, zf.read(info)))
    return expanded


def _case_insensitive_get(row: dict[str, Any], *keys: str) -> Any:
    lookup = {str(key).strip().lower(): value for key, value in row.items()}
    for key in keys:
        lowered = key.strip().lower()
        if lowered in lookup:
            return lookup[lowered]
    return None


def _to_number(value: Any) -> float | int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return value
    text = re.sub(r"[,，￥元\s]", "", str(value))
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def _safe_case_id(value: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_\-]+", "_", value).strip("_")
    return safe[:80] or f"import_{uuid4().hex[:10]}"


def _document_type_id(value: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()
    return safe[:40] or "supporting_material"


def _source_document_ref(value: Any, *, document_id: str) -> str:
    candidate = str(value or "").strip()
    if re.fullmatch(r"(?:los|image|ocr|doc|review):[A-Za-z0-9_-]{8,128}", candidate):
        return candidate
    return f"review:{document_id}"


def _slug(value: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", value).strip("_")
    return safe[:32] or uuid4().hex[:8]


def _snake(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_") or "field"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
