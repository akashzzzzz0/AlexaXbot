"""Load and configure the supplied Alexa AI package for AlexaXbot."""
from __future__ import annotations

import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = Path(__file__).with_name("alexa_ai_chat_package.zip")
_BRAIN = None


def _parts(value: str) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _unique(*values) -> list[str]:
    result = []
    for value in values:
        for item in _parts(value):
            if item not in result:
                result.append(item)
    return result


def _configure_environment() -> None:
    from bot.config import settings, get_gemini_api_key

    # Accept both comma-separated credentials and individually numbered accounts.
    # Merge them so adding account #5 in FadeHost is not hidden by existing #1-#4 lists.
    paired = []
    for account, token in zip(
        _parts(os.getenv("CLOUDFLARE_ACCOUNT_IDS", "")),
        _parts(os.getenv("CLOUDFLARE_API_TOKENS", "")),
    ):
        if account and token and (account, token) not in paired:
            paired.append((account, token))
    for suffix in ("", "_2", "_3", "_4", "_5"):
        account = getattr(settings, f"CLOUDFLARE_ACCOUNT_ID{suffix}", "")
        token = getattr(settings, f"CLOUDFLARE_API_TOKEN{suffix}", "")
        pair = (str(account).strip(), str(token).strip())
        if all(pair) and pair not in paired:
            paired.append(pair)
    os.environ["CLOUDFLARE_ACCOUNT_IDS"] = ",".join(a for a, _ in paired)
    os.environ["CLOUDFLARE_API_TOKENS"] = ",".join(t for _, t in paired)
    os.environ["CLOUDFLARE_MODEL"] = str(
        os.getenv("CLOUDFLARE_MODEL")
        or getattr(settings, "CLOUDFLARE_AI_MODEL", "")
        or "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    )

    gemini = _unique(
        os.getenv("GEMINI_API_KEYS", ""),
        getattr(settings, "GEMINI_API_KEYS", ""),
        getattr(settings, "GEMINI_API_KEY", ""),
        *(getattr(settings, f"GEMINI_API_KEY_{i}", "") for i in range(1, 9)),
        get_gemini_api_key(),
    )
    if gemini:
        os.environ["GEMINI_API_KEYS"] = ",".join(gemini)
    os.environ["GEMINI_MODEL"] = str(
        getattr(settings, "GEMINI_MODEL", "") or os.getenv("GEMINI_MODEL") or "gemini-3.8-flash"
    )

    groq = _unique(
        os.getenv("GROQ_API_KEYS", ""),
        getattr(settings, "GROQ_API_KEY", ""),
        *(getattr(settings, f"GROQ_API_KEY_{i}", "") for i in range(1, 5)),
    )
    if groq:
        os.environ["GROQ_API_KEYS"] = ",".join(groq)
    os.environ["GROQ_MODEL"] = str(
        getattr(settings, "GROQ_MODEL", "") or os.getenv("GROQ_MODEL") or "llama-3.3-70b-versatile"
    )

    mappings = {
        "OPENAI_API_KEY": "OPENAI_API_KEY", "OPENAI_MODEL": "OPENAI_MODEL",
        "OPENROUTER_API_KEY": "OPENROUTER_API_KEY", "OPENROUTER_MODEL": "OPENROUTER_MODEL",
        "ZAI_API_KEY": "ZAI_API_KEY", "ZAI_BASE_URL": "ZAI_BASE_URL", "ZAI_MODEL": "ZAI_MODEL",
        "SAMBANOVA_API_KEY": "SAMBANOVA_API_KEY", "SAMBANOVA_BASE_URL": "SAMBANOVA_BASE_URL",
        "SAMBANOVA_MODEL": "SAMBANOVA_MODEL", "OLLAMA_API_KEY": "OLLAMA_API_KEY",
        "OLLAMA_MODEL": "OLLAMA_MODEL", "OLLAMA_BASE_URL": "OLLAMA_BASE_URL",
        "TOGETHER_API_KEY": "TOGETHER_API_KEY", "TOGETHER_MODEL": "TOGETHER_MODEL",
    }
    for env_name, setting_name in mappings.items():
        value = getattr(settings, setting_name, "")
        if value:
            os.environ[env_name] = str(value)

    hf = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or getattr(settings, "HF_TOKEN", "")
    if hf:
        os.environ["HF_TOKEN"] = str(hf)

    ollama_base = str(os.getenv("OLLAMA_BASE_URL") or "https://ollama.com").rstrip("/")
    if not ollama_base.endswith("/v1"):
        ollama_base += "/v1"
    os.environ["OLLAMA_BASE_URL"] = ollama_base

    # The supplied package owns all chat behavior and keeps the latest 20 messages.
    os.environ.update({
        "BOT_NAME": "Alexa",
        "TZ_NAME": "Asia/Kolkata",
        "LANGUAGES": "Roman Urdu, Roman Hindi, Roman Punjabi, and English; match the user's language and use Roman letters for Urdu/Hindi.",
        "PROFILE": "Alexa is a fictional feminine conversational character associated with Mumbai. Do not invent a real age, family, school, job, body, physical location, or offline activities.",
        "ROMANCE": "off",
        "REACTIONS": "off",
        "CHIME": "on",
        "HISTORY_LIMIT": "20",
        "MAX_TOKENS": "350",
        "TEMPERATURE": "0.9",
        "USER_COOLDOWN": "0",
        "REQUEST_TIMEOUT": "25",
        "REPLY_DEADLINE": "45",
        "PROVIDER_ORDER": "gemini,groq,cloudflare,openai,ollama,zai,sambanova,huggingface,openrouter,together",
        "DB_PATH": os.getenv("ALEXA_AI_DB_PATH", "alexa_ai_memory.db"),
    })


def get_brain():
    global _BRAIN
    if _BRAIN is None:
        if not _PACKAGE.is_file():
            raise RuntimeError("Supplied Alexa AI package ZIP is missing")
        package_path = str(_PACKAGE)
        if package_path not in sys.path:
            sys.path.insert(0, package_path)
        _configure_environment()
        from alexa_ai import AlexaBrain
        _BRAIN = AlexaBrain(env_path="/nonexistent")
    return _BRAIN
