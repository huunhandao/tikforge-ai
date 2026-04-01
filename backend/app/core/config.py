import os

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "TikForge AI"
    app_env: str = "dev"
    app_port: int = 8000

    postgres_server: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "tikforge"
    postgres_user: str = "tikforge"
    postgres_password: str = "tikforge"

    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0

    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    celery_task_max_retries: int = 3
    celery_retry_base_delay_seconds: int = 5

    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    tiktok_redirect_uri: str | None = None
    tiktok_refresh_token: str | None = None
    tiktok_account_id: str | None = None

    tts_api_key: str | None = None
    video_render_api_key: str | None = None
    storage_access_key: str | None = None
    storage_secret_key: str | None = None

    affiliate_api_key: str | None = None
    affiliate_account_id: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", case_sensitive=False)

    @property
    def sqlalchemy_database_uri(self) -> str:
        return (
            f"postgresql+psycopg2://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_server}:{self.postgres_port}/{self.postgres_db}"
        )


settings = Settings(_env_file=os.getenv("TIKFORGE_ENV_FILE", ".env"))
