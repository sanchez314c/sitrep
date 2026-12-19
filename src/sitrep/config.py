"""Environment-driven configuration for SITREP."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(key: str, default: bool = False) -> bool:
    v = os.environ.get(key, "")
    if not v:
        return default
    return v.strip().lower() in ("1", "true", "yes")


def _env_int(key: str, default: int) -> int:
    v = os.environ.get(key)
    return int(v) if v else default


def _env_str(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


@dataclass(frozen=True)
class Config:
    # Paths
    data_dir: Path = field(default_factory=lambda: Path("data"))

    # Network binding
    bind_host: str = "0.0.0.0"
    bind_port: int = 18447

    # LLM  (A1)
    llm_api_key: str = ""
    llm_base_url: str = "https://api.z.ai/api/anthropic"
    llm_model_strong: str = "glm-5.3"
    llm_model_flash: str = "glm-5.3-flash"
    daily_token_budget: int = 1_500_000  # A2
    brief_interval_s: int = 900  # 15 min
    flash_batch_cadence_s: int = 60
    llm_max_calls_per_min: int = 12
    llm_max_concurrency: int = 2
    llm_timeout_flash_s: int = 60
    llm_timeout_strong_s: int = 120

    # X (A3/A4)
    x_bearer_token: str = ""
    x_daily_post_cap: int = 600
    x_poll_interval_s: int = 120
    xai_enabled: bool = False
    xai_api_key: str = ""

    # Scheduler
    global_concurrency: int = 40
    per_host_concurrency: int = 2
    per_host_gap_s: float = 1.0
    max_response_bytes: int = 5 * 1024 * 1024  # 5 MB

    # Retention
    article_retention_days: int = 14

    # Feature flags
    disable_network_tasks: bool = False

    version: str = "0.1.0"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sitrep.db"

    @property
    def sources_path(self) -> Path:
        return self.data_dir / "sources.json"

    @classmethod
    def from_env(cls) -> Config:
        return cls(
            data_dir=Path(_env_str("SITREP_DATA_DIR", "data")),
            bind_host=_env_str("SITREP_HOST", "0.0.0.0"),
            bind_port=_env_int("SITREP_PORT", 18447),
            llm_api_key=_env_str("SITREP_LLM_API_KEY", _env_str("ZAI_API_KEY")),
            llm_base_url=_env_str("SITREP_LLM_BASE_URL", "https://api.z.ai/api/anthropic"),
            llm_model_strong=_env_str("SITREP_LLM_MODEL_STRONG", "glm-5.3"),
            llm_model_flash=_env_str("SITREP_LLM_MODEL_FLASH", "glm-5.3-flash"),
            daily_token_budget=_env_int("SITREP_DAILY_TOKEN_BUDGET", 1_500_000),
            brief_interval_s=_env_int("SITREP_BRIEF_INTERVAL_S", 900),
            flash_batch_cadence_s=_env_int("SITREP_FLASH_BATCH_CADENCE_S", 60),
            x_bearer_token=_env_str("X_BEARER_TOKEN"),
            x_daily_post_cap=_env_int("SITREP_X_DAILY_POST_CAP", 600),
            x_poll_interval_s=_env_int("SITREP_X_POLL_INTERVAL_S", 120),
            xai_enabled=_env_bool("SITREP_XAI_ENABLED"),
            xai_api_key=_env_str("XAI_API_KEY"),
            disable_network_tasks=_env_bool("SITREP_DISABLE_NETWORK_TASKS"),
        )
