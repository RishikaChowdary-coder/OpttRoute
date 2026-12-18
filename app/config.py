from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator
from datetime import time


class Settings(BaseSettings):
    app_name: str = "OptRoute"
    app_env: str = "development"
    database_url: str = "postgresql+psycopg://optroute:optroute_local@localhost:5432/optroute"
    jwt_secret: str = "development-only-change-me-before-sharing"
    jwt_expire_minutes: int = 720
    default_timezone: str = "Asia/Kolkata"
    default_locale: str = "en-IN"
    default_currency: str = "INR"
    order_cutoff_local: time = time(22, 0)
    travel_provider_name: str = "synthetic_test_matrix_v1"
    optimizer_time_limit_seconds: int = Field(default=5, gt=0, le=60)
    max_planning_orders: int = Field(default=200, gt=0, le=1000)
    delivery_service_minutes: int = Field(default=4, ge=0, le=120)
    rider_turnaround_minutes: int = Field(default=5, ge=0, le=240)
    optimization_distance_weight: int = Field(default=1, ge=0)
    optimization_time_weight: int = Field(default=20, ge=0)
    route_activation_penalty: int = Field(default=1000, ge=0)
    demo_password: str = "DemoOnly!234"
    seed_demo_data: bool = True
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @model_validator(mode="after")
    def secure_production_settings(self):
        if self.app_env.lower() == "production":
            if (len(self.jwt_secret) < 32 or self.jwt_secret == "development-only-change-me-before-sharing"
                    or "replace" in self.jwt_secret.lower()):
                raise ValueError("Production requires a unique JWT_SECRET of at least 32 characters")
            if self.seed_demo_data:
                raise ValueError("SEED_DEMO_DATA must be false in production")
            if self.travel_provider_name == "synthetic_test_matrix_v1":
                raise ValueError("Production cannot use the synthetic test travel provider")
        return self


settings = Settings()
