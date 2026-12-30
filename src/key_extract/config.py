from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Configuration, `KE_`-prefixed environment variables or a `.env` file.

    No list-typed fields. Pydantic Settings parses those as JSON from the environment,
    which produces a confusing decode error for anyone who reasonably writes
    `KE_FIELDS=a,b`.
    """

    model_config = SettingsConfigDict(env_prefix="KE_", env_file=".env", extra="ignore")

    provider: Literal["parser", "bedrock", "gemini"] = "parser"

    aws_region: str = "us-east-1"
    bedrock_model: str = "us.anthropic.claude-haiku-5-5"

    gemini_model: str = "gemini-3.1-flash-lite"

    output_dir: Path = Path("output")
    output_format: Literal["csv", "json", "excel"] = "csv"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
