from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    database_url: str = "sqlite:///./optrroute.db"
    jwt_secret_key: str = "development-only-change-me-please"
    access_token_expire_minutes: int = 30
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    road_routing_base_url: str | None = None
    gps_stale_after_seconds: int = 300
    proof_storage_dir: str = "./uploads/proof"
    proof_upload_max_bytes: int = 5_242_880

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @model_validator(mode="after")
    def validate_secret(self):
        if len(self.jwt_secret_key.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET_KEY must contain at least 32 bytes")
        if self.app_env.lower() not in {"development", "test"} and self.jwt_secret_key == "development-only-change-me-please":
            raise ValueError("JWT_SECRET_KEY must be set outside development and test environments")
        if self.access_token_expire_minutes < 1:
            raise ValueError("ACCESS_TOKEN_EXPIRE_MINUTES must be positive")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

