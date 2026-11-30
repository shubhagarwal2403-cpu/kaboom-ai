"""Stage 15: Deterministic configuration and secrets management via .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class PipelineConfig:
    """Immutable configuration for deterministic pipeline execution."""

    llm_provider: str = "deterministic"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    timeout_seconds: int = 30
    max_retries: int = 2
    ocr_confidence_threshold: float = 0.55
    account_link_threshold: float = 0.78
    account_link_margin: float = 0.08
    log_level: str = "INFO"
    storage_dir: Path = Path("storage")
    prompt_version: str = "v1.0.0"

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "PipelineConfig":
        """Load configuration from environment variables and optional .env file."""
        if env_file and env_file.exists():
            load_dotenv(env_file, override=False)
        else:
            load_dotenv(override=False)

        return cls(
            llm_provider=os.getenv("LLM_PROVIDER", "deterministic").strip().lower(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip(),
            timeout_seconds=int(os.getenv("PIPELINE_TIMEOUT_SECONDS", "30")),
            max_retries=int(os.getenv("PIPELINE_MAX_RETRIES", "2")),
            ocr_confidence_threshold=float(os.getenv("OCR_CONFIDENCE_THRESHOLD", "0.55")),
            account_link_threshold=float(os.getenv("ACCOUNT_LINK_THRESHOLD", "0.78")),
            account_link_margin=float(os.getenv("ACCOUNT_LINK_MARGIN", "0.08")),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
            storage_dir=Path(os.getenv("STORAGE_DIR", "storage")),
            prompt_version=os.getenv("PROMPT_VERSION", "v1.0.0").strip(),
        )
