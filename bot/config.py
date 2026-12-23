from pydantic_settings import BaseSettings
from pydantic import model_validator
from typing import Optional


class Settings(BaseSettings):
    # Required at runtime — set BOT_TOKEN in your host environment or .env
    BOT_TOKEN: str = ""
    DATABASE_URL: str = "sqlite+aiosqlite:///./alexa.db"

    # Groq is primary; runtime fallback continues through Cloudflare, then Gemini.
    CLOUDFLARE_ACCOUNT_ID: str = ""
    CLOUDFLARE_API_TOKEN: str = ""
    # Optional second independent Cloudflare account; configure only in host secrets.
    CLOUDFLARE_ACCOUNT_ID_2: str = ""
    CLOUDFLARE_API_TOKEN_2: str = ""
    # Optional third independent Cloudflare account; must have its own account ID.
    CLOUDFLARE_ACCOUNT_ID_3: str = ""
    CLOUDFLARE_API_TOKEN_3: str = ""
    # Optional fourth independent Cloudflare account.
    CLOUDFLARE_ACCOUNT_ID_4: str = ""
    CLOUDFLARE_API_TOKEN_4: str = ""
    # Optional fifth independent Cloudflare account.
    CLOUDFLARE_ACCOUNT_ID_5: str = ""
    CLOUDFLARE_API_TOKEN_5: str = ""
    # Optional sixth independent Cloudflare account.
    CLOUDFLARE_ACCOUNT_ID_6: str = ""
    CLOUDFLARE_API_TOKEN_6: str = ""
    # Lightweight Workers AI model to reduce neuron consumption.
    CLOUDFLARE_AI_MODEL: str = "@cf/google/gemma-4-26b-a4b-it"

    # Groq is the primary chat provider; configure up to eight keys in host settings.
    GROQ_API_KEY: str = ""
    GROQ_API_KEY_1: str = ""
    GROQ_API_KEY_2: str = ""
    GROQ_API_KEY_3: str = ""
    GROQ_API_KEY_4: str = ""
    GROQ_API_KEY_5: str = ""
    GROQ_API_KEY_6: str = ""
    GROQ_API_KEY_7: str = ""
    GROQ_API_KEY_8: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-20b"

    # xAI Grok chat credentials are provided only through private host settings.
    XAI_API_KEY: str = ""
    GROK_API_KEY: str = ""
    GROK_MODEL: str = "grok-3-mini"

    # OpenAI key is supplied only through private host environment settings.
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4.1-mini"

    # Optional OpenRouter fallback; credentials remain runtime-only.
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "openrouter/free"

    # Gemini key is loaded from private runtime config; never commit a real key.
    GEMINI_API_KEY: str = ""
    GEMINI_API_KEY_1: str = ""
    GEMINI_API_KEY_2: str = ""
    GEMINI_API_KEY_3: str = ""
    GEMINI_API_KEY_4: str = ""
    GEMINI_API_KEY_5: str = ""
    GEMINI_API_KEY_6: str = ""
    GEMINI_API_KEY_7: str = ""
    GEMINI_API_KEY_8: str = ""
    # Optional comma-separated Gemini API keys; each key is tried on quota/errors.
    GEMINI_API_KEYS: str = ""
    API_KEY: str = ""
    # Use the low-cost Gemini 3.5 Flash-Lite model; Gemini 2.5 Flash is retired.
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"

    # Ollama-compatible AI provider settings; keys remain runtime-only.
    OLLAMA_API_KEY: str = ""
    OLLAMA_BASE_URL: str = "https://ollama.com"
    OLLAMA_MODEL: str = "gemma4:31b"

    WEBHOOK_URL: str = ""
    SHOP_WEBAPP_URL: str = "https://alexa-bot.fadehost.app/shop"
    WEBHOOK_SECRET: str = "guardian_x_secret"
    WEBHOOK_PORT: int = 8080
    WEBHOOK_PATH: str = "/webhook"

    REDIS_URL: str = "redis://localhost:6379/0"

    BOT_OWNER_ID: int = 0
    # Friendly aliases accepted by ALEXA deployment configs.
    OWNER_ID: int = 0
    API_ID: int = 0
    API_HASH: str = ""
    LOG_LEVEL: str = "INFO"
    ENVIRONMENT: str = "production"

    SENTRY_DSN: Optional[str] = None
    MAX_CONNECTIONS: int = 10
    POOL_SIZE: int = 5

    # All economy amounts are stored as whole Coins; existing wallet integers are preserved.
    STARTING_BALANCE: int = 100
    DAILY_REWARD: int = 500
    WEEKLY_REWARD: int = 700
    MONTHLY_REWARD: int = 2000
    REFERRAL_REWARD: int = 150
    PROTECT_COST_PER_DAY: int = 500
    REVIVE_COST: int = 250
    MAX_ROB_AMOUNT: int = 500
    ACTIVITY_XP_PER_MSG: int = 2
    MAX_WARN_COUNT: int = 3
    FLOOD_LIMIT: int = 5
    FLOOD_WINDOW: int = 10

    SUPPORTED_LANGUAGES: list[str] = ["en"]
    DEFAULT_LANGUAGE: str = "en"

    # Optional system prompt for the paid VIP Companion experience.
    VIP_COMPANION_PROMPT: str = ""

    @model_validator(mode="after")
    def fix_database_url(self) -> "Settings":
        url = self.DATABASE_URL
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://"):]
        self.DATABASE_URL = url
        return self

    @property
    def effective_owner_id(self) -> int:
        return self.BOT_OWNER_ID or self.OWNER_ID

    @property
    def is_configured(self) -> bool:
        """True only when all required runtime secrets are provided."""
        return bool(self.BOT_TOKEN)

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()


def get_gemini_api_key() -> str:
    """Get Gemini key from private runtime settings or an ignored local key file."""
    import os

    key = (settings.GEMINI_API_KEY or settings.API_KEY or
           os.getenv("GEMINI_API_KEY", "") or os.getenv("API_KEY", "")).strip()
    if key:
        return key
    try:
        from bot.gemini_secret import GEMINI_API_KEY
        return str(GEMINI_API_KEY).strip()
    except (ImportError, AttributeError, TypeError):
        return ""
