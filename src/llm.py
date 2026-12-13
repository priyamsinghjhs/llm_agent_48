"""Open-stack LLM client supporting Gemini, OpenAI, Anthropic, Ollama, and deterministic fallback."""
from __future__ import annotations

import socket
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from src.config import Settings, get_settings

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover
    OpenAI = None  # type: ignore


@dataclass(frozen=True)
class LLMResponse:
    """Result from an LLM completion or deterministic fallback."""

    text: str
    provider: str
    model: str
    fallback_used: bool = False
    error: str | None = None


def _ollama_reachable(base_url: str, timeout: float = 0.35) -> bool:
    """Fast TCP check to avoid hanging when Ollama is not running locally."""
    try:
        parsed = urlparse(base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 11434
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def resolve_provider(preferred: str | None = None, settings: Settings | None = None) -> tuple[str, str]:
    """Resolve the active LLM provider and model without Cloudflare dependencies."""
    cfg = settings or get_settings()
    choice = (preferred or cfg.llm_provider or "auto").strip().lower()

    if choice == "gemini" and cfg.gemini_api_key:
        return "gemini", cfg.gemini_model
    if choice == "openai" and cfg.openai_api_key:
        return "openai", cfg.openai_model
    if choice == "anthropic" and cfg.anthropic_api_key:
        return "anthropic", cfg.anthropic_model
    if choice == "ollama":
        return "ollama", cfg.ollama_model
    if choice == "deterministic":
        return "deterministic", "neuro-symbolic-rules-v1"

    # Auto-resolution priority: Gemini -> OpenAI -> Anthropic -> reachable Ollama -> Deterministic
    if cfg.gemini_api_key:
        return "gemini", cfg.gemini_model
    if cfg.openai_api_key:
        return "openai", cfg.openai_model
    if cfg.anthropic_api_key:
        return "anthropic", cfg.anthropic_model
    if _ollama_reachable(cfg.ollama_base_url):
        return "ollama", cfg.ollama_model
    return "deterministic", "neuro-symbolic-rules-v1"


def _call_openai_compatible(
    *,
    api_key: str,
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    json_mode: bool,
) -> str:
    if OpenAI is None:
        raise RuntimeError("openai package is not installed")
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=30.0)
    kwargs: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(**kwargs)
    return (resp.choices[0].message.content or "").strip()


def _call_anthropic(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
) -> str:
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 1200,
        "temperature": temperature,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    blocks = data.get("content", [])
    return "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()


def complete_text(
    system_prompt: str,
    user_prompt: str,
    *,
    fallback_text: str,
    preferred_provider: str | None = None,
    temperature: float = 0.1,
    json_mode: bool = False,
) -> LLMResponse:
    """Invoke the resolved LLM provider, falling back cleanly to deterministic output."""
    cfg = get_settings()
    provider, model = resolve_provider(preferred_provider, cfg)

    if provider == "deterministic":
        return LLMResponse(text=fallback_text, provider=provider, model=model, fallback_used=True)

    try:
        if provider == "gemini":
            text = _call_openai_compatible(
                api_key=cfg.gemini_api_key,
                base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                json_mode=json_mode,
            )
        elif provider == "openai":
            text = _call_openai_compatible(
                api_key=cfg.openai_api_key,
                base_url=cfg.openai_base_url,
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                json_mode=json_mode,
            )
        elif provider == "ollama":
            text = _call_openai_compatible(
                api_key="ollama",
                base_url=cfg.ollama_base_url,
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                json_mode=json_mode,
            )
        elif provider == "anthropic":
            text = _call_anthropic(
                api_key=cfg.anthropic_api_key,
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
            )
        else:
            return LLMResponse(text=fallback_text, provider="deterministic", model="neuro-symbolic-rules-v1", fallback_used=True)

        if not text:
            return LLMResponse(text=fallback_text, provider="deterministic", model="neuro-symbolic-rules-v1", fallback_used=True, error="Empty model response")
        return LLMResponse(text=text, provider=provider, model=model, fallback_used=False)
    except Exception as exc:  # noqa: BLE001
        return LLMResponse(
            text=fallback_text,
            provider="deterministic",
            model="neuro-symbolic-rules-v1",
            fallback_used=True,
            error=f"{provider} call failed: {exc}",
        )
