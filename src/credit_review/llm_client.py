from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from typing import Any


TRUTHY = {"1", "true", "yes", "on"}
LLMApiMode = Literal["chat_completions", "responses"]
_DOTENV_LOADED = False


@dataclass(frozen=True)
class LLMConfig:
    enabled: bool
    model: str
    base_url: str
    api_key: str | None
    api_mode: LLMApiMode
    timeout_seconds: float
    max_tokens: int
    temperature: float
    reasoning_effort: str | None
    disabled_reason: str | None = None
    agent: str | None = None
    profile: str = "cheap_first"
    routed_from_model: str | None = None
    routing_reason: str | None = None

    @property
    def api_key_configured(self) -> bool:
        return bool(self.api_key)

    @property
    def endpoint(self) -> str:
        if self.api_mode == "responses":
            return _responses_endpoint(self.base_url)
        return _chat_completions_endpoint(self.base_url)

    def public_status(self) -> dict[str, Any]:
        return {
            "provider": "openai_compatible",
            "enabled": self.enabled,
            "model": self.model,
            "base_url": self.base_url,
            "endpoint": self.endpoint,
            "api_mode": self.api_mode,
            "api_key_configured": self.api_key_configured,
            "timeout_seconds": self.timeout_seconds,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "reasoning_effort": self.reasoning_effort,
            "reasoning_parameter": "reasoning.effort" if self.api_mode == "responses" else None,
            "disabled_reason": self.disabled_reason,
            "agent": self.agent,
            "profile": self.profile,
            "routed_from_model": self.routed_from_model,
            "routing_reason": self.routing_reason,
        }


def load_llm_config(agent_name: str | None = None) -> LLMConfig:
    load_dotenv_if_present()
    enabled_raw = os.getenv("CREDIT_REVIEW_LLM_ENABLED", "0").strip().lower()
    enabled_requested = enabled_raw in TRUTHY
    api_key = os.getenv("CREDIT_REVIEW_LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("CREDIT_REVIEW_LLM_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1"
    base_model = os.getenv("CREDIT_REVIEW_LLM_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-4o-mini"
    profile = _normalize_model_profile(os.getenv("CREDIT_REVIEW_LLM_PROFILE"))
    model, routed_from_model, routing_reason = _resolve_agent_model(
        base_model=base_model,
        profile=profile,
        agent_name=agent_name,
    )
    api_mode = _normalize_api_mode(os.getenv("CREDIT_REVIEW_LLM_API_MODE"))
    timeout_seconds = float(_agent_env(agent_name, "TIMEOUT_SECONDS", "60"))
    max_tokens = int(_agent_env(agent_name, "MAX_TOKENS", "2200"))
    temperature = float(_agent_env(agent_name, "TEMPERATURE", "0.2"))
    reasoning_effort = _normalize_reasoning_effort(os.getenv("CREDIT_REVIEW_LLM_REASONING_EFFORT"))

    disabled_reason = None
    if not enabled_requested:
        disabled_reason = "Set CREDIT_REVIEW_LLM_ENABLED=1 to enable LLM-backed agents."
    elif not api_key:
        disabled_reason = "Missing CREDIT_REVIEW_LLM_API_KEY or OPENAI_API_KEY."

    return LLMConfig(
        enabled=enabled_requested and bool(api_key),
        model=model,
        base_url=base_url.rstrip("/"),
        api_key=api_key,
        api_mode=api_mode,
        timeout_seconds=timeout_seconds,
        max_tokens=max_tokens,
        temperature=temperature,
        reasoning_effort=reasoning_effort,
        disabled_reason=disabled_reason,
        agent=agent_name,
        profile=profile,
        routed_from_model=routed_from_model,
        routing_reason=routing_reason,
    )


def load_dotenv_if_present(path: str | Path | None = None) -> Path | None:
    """Load a local .env file without overwriting real environment variables."""
    global _DOTENV_LOADED
    if path is None and os.getenv("CREDIT_REVIEW_DISABLE_DOTENV", "").strip().lower() in TRUTHY:
        _DOTENV_LOADED = True
        return None
    if path is None and _DOTENV_LOADED:
        return None

    dotenv_path = Path(path) if path else _find_dotenv()
    if path is None:
        _DOTENV_LOADED = True
    if not dotenv_path or not dotenv_path.exists():
        return None

    for raw_line in dotenv_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = _strip_env_value(value.strip())
        if key and key not in os.environ:
            os.environ[key] = value
    return dotenv_path


class OpenAICompatibleClient:
    def __init__(self, config: LLMConfig | None = None) -> None:
        self.config = config or load_llm_config()

    def chat(self, messages: list[dict[str, str]], *, json_mode: bool = False) -> str:
        if not self.config.enabled or not self.config.api_key:
            reason = self.config.disabled_reason or "LLM client is disabled."
            raise RuntimeError(reason)

        payload = self._build_payload(messages, json_mode=json_mode)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.config.endpoint,
            data=data,
            headers={
                "Authorization": f"Bearer {self.config.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code}: {detail[:800]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM request failed: {exc.reason}") from exc

        parsed = json.loads(body)
        content = _extract_response_text(parsed)
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("LLM response content is empty.")
        return content.strip()

    def _build_payload(self, messages: list[dict[str, str]], *, json_mode: bool = False) -> dict[str, Any]:
        if self.config.api_mode == "responses":
            instructions, input_text = _messages_to_responses_parts(messages)
            payload: dict[str, Any] = {
                "model": self.config.model,
                "input": input_text,
                "max_output_tokens": self.config.max_tokens,
                "temperature": self.config.temperature,
            }
            if instructions:
                payload["instructions"] = instructions
            if self.config.reasoning_effort:
                payload["reasoning"] = {"effort": self.config.reasoning_effort}
            return payload

        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload


def _chat_completions_endpoint(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return f"{url}/chat/completions"
    return f"{url}/v1/chat/completions"


def _find_dotenv() -> Path | None:
    candidates = [Path.cwd(), *Path.cwd().parents]
    module_root = Path(__file__).resolve()
    candidates.extend(module_root.parents)
    seen: set[Path] = set()
    for base in candidates:
        if base in seen:
            continue
        seen.add(base)
        path = base / ".env"
        if path.exists():
            return path
    return None


def _strip_env_value(value: str) -> str:
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _responses_endpoint(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/responses"):
        return url
    if url.endswith("/v1"):
        return f"{url}/responses"
    return f"{url}/v1/responses"


def _agent_key(agent_name: str | None) -> str | None:
    aliases = {
        "risk_analysis_agent": "RISK",
        "evidence_citation_critic_agent": "CRITIC",
        "report_agent": "REPORT",
    }
    return aliases.get(agent_name or "")


def _agent_env(agent_name: str | None, suffix: str, default: str) -> str:
    key = _agent_key(agent_name)
    if key:
        value = os.getenv(f"CREDIT_REVIEW_LLM_{key}_{suffix}")
        if value is not None and value.strip():
            return value.strip()
    return os.getenv(f"CREDIT_REVIEW_LLM_{suffix}", default).strip()


def _agent_model_override(agent_name: str | None) -> str | None:
    key = _agent_key(agent_name)
    if not key:
        return None
    value = os.getenv(f"CREDIT_REVIEW_LLM_{key}_MODEL")
    return value.strip() if value and value.strip() else None


def _normalize_model_profile(value: str | None) -> str:
    normalized = (value or "cheap_first").strip().lower().replace("-", "_")
    aliases = {
        "cheap": "cheap_first",
        "cost_first": "cheap_first",
        "economy": "cheap_first",
        "hybrid": "balanced",
        "quality_first": "strong_all",
        "strong": "strong_all",
    }
    normalized = aliases.get(normalized, normalized)
    if normalized not in {"cheap_first", "balanced", "strong_all"}:
        return "cheap_first"
    return normalized


def _resolve_agent_model(
    *,
    base_model: str,
    profile: str,
    agent_name: str | None,
) -> tuple[str, str | None, str | None]:
    explicit = _agent_model_override(agent_name)
    if explicit:
        return explicit, base_model, f"agent_override:{_agent_key(agent_name)}"

    cheap_model = os.getenv("CREDIT_REVIEW_LLM_CHEAP_MODEL")
    strong_model = os.getenv("CREDIT_REVIEW_LLM_STRONG_MODEL")
    cheap_model = cheap_model.strip() if cheap_model and cheap_model.strip() else None
    strong_model = strong_model.strip() if strong_model and strong_model.strip() else None

    if profile == "strong_all" and strong_model:
        return strong_model, base_model, "profile:strong_all"
    if profile == "balanced" and agent_name == "risk_analysis_agent" and strong_model:
        return strong_model, base_model, "profile:balanced:risk_analysis_strong"
    if profile in {"cheap_first", "balanced"} and cheap_model:
        return cheap_model, base_model, f"profile:{profile}:cheap_default"
    return base_model, None, "base_model"


def _normalize_api_mode(value: str | None) -> LLMApiMode:
    if not value:
        return "chat_completions"
    normalized = value.strip().lower().replace("-", "_")
    aliases = {
        "chat": "chat_completions",
        "chat_completion": "chat_completions",
        "chat_completions": "chat_completions",
        "responses": "responses",
        "response": "responses",
    }
    mode = aliases.get(normalized)
    if mode not in {"chat_completions", "responses"}:
        raise ValueError("CREDIT_REVIEW_LLM_API_MODE must be chat_completions or responses.")
    return mode  # type: ignore[return-value]


def _normalize_reasoning_effort(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    aliases = {
        "低": "low",
        "中": "medium",
        "高": "high",
        "超高": "xhigh",
        "无": "none",
        "very_high": "xhigh",
        "very-high": "xhigh",
        "x-high": "xhigh",
        "extra_high": "xhigh",
        "extra-high": "xhigh",
    }
    normalized = aliases.get(normalized, normalized)
    allowed = {"none", "minimal", "low", "medium", "high", "xhigh"}
    if normalized not in allowed:
        raise ValueError(
            "CREDIT_REVIEW_LLM_REASONING_EFFORT must be one of "
            "none, minimal, low, medium, high, xhigh, 无, 低, 中, 高, 超高."
        )
    return normalized


def _messages_to_responses_parts(messages: list[dict[str, str]]) -> tuple[str, str]:
    instruction_parts = []
    input_parts = []
    for message in messages:
        role = message.get("role", "user")
        content = str(message.get("content", ""))
        if role in {"system", "developer"}:
            instruction_parts.append(content)
        else:
            input_parts.append(f"{role}: {content}")
    return "\n\n".join(instruction_parts).strip(), "\n\n".join(input_parts).strip()


def _extract_response_text(parsed: dict[str, Any]) -> str:
    if isinstance(parsed.get("output_text"), str):
        return parsed["output_text"]

    output_text_parts: list[str] = []
    for item in parsed.get("output", []) or []:
        if not isinstance(item, dict):
            continue
        for content_item in item.get("content", []) or []:
            if not isinstance(content_item, dict):
                continue
            text = content_item.get("text")
            if isinstance(text, str):
                output_text_parts.append(text)
    if output_text_parts:
        return "\n".join(output_text_parts)

    choices = parsed.get("choices") or []
    if choices:
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            text_parts = [part.get("text", "") for part in content if isinstance(part, dict)]
            joined = "\n".join(part for part in text_parts if part)
            if joined.strip():
                return joined
        reasoning = message.get("reasoning")
        if isinstance(reasoning, str) and reasoning.strip():
            return reasoning

    return ""
