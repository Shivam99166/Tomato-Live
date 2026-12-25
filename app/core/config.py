from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "Tomato Live"
    ENV: str = "development"
    DEBUG: bool = True

    DATABASE_URL: str = "postgresql+psycopg://postgres:postgres@localhost:5432/tomato_live"
    REDIS_URL: str = "redis://localhost:6379/0"

    JWT_SECRET: str = "dev-only-secret-change-in-production"
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440

    PAYMENT_WEBHOOK_SECRET: str = "whsec_test_secret_change_me"
    ENABLE_EVAL_HOOKS: bool = False
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""


settings = Settings()
