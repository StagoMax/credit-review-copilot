from __future__ import annotations

import copy
import hashlib
import hmac
import os
import re
import secrets
from collections import Counter
from pathlib import Path
from typing import Any


PSEUDONYMIZATION_KEY_ENV = "CREDIT_REVIEW_PSEUDONYMIZATION_KEY"
_EPHEMERAL_DEMO_KEY = secrets.token_bytes(32)
_TOKEN_RE = re.compile(r"^\[(?:PERSON|ENTITY|PHONE|IDENTIFIER|ADDRESS|EMAIL|FILE|CASE|RUN|OPERATOR)_[A-F0-9]{12}\]$")
_FILE_TOKEN_RE = re.compile(r"^\[FILE_[A-F0-9]{12}\](?:\.[A-Za-z0-9]{1,12})?$")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_NUMBER_RE = re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])")
_BANK_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_OPAQUE_DOCUMENT_REF_RE = re.compile(r"^(?:los|image|ocr|doc|review):[A-Za-z0-9_-]{8,128}$")
_PERSON_LABEL_RE = re.compile(
    r"(?P<label>applicant(?:_name)?|person_name|account_name|customer_name|borrower_name|"
    r"name|\u59d3\u540d|\u7533\u8bf7\u4eba|\u5f00\u6237\u540d|\u8d26\u6237\u540d\u79f0)\s*[:\uff1a]\s*"
    r"(?P<value>[^\s,\uff0c;\uff1b\n]+)",
    flags=re.IGNORECASE,
)
_ENTITY_LABEL_RE = re.compile(
    r"(?P<label>counterparty|employer(?:_name)?|company(?:_name)?|\u5bf9\u624b\u65b9|"
    r"\u4ea4\u6613\u5bf9\u624b|\u5355\u4f4d|\u516c\u53f8)\s*[:\uff1a]\s*"
    r"(?P<value>[^\s,\uff0c;\uff1b\n]+)",
    flags=re.IGNORECASE,
)
_ADDRESS_LABEL_RE = re.compile(
    r"(?P<label>address|home_address|residential_address|\u4f4f\u5740|\u5c45\u4f4f\u5730\u5740)\s*[:\uff1a]\s*"
    r"(?P<value>[^\n]+)",
    flags=re.IGNORECASE,
)

_PERSON_KEYS = {
    "applicant_name", "person_name", "account_name", "customer_name", "borrower_name", "holder_name",
    "emergency_contact_name", "applicant", "\u59d3\u540d", "\u7533\u8bf7\u4eba", "\u7533\u8bf7\u4eba\u59d3\u540d",
    "\u8d26\u6237\u540d\u79f0", "\u5f00\u6237\u540d", "\u5bf9\u65b9\u6237\u540d",
}
_ENTITY_KEYS = {
    "counterparty", "employer_name", "company_name", "organization_name", "employer",
    "\u4ea4\u6613\u5bf9\u624b", "\u4ea4\u6613\u5bf9\u624b\u540d\u79f0", "\u5bf9\u624b\u65b9", "\u5bf9\u65b9\u540d\u79f0",
    "\u5355\u4f4d\u540d\u79f0", "\u5de5\u4f5c\u5355\u4f4d", "\u516c\u53f8\u540d\u79f0",
}
_PHONE_KEYS = {"phone", "phone_number", "mobile", "mobile_phone", "contact_phone", "\u624b\u673a\u53f7", "\u8054\u7cfb\u7535\u8bdd"}
_IDENTIFIER_KEYS = {
    "id_no", "id_number", "identity_number", "id_card", "bank_card", "bank_card_no", "account_no",
    "account_number", "card_number", "\u8eab\u4efd\u8bc1\u53f7", "\u8eab\u4efd\u8bc1\u53f7\u7801",
    "\u94f6\u884c\u5361\u53f7", "\u8d26\u53f7",
}
_ADDRESS_KEYS = {"address", "home_address", "residential_address", "mailing_address", "\u4f4f\u5740", "\u5c45\u4f4f\u5730\u5740"}
_EMAIL_KEYS = {"email", "email_address", "\u90ae\u7bb1"}
_FILE_KEYS = {"source_file", "file_name", "filename"}
_OPERATOR_KEYS = {"operator", "reviewer", "created_by", "updated_by"}
_TEXT_KEYS = {
    "raw_text", "text", "summary", "message", "note", "description", "text_excerpt", "conclusion",
    "remark", "remarks", "details", "comment", "comments", "title", "report_draft",
}
_LLM_FORBIDDEN_KEYS = {
    *_PERSON_KEYS,
    *_ENTITY_KEYS,
    *_PHONE_KEYS,
    *_IDENTIFIER_KEYS,
    *_ADDRESS_KEYS,
    *_EMAIL_KEYS,
    "raw_text",
    "source_file",
    "source_document_ref",
}


def deidentify_case(case: dict[str, Any]) -> dict[str, Any]:
    """Return a case safe to persist outside the upstream identity system."""
    case_copy = copy.deepcopy(case)
    pseudonymizer = Pseudonymizer(str(case_copy.get("case_id") or "unknown"))
    pseudonymizer.collect(case_copy)
    sanitized = pseudonymizer.sanitize(case_copy)
    if isinstance(sanitized, dict):
        documents = sanitized.get("documents")
        if isinstance(documents, list):
            sanitized["documents"], minimization = minimize_review_documents(documents)
        metadata = sanitized.setdefault("metadata", {})
        if isinstance(metadata, dict):
            summary = pseudonymizer.summary()
            if "minimization" not in locals():
                minimization = {"material_fields_removed": 0}
            summary["material_fields_removed"] = minimization["material_fields_removed"]
            if summary["replacements"] or summary["material_fields_removed"] or not isinstance(metadata.get("privacy"), dict):
                metadata["privacy"] = summary
    return sanitized


def deidentify_documents(documents: list[dict[str, Any]], *, case_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pseudonymizer = Pseudonymizer(case_id)
    documents_copy = copy.deepcopy(documents)
    pseudonymizer.collect(documents_copy)
    sanitized = pseudonymizer.sanitize(documents_copy)
    minimized, minimization = minimize_review_documents(sanitized)
    summary = pseudonymizer.summary()
    summary["material_fields_removed"] = minimization["material_fields_removed"]
    return minimized, summary


def deidentify_llm_context(context: dict[str, Any], *, case_id: str) -> dict[str, Any]:
    """Apply a final egress filter before material is sent to an LLM provider."""
    pseudonymizer = Pseudonymizer(case_id)
    context_copy = copy.deepcopy(context)
    pseudonymizer.collect(context_copy)
    sanitized = pseudonymizer.sanitize(context_copy)
    if isinstance(sanitized, dict):
        case_meta = sanitized.get("case")
        if isinstance(case_meta, dict):
            for key, category in (("case_id", "case"), ("run_id", "run")):
                value = case_meta.get(key)
                if value:
                    case_meta[key] = pseudonymizer.token(category, str(value))
    return sanitized


def deidentify_audit_value(value: Any, *, scope: str = "audit") -> Any:
    """Keep free-form audit metadata from becoming a secondary PII store."""
    pseudonymizer = Pseudonymizer(scope)
    value_copy = copy.deepcopy(value)
    pseudonymizer.collect(value_copy)
    return pseudonymizer.sanitize(value_copy, key="summary")


def minimize_review_documents(documents: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Remove raw material fields after extraction and retain only safe references."""
    minimized: list[dict[str, Any]] = []
    removed = 0
    for index, document in enumerate(documents, start=1):
        item = dict(document)
        document_type = _document_type_id(str(item.get("document_type") or "supporting_material"))
        document_id = f"doc_{document_type}_{index:03d}"
        source_ref = item.get("source_document_ref")
        for key in ("raw_text", "source_file", "file_name", "filename"):
            if key in item:
                item.pop(key, None)
                removed += 1
        item["document_id"] = document_id
        item["source_document_ref"] = _safe_document_ref(source_ref, document_id)
        minimized.append(item)
    return minimized, {"material_fields_removed": removed}


def find_llm_pii_leaks(value: Any) -> list[str]:
    """Return field categories that would make an LLM request unsafe to send."""
    leaks: set[str] = set()

    def visit(item: Any, key: str | None = None) -> None:
        normalized_key = (key or "").strip().lower()
        if normalized_key in _LLM_FORBIDDEN_KEYS:
            if normalized_key in {"raw_text", "source_file", "source_document_ref"}:
                leaks.add(normalized_key)
            elif isinstance(item, str) and not _TOKEN_RE.fullmatch(item):
                leaks.add(normalized_key)
        if isinstance(item, dict):
            for child_key, child_value in item.items():
                visit(child_value, str(child_key))
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child, key)
        elif isinstance(item, str):
            if _PHONE_RE.search(item):
                leaks.add("phone_pattern")
            if _ID_NUMBER_RE.search(item):
                leaks.add("identity_number_pattern")
            if _BANK_CARD_RE.search(item):
                leaks.add("bank_card_pattern")
            if _EMAIL_RE.search(item):
                leaks.add("email_pattern")

    visit(value)
    return sorted(leaks)


def pseudonymize_operator(value: str) -> str:
    return Pseudonymizer("audit_operator").token("operator", value)


class Pseudonymizer:
    def __init__(self, scope: str) -> None:
        configured_key = os.getenv(PSEUDONYMIZATION_KEY_ENV, "").strip()
        self._key = configured_key.encode("utf-8") if configured_key else _EPHEMERAL_DEMO_KEY
        self._scope = scope
        self._configured_key = bool(configured_key)
        self._tokens: dict[tuple[str, str], str] = {}
        self._replacements: dict[str, str] = {}
        self._counts: Counter[str] = Counter()

    def summary(self) -> dict[str, Any]:
        return {
            "mode": "pseudonymized",
            "key_configured": self._configured_key,
            "replacements": dict(sorted(self._counts.items())),
        }

    def sanitize(self, value: Any, *, key: str | None = None) -> Any:
        if isinstance(value, dict):
            return {item_key: self.sanitize(item_value, key=str(item_key)) for item_key, item_value in value.items()}
        if isinstance(value, list):
            return [self.sanitize(item, key=key) for item in value]
        if isinstance(value, tuple):
            return [self.sanitize(item, key=key) for item in value]
        if not isinstance(value, str):
            return value
        return self._sanitize_string(value, key)

    def collect(self, value: Any, *, key: str | None = None) -> None:
        if isinstance(value, dict):
            for item_key, item_value in value.items():
                self.collect(item_value, key=str(item_key))
        elif isinstance(value, (list, tuple)):
            for item in value:
                self.collect(item, key=key)
        elif isinstance(value, str):
            category = _category_for_key(key)
            if category and category != "file":
                self.token(category, value)

    def token(self, category: str, value: str) -> str:
        text = value.strip()
        if not text or _TOKEN_RE.fullmatch(text):
            return value
        cache_key = (category, text)
        existing = self._tokens.get(cache_key)
        if existing:
            return existing
        payload = f"{self._scope}\x1f{category}\x1f{text}".encode("utf-8")
        digest = hmac.new(self._key, payload, hashlib.sha256).hexdigest()[:12].upper()
        token = f"[{category.upper()}_{digest}]"
        self._tokens[cache_key] = token
        self._replacements.setdefault(text, token)
        self._counts[category] += 1
        return token

    def _sanitize_string(self, value: str, key: str | None) -> str:
        category = _category_for_key(key)
        if category:
            if category == "file":
                return self._file_token(value)
            return self.token(category, value)
        if (key or "").strip().lower() not in _TEXT_KEYS:
            return value

        text = self._replace_known_values(value)
        text = self._replace_labeled_values(text, _PERSON_LABEL_RE, "person")
        text = self._replace_labeled_values(text, _ENTITY_LABEL_RE, "entity")
        text = self._replace_labeled_values(text, _ADDRESS_LABEL_RE, "address")
        text = _PHONE_RE.sub(lambda match: self.token("phone", match.group(0)), text)
        text = _ID_NUMBER_RE.sub(lambda match: self.token("identifier", match.group(0)), text)
        text = _BANK_CARD_RE.sub(lambda match: self.token("identifier", match.group(0)), text)
        text = _EMAIL_RE.sub(lambda match: self.token("email", match.group(0)), text)
        return text

    def _file_token(self, value: str) -> str:
        text = value.strip()
        if not text or _FILE_TOKEN_RE.fullmatch(text):
            return value
        suffix = Path(text).suffix.lower()
        token = self.token("file", text)
        return f"{token}{suffix}" if suffix else token

    def _replace_known_values(self, text: str) -> str:
        for original, replacement in sorted(self._replacements.items(), key=lambda item: len(item[0]), reverse=True):
            if original and original in text:
                text = text.replace(original, replacement)
        return text

    def _replace_labeled_values(self, text: str, pattern: re.Pattern[str], category: str) -> str:
        def replace(match: re.Match[str]) -> str:
            return f"{match.group('label')}: {self.token(category, match.group('value'))}"

        return pattern.sub(replace, text)


def _category_for_key(key: str | None) -> str | None:
    normalized = (key or "").strip().lower()
    if normalized in _PERSON_KEYS:
        return "person"
    if normalized in _ENTITY_KEYS:
        return "entity"
    if normalized in _PHONE_KEYS:
        return "phone"
    if normalized in _IDENTIFIER_KEYS:
        return "identifier"
    if normalized in _ADDRESS_KEYS:
        return "address"
    if normalized in _EMAIL_KEYS:
        return "email"
    if normalized in _FILE_KEYS:
        return "file"
    if normalized in _OPERATOR_KEYS:
        return "operator"
    return None


def _document_type_id(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return normalized[:40] or "supporting_material"


def _safe_document_ref(value: Any, document_id: str) -> str:
    candidate = str(value or "").strip()
    if _OPAQUE_DOCUMENT_REF_RE.fullmatch(candidate):
        return candidate
    return f"review:{document_id}"
