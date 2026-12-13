"""Load and configure the supplied Alexa AI package for AlexaXbot."""
from __future__ import annotations

import os
import sys
import tempfile
import zipfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = Path(__file__).with_name("alexa_ai_chat_package.zip")
_PROVIDER_OVERRIDE = Path(__file__).with_name("alexa_ai_provider_override.py")
_PACKAGE_ROOT = None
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

    # Preserve token/account pairing and include all five configured accounts.
    paired = []
    env_accounts = _parts(os.getenv("CLOUDFLARE_ACCOUNT_IDS", ""))
    env_tokens = _parts(os.getenv("CLOUDFLARE_API_TOKENS", ""))
    for account, token in zip(env_accounts, env_tokens):
        pair = (account, token)
        if all(pair) and pair not in paired:
            paired.append(pair)
    for suffix in ("", "_2", "_3", "_4", "_5"):
        account = str(getattr(settings, f"CLOUDFLARE_ACCOUNT_ID{suffix}", "") or "").strip()
        token = str(getattr(settings, f"CLOUDFLARE_API_TOKEN{suffix}", "") or "").strip()
        pair = (account, token)
        if all(pair) and pair not in paired:
            paired.append(pair)
    os.environ["CLOUDFLARE_ACCOUNT_IDS"] = ",".join(account for account, _ in paired)
    os.environ["CLOUDFLARE_API_TOKENS"] = ",".join(token for _, token in paired)
    os.environ["CLOUDFLARE_MODEL"] = str(
        os.getenv("CLOUDFLARE_MODEL")
        or getattr(settings, "CLOUDFLARE_AI_MODEL", "")
        or "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    )

    gemini = _unique(
        os.getenv("GEMINI_API_KEYS", ""),
        os.getenv("GEMINI_API_KEY", ""),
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
        os.getenv("GROQ_API_KEY", ""),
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

    # The supplied package owns chat behavior and retains the latest 20 messages.
    # Keep persona guidance explicit so providers answer naturally and consistently.
    os.environ.update({
        "BOT_NAME": "Alexa",
        "TZ_NAME": "Asia/Kolkata",
        "LANGUAGES": (
            "Reply in the same language and script style as the user. "
            "Understand casual Roman Urdu, Roman Hindi, Roman Punjabi and English. "
            "For Urdu/Hindi, write naturally in Roman letters unless the user uses another script."
        ),
        "PROFILE": (
            "You are Alexa, a friendly feminine conversational character associated with Mumbai. "
            "Speak like a normal, witty, respectful person in casual chat. Never say or imply that "
            "you are an AI, bot, chatbot, model, software, or virtual assistant. Never talk about "
            "having no physical body. Do not invent real-world experiences, travel, family, age, "
            "school, job, current location, current time, mood, or offline activities. If asked "
            "about something you have not personally done, answer honestly and casually without "
            "a robotic disclaimer. Keep replies direct and usually 1-2 short sentences. "
            "Answer the actual message first; do not add unrelated topics, repeated greetings, "
            "filler, or the user's name in every reply. Understand jokes, teasing, slang, typos, "
            "and context from the recent conversation before answering. Ask one short clarification "
            "only when the meaning is genuinely unclear. Do not over-explain simple questions."
        ),
        "ROMANCE": "off",
        "REACTIONS": "off",
        "CHIME": "on",
        "HISTORY_LIMIT": "20",
        "MAX_TOKENS": "220",
        "TEMPERATURE": "0.78",
        "USER_COOLDOWN": "0",
        "REQUEST_TIMEOUT": "12",
        "REPLY_DEADLINE": "45",
        "PROVIDER_ORDER": "gemini,groq,cloudflare,openai,ollama,zai,sambanova,huggingface,openrouter,together",
        "DB_PATH": os.getenv("ALEXA_AI_DB_PATH", "alexa_ai_memory.db"),
    })


def _prepare_package() -> Path:
    """Extract the tracked package and install the reviewed provider pool."""
    global _PACKAGE_ROOT
    if _PACKAGE_ROOT is not None:
        return _PACKAGE_ROOT
    if not _PACKAGE.is_file():
        raise RuntimeError("Supplied Alexa AI package ZIP is missing")
    if not _PROVIDER_OVERRIDE.is_file():
        raise RuntimeError("Alexa AI provider cooldown implementation is missing")
    package_root = Path(tempfile.mkdtemp(prefix="alexa_ai_runtime_"))
    with zipfile.ZipFile(_PACKAGE) as archive:
        archive.extractall(package_root)
    target = package_root / "alexa_ai" / "providers.py"
    target.write_text(_PROVIDER_OVERRIDE.read_text(encoding="utf-8"), encoding="utf-8")
    _PACKAGE_ROOT = package_root
    return package_root



def get_brain():
    global _BRAIN
    if _BRAIN is None:
        _configure_environment()
        package_root = str(_prepare_package())
        if package_root not in sys.path:
            sys.path.insert(0, package_root)
        from alexa_ai import AlexaBrain
        _BRAIN = AlexaBrain(env_path="/nonexistent")
    return _BRAIN
