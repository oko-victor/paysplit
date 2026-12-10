from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "PaySplit API"
    app_env: str = "development"
    database_url: str = "sqlite:///./paysplit.db"
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 30
    admin_email: str | None = None
    admin_password: str | None = None
    admin_token_minutes: int = 30
    cors_allowed_origins: str = ""
    field_encryption_key: str | None = None
    paystack_secret_key: str | None = None
    paystack_base_url: str = "https://api.paystack.co"
    paystack_webhook_signing_secrets: str | None = None
    supabase_url: str | None = None
    supabase_anon_key: str | None = None

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
