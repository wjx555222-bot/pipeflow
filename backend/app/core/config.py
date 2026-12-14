from pydantic_settings import BaseSettings
from pydantic import field_validator, Field


class Settings(BaseSettings):
    code_runner_enabled: bool = False
    code_runner_image: str = "python:3.12-alpine"
    model_connection_encryption_key: str = ""
    model_connection_allowed_origins: str = ""
    model_timeout_seconds: float = Field(default=30, gt=0, le=120)
    database_url: str = "sqlite+aiosqlite:///./pipeflow.db"
    secret_key: str = ""
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-flash"
    agentflow_base_url: str = "http://127.0.0.1:8001"
    redis_url: str = "redis://localhost:6379/0"  # Legacy setting; no Redis service is required.
    max_workers: int = 4
    websocket_ping_interval: int = 30

    @field_validator("model_connection_encryption_key")
    @classmethod
    def connection_encryption_key(cls, value: str) -> str:
        if value and len(value) < 32:
            raise ValueError("MODEL_CONNECTION_ENCRYPTION_KEY must have at least 32 characters")
        return value

    @field_validator("secret_key")
    @classmethod
    def strong_secret(cls, value: str) -> str:
        if len(value) < 32 or any(word in value.lower() for word in ("change-me", "change-in-production", "your-secret")):
            raise ValueError("Set SECRET_KEY to a unique random secret of at least 32 characters before starting")
        return value

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
