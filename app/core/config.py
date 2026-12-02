"""Application configuration loaded from environment variables and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Set

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized application settings backed by Pydantic BaseSettings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_name: str = "Repo-Ranger Pro"
    app_version: str = "2.0.0"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"

    # Multi-provider LLM configuration (OpenRouter + Google Gemini)
    llm_provider: str = "auto"
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_reasoning_enabled: bool = False
    gemini_api_key: str = ""
    api_key: str = ""

    # Primary & fallback model names loaded from .env
    llm_model: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    llm_fallback_model: str = "google/gemini-carbon-latest"

    # Optional per-agent overrides (inherit llm_model if left blank)
    analyst_model: str = ""
    developer_model: str = ""
    reviewer_model: str = ""
    chat_model: str = ""

    # PostgreSQL primary DSN (override with sqlite:///... for lightweight local tests)
    database_url: str = "postgresql+psycopg2://reporanger:reporanger@localhost:5432/reporanger"
    auto_create_tables: bool = True
    sql_echo: bool = False

    # Ingestion & context chunking configuration
    output_dir: Path = Path("ai_agents")
    temp_clone_dir: Path = Path("data/cloned_repos")
    context_cache_dir: Path = Path("data/context_bundles")
    max_context_bytes: int = 2 * 1024 * 1024
    max_file_bytes: int = 256 * 1024
    chunk_max_lines: int = 120
    chunk_overlap_lines: int = 15
    max_refactor_retries: int = 2
    allow_local_paths: bool = True

    ignore_dirs: Set[str] = {
        ".git",
        "__pycache__",
        "node_modules",
        "venv",
        ".venv",
        "env",
        ".idea",
        ".vscode",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        "cloned_repo",
        "data",
    }

    allowed_extensions: Set[str] = {
        ".py",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".html",
        ".css",
        ".java",
        ".cpp",
        ".c",
        ".h",
        ".hpp",
        ".md",
        ".json",
        ".sql",
        ".yaml",
        ".yml",
        ".toml",
        ".sh",
        ".rb",
        ".go",
        ".rs",
        ".php",
        ".cs",
        ".swift",
        ".kt",
    }

    @model_validator(mode="after")
    def _resolve_provider_keys_and_models(self) -> "Settings":
        """Auto-detect OpenRouter vs Gemini provider and populate agent model defaults."""
        provider = (self.llm_provider or "auto").strip().lower()
        key_candidate = (
            self.openrouter_api_key or self.api_key or self.gemini_api_key
        ).strip()

        if provider == "auto":
            if self.openrouter_api_key or key_candidate.startswith("sk-or-") or "/" in self.llm_model:
                provider = "openrouter"
            else:
                provider = "gemini"
        self.llm_provider = provider

        if provider == "openrouter":
            if not self.openrouter_api_key and self.api_key:
                self.openrouter_api_key = self.api_key
        else:
            if not self.gemini_api_key and self.api_key:
                self.gemini_api_key = self.api_key

        default_model = self.llm_model.strip() or "nvidia/nemotron-3-ultra-550b-a55b:free"
        if not self.analyst_model:
            self.analyst_model = default_model
        if not self.developer_model:
            self.developer_model = default_model
        if not self.reviewer_model:
            self.reviewer_model = default_model
        if not self.chat_model:
            self.chat_model = default_model

        return self

    def has_active_llm_key(self) -> bool:
        """Return True if an API key is configured for the active provider."""
        if self.llm_provider == "openrouter":
            return bool(self.openrouter_api_key.strip() or self.api_key.strip())
        return bool(self.gemini_api_key.strip())

    def ensure_directories(self) -> None:
        """Create required artifact and temporary storage directories."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.temp_clone_dir.mkdir(parents=True, exist_ok=True)
        self.context_cache_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
