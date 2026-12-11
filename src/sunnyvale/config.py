"""Configuration management for Sunnyvale using pydantic-settings."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Server
    host: str = Field(default="127.0.0.1", alias="SUNNYVALE_HOST")
    port: int = Field(default=9000, alias="SUNNYVALE_PORT")
    profile: str = Field(default="default", alias="SUNNYVALE_PROFILE")
    log_level: str = Field(default="INFO", alias="SUNNYVALE_LOG_LEVEL")
    auth_token: str = Field(default="", alias="SUNNYVALE_AUTH_TOKEN")
    allowed_hosts: str = Field(
        default="127.0.0.1,localhost,[::1]", alias="SUNNYVALE_ALLOWED_HOSTS"
    )

    # Storage & budgets
    data_dir: str = Field(default="data", alias="SUNNYVALE_DATA_DIR")
    cache_ttl_seconds: int = Field(default=1800, alias="SUNNYVALE_CACHE_TTL_SECONDS")
    max_download_bytes: int = Field(
        default=20 * 1024 * 1024, alias="SUNNYVALE_MAX_DOWNLOAD_BYTES"
    )
    default_output_budget: int = Field(
        default=16000, alias="SUNNYVALE_DEFAULT_OUTPUT_BUDGET"
    )
    http_timeout_seconds: float = Field(
        default=20.0, alias="SUNNYVALE_HTTP_TIMEOUT_SECONDS"
    )
    max_concurrency: int = Field(default=8, alias="SUNNYVALE_MAX_CONCURRENCY")

    # SearXNG (primary free self-hosted search)
    searxng_url: str = Field(
        default="http://127.0.0.1:8888", alias="SUNNYVALE_SEARXNG_URL"
    )

    # Optional commercial search fallbacks (disabled unless key is configured)
    brave_search_api_key: str = Field(default="", alias="BRAVE_SEARCH_API_KEY")
    tavily_api_key: str = Field(default="", alias="TAVILY_API_KEY")
    serpapi_api_key: str = Field(default="", alias="SERPAPI_API_KEY")
    exa_api_key: str = Field(default="", alias="EXA_API_KEY")

    # Wikipedia
    wikipedia_backend: str = Field(
        default="mediawiki", alias="SUNNYVALE_WIKIPEDIA_BACKEND"
    )
    wikipedia_lang: str = Field(default="en", alias="SUNNYVALE_WIKIPEDIA_LANG")

    # Stack Exchange
    stackexchange_api_key: str = Field(default="", alias="STACKEXCHANGE_API_KEY")

    # GitHub
    github_token: str = Field(default="", alias="GITHUB_TOKEN")

    # Context7
    context7_api_key: str = Field(default="", alias="CONTEXT7_API_KEY")

    # Scientific Literature
    semantic_scholar_api_key: str = Field(default="", alias="SEMANTIC_SCHOLAR_API_KEY")
    openalex_email: str = Field(default="", alias="OPENALEX_EMAIL")
    crossref_mailto: str = Field(default="", alias="CROSSREF_MAILTO")

    # Browser Automation
    browser_headless: bool = Field(default=True, alias="SUNNYVALE_BROWSER_HEADLESS")
    browser_allow_writes: bool = Field(
        default=False, alias="SUNNYVALE_BROWSER_ALLOW_WRITES"
    )
    browser_timeout_ms: int = Field(default=25000, alias="SUNNYVALE_BROWSER_TIMEOUT_MS")

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = REPO_ROOT / p
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def cache_db_path(self) -> Path:
        d = self.data_path / "cache"
        d.mkdir(parents=True, exist_ok=True)
        return d / "http_cache.sqlite"

    @property
    def knowledge_db_path(self) -> Path:
        d = self.data_path / "knowledge"
        d.mkdir(parents=True, exist_ok=True)
        return d / "knowledge.sqlite"

    @property
    def downloads_dir(self) -> Path:
        d = self.data_path / "downloads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def browser_profile_dir(self) -> Path:
        d = self.data_path / "browser_profile"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def skills_dir(self) -> Path:
        return REPO_ROOT / "skills"

    @property
    def allowed_hosts_list(self) -> list[str]:
        hosts = [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]
        # Include host:port variants for Starlette/MCP transport security
        expanded: list[str] = []
        for h in hosts:
            expanded.append(h)
            if ":" not in h or h.startswith("["):
                expanded.append(f"{h}:{self.port}")
                expanded.append(f"{h}:*")
        return expanded

    def configured_secrets(self) -> list[str]:
        """Return non-empty secret values for log redaction."""
        candidates = [
            self.auth_token,
            self.brave_search_api_key,
            self.tavily_api_key,
            self.serpapi_api_key,
            self.exa_api_key,
            self.stackexchange_api_key,
            self.github_token,
            self.context7_api_key,
            self.semantic_scholar_api_key,
        ]
        return [s for s in candidates if s and len(s) >= 6]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
