from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .mcp_oauth import EventSubscriptionStore


TRIGGER_EVENT_ID = "case.submitted"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_TYPE_LABELS = {
    "loan_application": "贷款申请表",
    "income_proof": "收入证明",
    "bank_statement": "银行流水",
    "credit_summary": "征信摘要",
    "external_verification": "外部核验材料",
}
SCENARIO_LABELS = {
    "normal": "正常材料",
    "normal_salary": "正常工资收入",
    "income_mismatch": "收入不一致",
    "cashflow_anomaly": "现金流异常",
    "credit_pressure": "信贷压力",
    "purpose_mismatch": "贷款用途不一致",
    "combo": "组合风险",
    "invoice_qr_mismatch": "发票二维码不一致",
    "verified_but_logic_suspicious": "核验通过但逻辑可疑",
}


class OpenTopiaEventError(RuntimeError):
    pass


class OpenTopiaEventPublisher:
    def __init__(
        self,
        *,
        opener: Callable[..., Any] = urlopen,
        subscription_path: Path | None = None,
    ) -> None:
        self._opener = opener
        self._subscriptions = EventSubscriptionStore(
            subscription_path or PROJECT_ROOT / ".opentopia" / "event-subscription.json"
        )

    def status(self) -> dict[str, Any]:
        subscription = self._subscriptions.load()
        return {
            "domain": "credit_review",
            "domainLabel": "信贷材料审核",
            "providerConnected": subscription is not None,
            "triggerEventId": TRIGGER_EVENT_ID,
            "error": None if subscription else "尚未由 OpenTopia Connection 完成 OAuth 授权与事件订阅。",
        }

    def preview(self, case: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        return {
            "eventId": TRIGGER_EVENT_ID,
            "idempotencyKey": _required_key(idempotency_key),
            "payload": build_credit_event_payload(case),
            "delivery": "Connection registered signed webhook",
        }

    def dispatch(self, case: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        subscription = self._subscriptions.load()
        if not subscription:
            raise OpenTopiaEventError(
                "尚未建立事件订阅。请先在 OpenTopia 创建远程 MCP Connection 并点击“连接账号”。"
            )
        envelope = self.preview(case, idempotency_key=idempotency_key)
        wire_body = {
            "eventId": envelope["eventId"],
            "idempotencyKey": envelope["idempotencyKey"],
            "payload": envelope["payload"],
        }
        encoded = json.dumps(wire_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = hmac.new(
            subscription["signingSecret"].encode("utf-8"),
            timestamp.encode("ascii") + b"." + encoded,
            hashlib.sha256,
        ).hexdigest()
        request = Request(
            subscription["callbackUrl"],
            data=encoded,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "X-OpenTopia-Timestamp": timestamp,
                "X-OpenTopia-Signature": f"v1={signature}",
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=15) as response:
                raw = response.read().decode("utf-8")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise OpenTopiaEventError(f"OpenTopia 事件入口返回 HTTP {exc.code}：{detail}") from exc
        except (URLError, TimeoutError) as exc:
            raise OpenTopiaEventError(f"无法投递 Connection 事件：{exc}") from exc
        try:
            results = json.loads(raw) if raw else []
        except json.JSONDecodeError as exc:
            raise OpenTopiaEventError("OpenTopia 返回了无法解析的事件回执。") from exc
        return {"request": envelope, "results": results, "signedDelivery": True}


def build_credit_event_payload(case: dict[str, Any]) -> dict[str, Any]:
    case_id = str(case.get("case_id") or "").strip()
    if not case_id:
        raise ValueError("case.case_id is required")
    documents = [item for item in case.get("documents") or [] if isinstance(item, dict)]
    application = next(
        (item for item in documents if item.get("document_type") == "loan_application"),
        {},
    )
    fields = application.get("fields") or {}
    document_types = sorted(
        {
            DOCUMENT_TYPE_LABELS.get(str(item.get("document_type")), str(item.get("document_type")))
            for item in documents
            if item.get("document_type")
        }
    )
    return {
        "案件名称": _credit_case_title(case_id),
        "案件编号": case_id,
        "事件类型": "信贷材料审核",
        "载荷引用": f"credit-review://demo-cases/{quote(case_id, safe='')}",
        "合成数据": True,
        "摘要": {
            "贷款金额": fields.get("loan_amount"),
            "贷款期限（月）": fields.get("loan_term_months"),
            "贷款用途": str(fields.get("loan_purpose") or ""),
            "材料数量": len(documents),
            "材料类型": document_types,
        },
    }


def _credit_case_title(case_id: str) -> str:
    scenario = case_id.removeprefix("case_")
    parts = scenario.split("_", 1)
    number = parts[0] if parts and parts[0].isdigit() else ""
    scenario_key = parts[1] if number and len(parts) > 1 else scenario
    label = SCENARIO_LABELS.get(scenario_key, scenario_key.replace("_", " "))
    prefix = f"信贷案件 {int(number)}" if number else "信贷案件"
    return f"{prefix} · {label}"


def _required_key(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("idempotency_key is required")
    return value
