from __future__ import annotations

import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from credit_review import api as api_module
from credit_review.mcp_oauth import EventSubscriptionStore
from credit_review.opentopia_events import OpenTopiaEventPublisher, build_credit_event_payload


CASE = {
    "case_id": "case_income_mismatch",
    "documents": [
        {
            "document_type": "loan_application",
            "fields": {
                "loan_amount": 200_000,
                "loan_term_months": 36,
                "loan_purpose": "房屋装修",
            },
        },
        {"document_type": "bank_statement"},
    ],
}


class _JsonResponse:
    def __init__(self, payload) -> None:
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self._payload, ensure_ascii=False).encode("utf-8")


def test_event_payload_keeps_full_case_behind_connection() -> None:
    payload = build_credit_event_payload(CASE)

    assert payload["案件编号"] == "case_income_mismatch"
    assert payload["载荷引用"] == "credit-review://demo-cases/case_income_mismatch"
    assert payload["摘要"]["贷款金额"] == 200_000
    assert "documents" not in payload
    assert "connectionId" not in payload


def test_provider_status_is_derived_from_oauth_subscription(tmp_path) -> None:
    subscription_path = tmp_path / "subscription.json"
    publisher = OpenTopiaEventPublisher(subscription_path=subscription_path)

    assert publisher.status()["providerConnected"] is False

    subscription_path.write_text(
        json.dumps(
            {
                "callbackUrl": "http://127.0.0.1:8787/hooks/connections/conn-credit",
                "signingSecret": "s" * 32,
                "connectionId": "conn-credit",
            }
        ),
        encoding="utf-8",
    )

    status = publisher.status()
    assert status["providerConnected"] is True
    assert status["triggerEventId"] == "case.submitted"
    assert "connectionId" not in status

    store = EventSubscriptionStore(subscription_path)
    assert store.delete("another-connection") is False
    assert publisher.status()["providerConnected"] is True
    assert store.delete("conn-credit") is True
    assert publisher.status()["providerConnected"] is False


def test_dispatch_uses_registered_callback_and_hmac_signature(tmp_path) -> None:
    subscription_path = tmp_path / "subscription.json"
    secret = "credit-review-signing-secret-0000000"
    subscription_path.write_text(
        json.dumps(
            {
                "callbackUrl": "http://127.0.0.1:8787/hooks/connections/conn-credit",
                "signingSecret": secret,
                "connectionId": "conn-credit",
            }
        ),
        encoding="utf-8",
    )
    captured = {}

    def opener(request, **kwargs):
        captured["request"] = request
        captured["timeout"] = kwargs["timeout"]
        return _JsonResponse([{"case": {"id": "flow-case-1"}, "run": {"id": "run-1"}}])

    response = OpenTopiaEventPublisher(
        opener=opener,
        subscription_path=subscription_path,
    ).dispatch(CASE, idempotency_key="credit-event-1")

    request = captured["request"]
    timestamp = request.headers["X-opentopia-timestamp"]
    expected = hmac.new(
        secret.encode(), timestamp.encode("ascii") + b"." + request.data, hashlib.sha256
    ).hexdigest()
    assert request.full_url.endswith("/hooks/connections/conn-credit")
    assert request.headers["X-opentopia-signature"] == f"v1={expected}"
    assert json.loads(request.data)["eventId"] == "case.submitted"
    assert response["signedDelivery"] is True
    assert response["results"][0]["run"]["id"] == "run-1"


def test_sender_page_and_publisher_routes(monkeypatch) -> None:
    class FakePublisher:
        def status(self):
            return {"providerConnected": True, "triggerEventId": "case.submitted"}

        def preview(self, case, *, idempotency_key):
            return {"caseId": case["case_id"], "idempotencyKey": idempotency_key}

        def dispatch(self, case, *, idempotency_key):
            return {
                "results": [{"case": {"id": "flow-case-1"}, "run": {"id": "run-1"}}],
                "request": {"caseId": case["case_id"], "idempotencyKey": idempotency_key},
            }

    monkeypatch.setattr(api_module, "OpenTopiaEventPublisher", FakePublisher)
    client = TestClient(api_module.app)
    dispatch_input = {"caseId": "case_income_mismatch", "idempotencyKey": "test-key"}

    page = client.get("/opentopia-flow")
    script = client.get("/static/opentopia_flow_test.js")
    preview = client.post("/api/opentopia-flow/preview", json=dispatch_input)
    dispatched = client.post("/api/opentopia-flow/dispatch", json=dispatch_input)

    assert page.status_code == 200
    assert "手动发送信贷案件事件" in page.text
    assert "connectionSelect" not in page.text
    assert script.status_code == 200
    assert "connectionSelect" not in script.text
    assert preview.json()["caseId"] == "case_income_mismatch"
    assert dispatched.json()["results"][0]["run"]["id"] == "run-1"
    assert client.get("/api/opentopia-flow/cases/flow-case-1").status_code == 410
    assert client.get("/api/opentopia-flow/runs/run-1").status_code == 410
