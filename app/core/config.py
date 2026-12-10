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
    paystack_secret_key: str | None = None
    paystack_base_url: str = "https://api.paystack.co"
    dojah_app_id: str | None = None
    dojah_secret_key: str | None = None
    dojah_base_url: str = "https://sandbox.dojah.io"
    supabase_url: str | None = None
    supabase_anon_key: str | None = None
    supabase_service_role_key: str | None = None
    resend_api_key: str | None = None
    scheduler_enabled: bool = True
    scheduler_interval_seconds: int = 60

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
