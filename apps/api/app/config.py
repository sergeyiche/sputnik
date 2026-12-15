from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_origins: str = "http://localhost:5173"

    llm_provider: str = "gigachat"
    vector_store: str = "chroma"
    rag_top_k: int = 5
    session_cookie_name: str = "parkinson_session"
    session_max_messages: int = 20

    admin_username: str = ""
    admin_password: str = ""
    admin_session_ttl_minutes: int = 480
    admin_cookie_name: str = "oracool_admin"
    admin_cookie_secure: bool = False
    admin_max_upload_mb: int = 50
    platform_base_domain: str = "spootnik.ru"
    platform_db_path: str = ""
    data_root: str = ""
    sandbox_base_url: str = "https://ognivo.spootnik.online"

    mail_transport: str = "smtp"
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_security: str = "none"  # none | starttls | ssl
    mailtrap_api_key: str = ""
    mailtrap_use_sandbox: bool = True
    mailtrap_inbox_id: str = ""
    mailtrap_sender_email: str = "noreply@spootnik.online"
    mailtrap_sender_name: str = "ИИ-Ассистент Спутник"
    password_reset_ttl_minutes: int = 60

    # Care / MAX / SMS
    care_enabled: bool = False
    care_worker_enabled: bool = False
    care_email_worker_enabled: bool = False
    care_email_poll_seconds: int = 15
    care_channels_bootstrap: bool = False
    care_legacy_tenant_slug: str = ""
    care_shadow_mode: bool = True
    care_dev_mode: bool = False
    care_profile_updater_enabled: bool = False
    care_tick_seconds: int = 15
    care_worker_concurrency: int = 1
    max_mode: str = "mock"  # mock|webhook|polling|off
    max_bot_token: str = ""
    max_chat_bot: str = ""
    max_chat_bot_id: str = ""
    max_bot_username: str = ""
    max_webhook_secret: str = ""
    max_webhook_url: str = ""
    max_api_base: str = "https://platform-api2.max.ru"
    max_ca_bundle_file: str = ""
    max_bot_intro_default: str = ""
    sms_mode: str = "mock"
    sms_provider: str = ""
    sms_api_key: str = ""
    sms_sender: str = ""
    sms_webhook_secret: str = ""

    # VK community bot
    vk_mode: str = "mock"  # mock|callback|polling
    vk_api_base: str = "https://api.vk.ru/method"
    vk_api_version: str = "5.199"
    vk_group_id: str = ""
    vk_community_token: str = ""
    vk_community_name: str = ""
    vk_callback_secret: str = ""
    vk_callback_confirmation: str = ""
    vk_callback_url: str = ""

    @property
    def max_token(self) -> str:
        """Support both MAX_BOT_TOKEN and the bot-platform MAX_CHAT_BOT name."""
        return (self.max_bot_token or self.max_chat_bot).strip()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
