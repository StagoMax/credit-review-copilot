from __future__ import annotations

from credit_review.llm_client import LLMConfig, OpenAICompatibleClient, load_dotenv_if_present, load_llm_config


def make_config(*, api_mode: str, reasoning_effort: str | None = None) -> LLMConfig:
    return LLMConfig(
        enabled=True,
        model="test-model",
        base_url="https://api.example.com/v1",
        api_key="test-key",
        api_mode=api_mode,  # type: ignore[arg-type]
        timeout_seconds=30,
        max_tokens=512,
        temperature=0.2,
        reasoning_effort=reasoning_effort,
    )


def test_responses_payload_uses_official_reasoning_object():
    client = OpenAICompatibleClient(make_config(api_mode="responses", reasoning_effort="high"))
    payload = client._build_payload(
        [
            {"role": "system", "content": "你是信审报告智能体。"},
            {"role": "user", "content": "生成报告。"},
        ]
    )

    assert payload["model"] == "test-model"
    assert payload["instructions"] == "你是信审报告智能体。"
    assert payload["input"] == "user: 生成报告。"
    assert payload["max_output_tokens"] == 512
    assert payload["reasoning"] == {"effort": "high"}
    assert "reasoning_effort" not in payload


def test_chat_completions_payload_does_not_send_reasoning_effort():
    client = OpenAICompatibleClient(make_config(api_mode="chat_completions", reasoning_effort="high"))
    messages = [{"role": "user", "content": "生成报告。"}]
    payload = client._build_payload(messages)

    assert payload["messages"] == messages
    assert payload["max_tokens"] == 512
    assert "reasoning" not in payload
    assert "reasoning_effort" not in payload


def test_chat_completions_json_mode_uses_response_format():
    client = OpenAICompatibleClient(make_config(api_mode="chat_completions"))
    messages = [{"role": "user", "content": "return json"}]

    payload = client._build_payload(messages, json_mode=True)

    assert payload["messages"] == messages
    assert payload["response_format"] == {"type": "json_object"}


def test_load_dotenv_without_overriding_real_environment(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        """
        # local secrets
        CREDIT_REVIEW_LLM_ENABLED=1
        CREDIT_REVIEW_LLM_API_KEY="from-env-file"
        CREDIT_REVIEW_LLM_BASE_URL=https://env.example.com/v1
        CREDIT_REVIEW_LLM_MODEL=env-model # inline comment
        CREDIT_REVIEW_LLM_API_MODE=responses
        CREDIT_REVIEW_LLM_REASONING_EFFORT=高
        """,
        encoding="utf-8",
    )
    monkeypatch.delenv("CREDIT_REVIEW_LLM_ENABLED", raising=False)
    monkeypatch.setenv("CREDIT_REVIEW_LLM_API_KEY", "real-env-wins")

    loaded = load_dotenv_if_present(env_path)
    config = load_llm_config()

    assert loaded == env_path
    assert config.enabled is True
    assert config.api_key == "real-env-wins"
    assert config.base_url == "https://env.example.com/v1"
    assert config.model == "env-model"
    assert config.api_mode == "responses"
    assert config.reasoning_effort == "high"


def test_agent_model_routing_uses_profile_and_overrides(monkeypatch):
    monkeypatch.setenv("CREDIT_REVIEW_LLM_ENABLED", "1")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_API_KEY", "test-key")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_MODEL", "base-model")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_PROFILE", "balanced")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_CHEAP_MODEL", "cheap-model")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_STRONG_MODEL", "strong-model")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_REPORT_MODEL", "report-specific-model")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_RISK_MAX_TOKENS", "4096")
    monkeypatch.setenv("CREDIT_REVIEW_LLM_REPORT_TEMPERATURE", "0.1")

    risk_config = load_llm_config(agent_name="risk_analysis_agent")
    critic_config = load_llm_config(agent_name="evidence_citation_critic_agent")
    report_config = load_llm_config(agent_name="report_agent")

    assert risk_config.model == "strong-model"
    assert risk_config.routed_from_model == "base-model"
    assert risk_config.max_tokens == 4096
    assert critic_config.model == "cheap-model"
    assert report_config.model == "report-specific-model"
    assert report_config.temperature == 0.1
    assert report_config.public_status()["profile"] == "balanced"
