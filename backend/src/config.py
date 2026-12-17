"""Application configuration and deterministic tenant/thread identifiers."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


# Resolve from this file rather than the process working directory.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
IS_VERCEL = bool(os.environ.get("VERCEL"))
RUNTIME_DATA_DIR = Path("/tmp/finance-skills-agent") if IS_VERCEL else PROJECT_ROOT


class Settings(BaseSettings):
    """Typed runtime configuration loaded from environment or .env."""

    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "vercel" if IS_VERCEL else "development"
    app_secret_key: str = "dev-only-change-in-production-32bytes"
    skills_dir: Path = Field(default=PROJECT_ROOT / "skills")
    skills_lock_path: Path = Field(default=PROJECT_ROOT / "skills.lock.json")

    sqlite_db_path: Path = Field(default=RUNTIME_DATA_DIR / "finance_demo.db")
    checkpoint_db_path: Path = Field(default=RUNTIME_DATA_DIR / "checkpoints_demo.db")
    audit_db_path: Path = Field(default=RUNTIME_DATA_DIR / "audit_ledger.db")
    dataset_db_path: Path = Field(default=RUNTIME_DATA_DIR / "datasets_cache.db")
    image_cache_db_path: Path = Field(default=RUNTIME_DATA_DIR / "images_cache.db")
    market_cache_db_path: Path = Field(default=RUNTIME_DATA_DIR / "market_cache.db")
    chat_history_db_path: Path = Field(default=RUNTIME_DATA_DIR / "chat_history.db")
    market_cache_ttl_seconds: int = 900

    database_url: str | None = None
    api_auth_token: str | None = None
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    llm_api_key: str | None = None
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_model: str = "gemini-3.1-flash-lite"
    llm_fallback_model: str | None = "gemini-3-flash-preview,gemini-3.5-flash-lite"
    sec_live_mode: bool = False
    tavily_api_key: str | None = None
    brave_api_key: str | None = None

    def resolved_llm_api_key(self) -> str | None:
        return self.llm_api_key or self.gemini_api_key or self.openai_api_key

    sec_edgar_user_agent: str = "DamcoFinanceAudit/1.0 (finops-eng@example.com)"
    sec_max_rps: float = 8.0

    mcp_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:8000,http://localhost:8000"
    enable_security_sandbox: bool = False
    sql_default_limit: int = 500
    ssrf_max_image_bytes: int = 5 * 1024 * 1024

    def allowed_origins_set(self) -> set[str]:
        origins = {o.strip() for o in self.mcp_allowed_origins.split(",") if o.strip()}
        vercel_url = os.environ.get("VERCEL_URL")
        if vercel_url:
            origins.add(f"https://{vercel_url.strip().rstrip('/')}")
        return origins


def build_tenant_thread_id(tenant_id: str, user_id: str, session_id: str) -> str:
    """Derive a deterministic, tenant-isolated LangGraph thread identifier.

    Never trust raw client-supplied thread IDs across tenant boundaries.
    """
    for label, value in (("tenant_id", tenant_id), ("user_id", user_id), ("session_id", session_id)):
        if not value or ":" in value or len(value) > 128:
            raise ValueError(f"Invalid {label} for composite thread key")
    digest = hashlib.sha256(f"{tenant_id}:{user_id}:{session_id}".encode("utf-8")).hexdigest()[:16]
    return f"{tenant_id}:{user_id}:{session_id}:{digest}"


settings = Settings()
