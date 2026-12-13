"""Runtime configuration for AuditStack 48 (zero Cloudflare dependencies)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

REPO_ROOT = Path(__file__).resolve().parent.parent
if load_dotenv is not None:
    load_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    """Typed runtime settings loaded from environment variables."""

    host: str
    port: int
    base_url: str
    db_backend: str
    db_path: Path
    llm_provider: str
    gemini_api_key: str
    gemini_model: str
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    anthropic_api_key: str
    anthropic_model: str
    ollama_base_url: str
    ollama_model: str
    sandbox_mode: str
    boxlite_api_key: str
    boxlite_api_url: str
    sandcovery_api_key: str
    sandcovery_api_url: str


def get_settings() -> Settings:
    """Read current configuration from environment variables."""
    default_db = REPO_ROOT / "data" / "auditstack.db"
    env_db = os.getenv("AUDITSTACK_DB_PATH")
    return Settings(
        host=os.getenv("AUDITSTACK_HOST", "0.0.0.0"),
        port=int(os.getenv("AUDITSTACK_PORT", "8080")),
        base_url=os.getenv("AUDITSTACK_BASE_URL", "http://localhost:8080").rstrip("/"),
        db_backend=os.getenv("AUDITSTACK_DB_BACKEND", "sqlite").strip().lower(),
        db_path=Path(env_db) if env_db else default_db,
        llm_provider=os.getenv("AUDITSTACK_LLM_PROVIDER", "auto").strip().lower(),
        gemini_api_key=(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-20250514").strip(),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1").strip().rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1:8b").strip(),
        sandbox_mode=os.getenv("AUDITSTACK_SANDBOX", "auto").strip().lower(),
        boxlite_api_key=os.getenv("BOXLITE_API_KEY", "").strip(),
        boxlite_api_url=os.getenv("BOXLITE_API_URL", "https://api.boxlite.ai/v1").strip().rstrip("/"),
        sandcovery_api_key=os.getenv("SANDCOVERY_API_KEY", "").strip(),
        sandcovery_api_url=os.getenv("SANDCOVERY_API_URL", "https://api.sandcovery.com/v1").strip().rstrip("/"),
    )
