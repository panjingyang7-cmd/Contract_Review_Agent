from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[1]

class Settings(BaseSettings):
    worker_lease_seconds: int = Field(default=90, ge=6, le=3600)
    worker_heartbeat_seconds: int = Field(default=15, ge=1, le=300)
    database_url: str = "postgresql+psycopg://contract:contract@localhost:5432/contracts"
    jwt_secret: str = ""
    model_api_key: str = ""
    model_base_url: str = "https://api.deepseek.com/v1"
    model_name: str = "deepseek-chat"
    milvus_uri: str = "http://localhost:19530"
    milvus_collection: str = "contract_knowledge"
    embedding_model: str = "models/bge-small-zh-v1.5"
    storage_dir: str = "storage"
    cors_origins: str = "http://localhost:5173"
    bootstrap_admin_email: str = "admin@example.com"
    bootstrap_admin_password: str = ""
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")

    @model_validator(mode="after")
    def validate_worker_timing(self):
        if self.worker_lease_seconds < self.worker_heartbeat_seconds * 3:
            raise ValueError("工作进程租约至少应为心跳间隔的 3 倍")
        return self

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_dir)
        return path if path.is_absolute() else PROJECT_ROOT / path


@lru_cache
def settings() -> Settings:
    return Settings()
