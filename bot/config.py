from pydantic_settings import BaseSettings
from pydantic import model_validator
from typing import Optional


class Settings(BaseSettings):
    # Required at runtime — set BOT_TOKEN in your host environment or .env
    BOT_TOKEN: str = ""
    DATABASE_URL: str = "sqlite+aiosqlite:///./alexa.db"

    # Cloudflare Workers AI is the first chat provider in the fallback chain.
    CLOUDFLARE_ACCOUNT_ID: str = ""
    CLOUDFLARE_API_TOKEN: str = ""
    CLOUDFLARE_AI_MODEL: str = "@cf/google/gemma-4-26b-a4b-it"

    # Groq is the third chat provider; keep its key in host environment settings.
    GROQ_API_KEY: str = ""
    GROQ_API_KEY_1: str = ""
    GROQ_API_KEY_2: str = ""
    GROQ_API_KEY_3: str = ""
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

    # Additional sequential fallback providers (keys are runtime-only).
    TOGETHER_API_KEY: str = ""
    TOGETHER_BASE_URL: str = "https://api.together.xyz/v1"
    TOGETHER_MODEL: str = "meta-llama/Llama-3.3-70B-Instruct-Turbo"

    HF_TOKEN: str = ""
    HF_BASE_URL: str = "https://router.huggingface.co/v1"
    HF_MODEL: str = "deepseek-ai/DeepSeek-V4.1-Flash:fastest"

    COHERE_API_KEY: str = ""
    COHERE_BASE_URL: str = "https://api.cohere.com/v2"
    COHERE_MODEL: str = "command-a-plus-05-2026"

    FIREWORKS_API_KEY: str = ""
    FIREWORKS_BASE_URL: str = "https://api.fireworks.ai/inference/v1"
    FIREWORKS_MODEL: str = "accounts/fireworks/models/llama-v3p3-70b-instruct"

    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = "deepseek-flash"

    PERPLEXITY_API_KEY: str = ""
    PERPLEXITY_BASE_URL: str = "https://api.perplexity.ai"
    PERPLEXITY_MODEL: str = "sonar"

    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_BASE_URL: str = "https://api.anthropic.com"
    ANTHROPIC_MODEL: str = "claude-haiku-4-5-20251001"

    # Optional separately deployed Alexa OpenAI-compatible chat microservice.
    ALEXA_OWN_AI_URL: str = ""
    ALEXA_OWN_AI_API_KEY: str = ""
    ALEXA_OWN_AI_MODEL: str = "auto"

    # Gemini key is loaded from private runtime config; never commit a real key.
    GEMINI_API_KEY: str = ""
    API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"

    # Ollama-compatible AI provider settings; keys remain runtime-only.
    OLLAMA_API_KEY: str = ""
    OLLAMA_BASE_URL: str = "https://ollama.com"
    OLLAMA_MODEL: str = "gemma4:31b"

    WEBHOOK_URL: str = ""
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

    DAILY_REWARD: int = 100
    WEEKLY_REWARD: int = 500
    MONTHLY_REWARD: int = 2000
    REFERRAL_REWARD: int = 150
    PROTECT_COST_PER_DAY: int = 500
    REVIVE_COST: int = 1000
    MAX_ROB_AMOUNT: int = 500
    ACTIVITY_XP_PER_MSG: int = 2
    MAX_WARN_COUNT: int = 3
    FLOOD_LIMIT: int = 5
    FLOOD_WINDOW: int = 10

    SUPPORTED_LANGUAGES: list[str] = ["en"]
    DEFAULT_LANGUAGE: str = "en"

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
